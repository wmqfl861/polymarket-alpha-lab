"""Compare the published basketball-study entry and the standalone business package in private PG18 databases."""

import argparse
import ast
from datetime import UTC, datetime
from hashlib import sha256
import json
import os
from pathlib import Path
import platform
import re
import subprocess
import sys
import tempfile

from psycopg import sql

from tests.test_sports_paper_runtime_adoption import isolated_cluster


HERE = Path(__file__).resolve().parent
HANDOFF = HERE.parents[1]
REPO = HERE.parents[3]
PACKAGE = REPO / "src/polymarket_alpha_lab/papersim/basketball_study"
SHARED = ("LOCK_NAMESPACE", "StoreError", "db_now", "require_relations")


def declarations(path):
    source = path.read_text()
    lines = source.splitlines(keepends=True)
    result = {}
    for node in ast.parse(source).body:
        if isinstance(node, (ast.FunctionDef, ast.ClassDef)):
            start = min([node.lineno, *(d.lineno for d in node.decorator_list)])
            names = [node.name]
        elif isinstance(node, ast.Assign):
            start = node.lineno
            names = [target.id for target in node.targets if isinstance(target, ast.Name)]
        else:
            continue
        for name in names:
            result[name] = "".join(lines[start - 1 : node.end_lineno])
    return result


def restore_reference(destination):
    subprocess.run(
        [sys.executable, "-B", HANDOFF / "restore.py", "--release", "2026-11-28-deployed", destination],
        check=True, stdout=subprocess.DEVNULL,
    )
    source = destination / "docs/paper-sim/runtime/scripts"
    ordinary = HANDOFF / "fx50/ordinary"
    patch = ordinary / "ordinary-schema-guards.patch"
    expected = json.loads((ordinary / "sha256.json").read_bytes())["patch_sha256"]
    assert sha256(patch.read_bytes()).hexdigest() == expected
    subprocess.run(
        ["git", "apply", "--no-index", "--whitespace=error-all", patch], cwd=destination, check=True,
    )
    return source


def verify_source(reference):
    mapping = json.loads((HERE / "source-map.json").read_bytes())
    shared = declarations(PACKAGE.parent / "sports_paper_portfolio_store.py")
    counts = {}
    for module, expected in mapping.items():
        path = reference / expected["source"]
        assert sha256(path.read_bytes()).hexdigest() == expected["source_sha256"], path.name
        if module == "sports_paper_pricing":
            # A top-level import of the reference feed. The daily branch does not call it.
            continue
        original = declarations(path)
        relocated = declarations(PACKAGE / (module + ".py"))
        if module == "daily":
            before = "    import basketball_feed as basketball\n"
            after = "    from . import research as basketball\n"
            assert original["study"].count(before) == 1
            original["study"] = original["study"].replace(before, after)
        if module == "models":
            before = 'archived.open("games.csv")'
            after = 'archived.open(name="games.csv", mode="r")'
            assert original["euro_archive"].count(before) == 1
            original["euro_archive"] = original["euro_archive"].replace(before, after)
        if module == "database":
            relocated.update({k: shared[k] for k in SHARED})
        assert sorted(relocated) == expected["declarations"], module
        for name, body in relocated.items():
            assert body == original[name], (module, name)
        counts[module] = len(relocated)
    return counts


def prepare_database(connect, name):
    with connect() as master:
        master.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(name)))
    with connect(name) as conn:
        conn.execute("CREATE SCHEMA football_notify")
        conn.execute("CREATE TABLE football_notify.source_cache (cache_key text PRIMARY KEY, payload jsonb NOT NULL)")
        conn.execute("""CREATE TABLE football_notify.basketball_daily_study
                        (study_day date PRIMARY KEY, observed_at timestamptz NOT NULL, report jsonb NOT NULL)""")
        # A synthetic identity fixture copied from the public adoption receipt, never a migration replay.
        conn.execute("CREATE SCHEMA football_notify_migrations")
        conn.execute("""CREATE TABLE football_notify_migrations.history
                        (migration text PRIMARY KEY, sha256 text, structure_sha256 text,
                         manifest_entry_sha256 text, recorded_at timestamptz)""")
        path = REPO / "docs/paper-sim/design/fx-50/2026-11-29-production-baseline.json"
        (baseline,) = json.loads(path.read_bytes())["independent_after"]["history"]
        conn.execute("""INSERT INTO football_notify_migrations.history
                        (migration, sha256, structure_sha256, manifest_entry_sha256, recorded_at)
                        VALUES (%(migration)s, %(sha256)s, %(structure_sha256)s, %(manifest_entry_sha256)s, %(recorded_at)s)""",
                     baseline)


def run_trial(case, reference, name, target, decoy_socket):
    env = {
        "PATH": "/usr/bin:/bin", "HOME": "/nonexistent", "LC_ALL": "C.UTF-8", "TZ": "UTC",
        "PAL_PG_DATABASE": name, "PAL_PG_PORT": target["port"], "PAL_PG_ROLE": target["role"],
        "PAL_PG_SOCKET_DIR": target["sock"], "PAL_PG_DATA_DIR": target["data"], "PAL_PG_OWNER_UID": str(os.geteuid()),
    }
    proc = subprocess.run(
        [sys.executable, "-I", "-B", HERE / "_trial.py", case, reference, decoy_socket],
        env=env, capture_output=True, timeout=120,
    )
    if proc.returncode:
        # Only expose an exception type and identifiers. Native stderr may identify the temporary database endpoint.
        kinds = re.findall(r"^([A-Za-z_.]+(?:Error|Exception)):", proc.stderr.decode(errors="replace"), re.M)
        raise RuntimeError(f"{case}_failed_{kinds[-1] if kinds else 'unknown'}")
    result = json.loads(proc.stdout)
    assert result["stable_repeat_report"] and result["empty_after_concurrent_refusal"]
    assert all(result["guard_checks"].values())
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pg-bin", required=True, type=Path, help="directory containing the private PG18 test binaries")
    args = parser.parse_args()
    start = datetime.now(UTC)
    with tempfile.TemporaryDirectory(prefix="fx48-basketball-") as tmp:
        reference = restore_reference(Path(tmp) / "reference")
        verified = verify_source(reference)
        binaries = args.pg_bin.resolve()
        with isolated_cluster(binaries) as connect, isolated_cluster(binaries) as decoy:
            with decoy() as other:
                decoy_socket = other.execute("SELECT current_setting('unix_socket_directories') AS s").fetchone()["s"]
            prepare_database(decoy, "basketball_trial_candidate")
            with connect() as master:
                target = master.execute("""
                    SELECT current_setting('data_directory') AS data, current_setting('port') AS port,
                           current_setting('unix_socket_directories') AS sock, current_user AS role,
                           current_setting('listen_addresses') AS listens, current_setting('server_version_num') AS version
                """).fetchone()
            assert not target["listens"] and int(target["version"]) // 10000 == 18
            results = {}
            for case in ("published", "candidate"):
                name = "basketball_trial_" + case
                prepare_database(connect, name)
                results[case] = run_trial(case, reference, name, target, decoy_socket)
    guard_checks = {case: result.pop("guard_checks") for case, result in results.items()}
    assert results["published"] == results["candidate"]
    print(json.dumps({
        "started_utc": start.isoformat(), "finished_utc": datetime.now(UTC).isoformat(), "exit_code": 0,
        "python": platform.python_version(), "postgres_server_version": target["version"],
        "verified_declarations_by_module": verified, "database_scopes": 2, "ordinary_successful_runs_per_scope": 2,
        "same_payloads_on_both_entries": True, "production_timer_or_database_used": False, "network_requests_sent": 0,
        "reference_unused_top_level_football_daily_import_substituted": True,
        "guard_checks_by_entry": guard_checks, "retained_input_and_results": results["candidate"],
    }, indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
