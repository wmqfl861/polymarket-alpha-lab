"""Restore the public runtime, apply the guard patch and verify it in a disposable database."""
import argparse
import ast
from datetime import UTC, datetime
from hashlib import sha256
import importlib.util
import json
from pathlib import Path
import re
import subprocess
import sys
import tempfile

from psycopg import sql

from entrypoint_checks import verify_business_calls
from restore_portfolio import restore_portfolio


HERE = Path(__file__).resolve().parent
RUNTIME = Path("docs/paper-sim/runtime")
KINDS = {"tables": "r", "views": "v", "indexes": "i"}
GUARDED = {
    "football_store": {"initialize", "ensure_round_schema"},
    "basketball_college_forward": {"collect"},
    "basketball_forward": {"_register"},
    "football_admission": {"evaluate"},
    "football_forward": {"ensure_schema"},
    "football_learning": {"models"},
    "sports_portfolio": {"restart"},
    "sports_runtime": {"study"},
}
DDL = re.compile(r"\b(?:CREATE|ALTER|DROP)\s+(?:OR REPLACE\s+)?(?:SCHEMA|TABLE|VIEW|INDEX)\b", re.I)


def digest(content):
    return sha256(content).hexdigest()


def file_hashes(scripts):
    return {name + ".py": digest((scripts / (name + ".py")).read_bytes()) for name in GUARDED}


def catalog_requirements(scripts):
    requirements = {}
    helper = {}
    for name, entrypoints in GUARDED.items():
        tree = ast.parse((scripts / (name + ".py")).read_bytes())
        if name == "football_store":
            snippets = [node for node in tree.body if isinstance(node, (ast.ClassDef, ast.FunctionDef))
                        and node.name in {"StoreError", "require_relations"}]
            exec(compile(ast.Module(snippets, []), "<verified-schema-guard>", "exec"), helper)
        counted = set()
        for fn in tree.body:
            if not isinstance(fn, ast.FunctionDef):
                continue
            for call in (node for node in ast.walk(fn) if isinstance(node, ast.Call)):
                if isinstance(call.func, ast.Attribute) and call.func.attr == "execute" and call.args:
                    arg = call.args[0]
                    if isinstance(arg, ast.Name) and arg.id in {"SCHEMA", "ROUND_SCHEMA", "FEEDBACK_VIEW", "HISTORY_SQL"}:
                        raise AssertionError(f"business DDL in {name}.{fn.name}")
                    if isinstance(arg, ast.Constant) and isinstance(arg.value, str) and DDL.search(arg.value):
                        raise AssertionError(f"inline business DDL in {name}.{fn.name}")
                if ast.unparse(call.func) in {"store.require_relations", "require_relations"}:
                    assert fn.name not in counted and fn.name in entrypoints
                    requirements[f"{name}.{fn.name}"] = {kw.arg: ast.literal_eval(kw.value) for kw in call.keywords}
                    counted.add(fn.name)
        assert counted == entrypoints
    return helper["require_relations"], helper["StoreError"], requirements


def collect_objects(requirements):
    result = {}
    for expected in requirements.values():
        for key, names in expected.items():
            for name in names:
                assert result.setdefault(name, KINDS[key]) == KINDS[key]
    return result


def catalog_digest(db):
    rows = db.execute("""
        SELECT c.relname::text AS name, c.relkind::text AS kind
        FROM pg_catalog.pg_class c JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace
        WHERE n.nspname = 'football_notify' ORDER BY c.relname COLLATE "C"
    """).fetchall()
    return digest(json.dumps(rows, sort_keys=True).encode())


def rejected(check, error):
    try:
        check()
    except error as exc:
        assert exc.args == ("runtime_schema_migration_required",)
    else:
        raise AssertionError("incomplete schema was accepted")


def native(db, require, error, requirements):
    objects = collect_objects(requirements)
    # Stand-ins for object names and kinds. They deliberately contain no business data.
    veto = lambda: require(db, **requirements["football_admission.evaluate"])
    rejected(veto, error)
    db.execute("CREATE SCHEMA football_notify")
    db.execute("CREATE SCHEMA scratch_decoy")
    db.execute("CREATE TABLE scratch_decoy.football_admission_history (sample integer)")
    db.execute("SET search_path = scratch_decoy,pg_catalog")
    for name, kind in sorted(objects.items(), key=lambda p: p[1] != "r"):
        ident = sql.Identifier("football_notify", name)
        if kind == "r":
            db.execute(sql.SQL("CREATE TABLE {} (sample integer)").format(ident))
        elif kind == "v":
            db.execute(sql.SQL("CREATE VIEW {} AS SELECT 1::integer AS sample").format(ident))
        else:
            db.execute(sql.SQL("CREATE INDEX {} ON football_notify.fixture (sample)").format(sql.Identifier(name)))
    before = catalog_digest(db)
    with db.transaction():
        db.execute("SET TRANSACTION READ ONLY")
        for expected in requirements.values():
            require(db, **expected)
    assert before == catalog_digest(db)
    with db.transaction(force_rollback=True):
        db.execute("ALTER TABLE football_notify.football_admission_history RENAME TO hidden_history")
        rejected(veto, error)
        assert db.execute("SELECT to_regclass('football_notify.football_admission_history') IS NULL AS missing").fetchone()["missing"]
    with db.transaction(force_rollback=True):
        db.execute("ALTER VIEW football_notify.football_prediction_feedback RENAME TO hidden_view")
        db.execute("CREATE TABLE football_notify.football_prediction_feedback (sample integer)")
        rejected(lambda: require(db, **requirements["football_learning.models"]), error)
    with db.transaction(force_rollback=True):
        db.execute("DROP INDEX football_notify.football_round_dispatch")
        rejected(lambda: require(db, **requirements["football_store.ensure_round_schema"]), error)
    assert before == catalog_digest(db)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pg-bin", required=True, type=Path)
    parser.add_argument("--schema-export", type=Path, help="Optional previously sanitized schema-only export for a static cross-check")
    parser.add_argument("--receipt", type=Path)
    args = parser.parse_args()
    start = datetime.now(UTC)
    manifest = json.loads((HERE / "sha256.json").read_bytes())
    patch = HERE / "ordinary-schema-guards.patch"
    assert digest(patch.read_bytes()) == manifest["patch_sha256"]
    with tempfile.TemporaryDirectory(prefix="pal-fx50-ordinary-") as td:
        release = Path(td) / "release"
        subprocess.run([sys.executable, HERE.parents[1] / "restore.py", "--release", "2026-11-28-deployed", release], check=True)
        scripts = release / RUNTIME / "scripts"
        for step in ["before", "after"]:
            assert file_hashes(scripts) == {k:v[step] for k,v in manifest["files"].items()}
            if step == "before":
                subprocess.run(["git", "apply", "--no-index", "--whitespace=error-all", patch], check=True, cwd=release)
                restore_portfolio(scripts, HERE.parents[3] / "src")
        require, error, requirements = catalog_requirements(scripts)
        objects = collect_objects(requirements)
        snapshot_sha = None
        if args.schema_export:
            raw = args.schema_export.read_bytes()
            snapshot_sha = digest(raw)
            definitions = {}
            for typ, name in re.findall(r"^CREATE (TABLE|VIEW|INDEX) (?:football_notify\.)?(\w+)", raw.decode(), re.M):
                definitions[name] = {"TABLE":"r", "VIEW":"v", "INDEX":"i"}[typ]
            assert all(definitions.get(name) == kind for name, kind in objects.items())
        source = release / RUNTIME / "tests/offline_postgres.py"
        spec = importlib.util.spec_from_file_location("fx50_scratch_native", source)
        pg = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(pg)
        with pg.temporary_postgres(args.pg_bin):
            scratch = pg.scratch_database(None)
            with scratch.connect() as db:
                version = db.info.server_version
                entry_checks = verify_business_calls(scripts, HERE.parents[3] / "src", db, catalog_digest, GUARDED)
                native(db, require, error, requirements)
    outcome = {
        "started_utc":start.isoformat(), "finished_utc":datetime.now(UTC).isoformat(), "exit_code":0,
        "public_patch_sha256":manifest["patch_sha256"], "source_files_verified_before_and_after":len(manifest["files"]), "entrypoints":sorted(requirements),
        "catalog_objects_expected":len(objects), "previously_exported_schema_sha256":snapshot_sha,
        "temporary_postgres_server_version":version, "accepted_all_in_read_only_transaction":True,
        "business_structure_preserved":True, "refused_absent_schema":True, "refused_partial_schema":True,
        "refused_same_name_in_other_schema":True, "refused_wrong_relation_kind":True, "refused_missing_index":True,
        "personal_delivery_or_runtime_database_used":False, "actual_business_calls":entry_checks,
    }
    raw = json.dumps(outcome, indent=2, sort_keys=True)+"\n"
    if args.receipt:
        args.receipt.write_text(raw)
    print(raw, end="")


if __name__ == "__main__":
    main()
