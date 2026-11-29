"""Adopt the existing paper runtime schema and record forward-only schema changes."""

from __future__ import annotations

import argparse
import ast
import importlib
import json
import re
import sys
from datetime import UTC
from hashlib import sha256
from pathlib import Path

from polymarket_alpha_lab.project_postgres.files import no_links

HERE = Path(__file__).absolute().parent
BUSINESS = "football_notify"
LEDGER = "football_notify_migrations"
BASELINE = "20261129000000_existing_football_notify.sql"
FORMAT = "sports-paper-migrations-v1"
# These two exact files differ only in their ordinary DDL call paths. Both
# must retain the previously validated peer/local-only runtime connector.
RUNTIME_FILE_SHA256 = frozenset(
    {
        "01dc5ecfc2eb614144aef1a85db7873c19ce4fdee520e3f4a107342fab8ddf67",
        "334a55b6129ade18725a9f5c2a0e2956caa76fd936c0e23a3bdf7a623ec5465e",
    }
)
CONNECT_SOURCE_SHA256 = (
    "4f26cc11b875e199c5088b8960d68144afc84663169b6855c8f4e088288b5987"
)

LOCK_KEY = 73198650
# Non-shared catalogs for the existing database. Row operations on existing
# business tables don't update these catalogs. Uncoordinated object creation
# also needs locks here even if it does not take our advisory lock.
CATALOG_LOCKS = (
    "pg_namespace",
    "pg_class",
    "pg_attribute",
    "pg_attrdef",
    "pg_constraint",
    "pg_index",
    "pg_sequence",
    "pg_rewrite",
    "pg_trigger",
    "pg_type",
    "pg_proc",
    "pg_depend",
    "pg_inherits",
    "pg_policy",
    "pg_event_trigger",
)
BOOTSTRAP = """
CREATE TABLE football_notify_migrations.history (
    migration text PRIMARY KEY,
    sha256 text NOT NULL,
    structure_sha256 text NOT NULL,
    manifest_entry_sha256 text NOT NULL,
    recorded_at timestamp with time zone NOT NULL DEFAULT CURRENT_TIMESTAMP
)
"""
CATALOG = (
    (HERE / "schema-inventory.sql")
    .read_text(encoding="utf-8")
    .replace("n.nspname = 'football_notify'", "n.nspname = %s")
)
# Filled from the defined ledger on an isolated PG18; no business DDL is run to
# reconstruct or repair the ledger. The separate privilege and dependency checks
# below include objects outside the seven business inventory categories.
LEDGER_STRUCTURE = "a6043694a63484c4a0d1f8b51571f7e85bf19c6ce7079c966b2ffc15e530ef21"


class AdoptionError(RuntimeError):
    """Public error codes contain no connection or provider details."""


def checked(ok, code):
    if not ok:
        raise AdoptionError(code)


def digest(raw):
    return sha256(raw).hexdigest()


def read_file(path, limit):
    no_links(path)
    checked(path.is_file() and path.stat().st_size <= limit, "migration_file_invalid")
    return path.read_bytes()


def entry_digest(value):
    return digest(json.dumps(value, sort_keys=True, separators=(",", ":")).encode())


def unique_keys(pairs):
    obj = dict(pairs)
    checked(len(obj) == len(pairs), "duplicate_manifest_field")
    return obj


def load_catalog(base=HERE):
    data = json.loads(
        read_file(base / "migrations.lock.json", 262144), object_pairs_hook=unique_keys
    )
    checked(
        isinstance(data, dict)
        and set(data) == {"format", "schema", "migrations"}
        and data["format"] == FORMAT
        and data["schema"] == BUSINESS,
        "migration_manifest_invalid",
    )
    entries = data["migrations"]
    checked(
        isinstance(entries, list) and 1 <= len(entries) <= 1000,
        "migration_manifest_invalid",
    )
    names = []
    catalog = []
    for index, entry in enumerate(entries):
        fields = {"name", "sha256", "structure_sha256", "after_dump_sha256", "method"}
        checked(
            isinstance(entry, dict) and set(entry) == fields,
            "migration_manifest_invalid",
        )
        name = entry["name"]
        checked(
            isinstance(name, str)
            and re.fullmatch(r"[0-9]{14}_[a-z0-9_]+\.sql", name)
            and all(
                isinstance(entry[k], str) and re.fullmatch(r"[0-9a-f]{64}", entry[k])
                for k in ("sha256", "structure_sha256", "after_dump_sha256")
            ),
            "migration_manifest_invalid",
        )
        checked(
            (index == 0 and name == BASELINE and entry["method"] == "adopt_existing")
            or (index > 0 and entry["method"] == "apply_new"),
            "migration_order_invalid",
        )
        raw = read_file(base / "migrations" / name, 2097152)
        checked(
            digest(raw) == entry["sha256"] and raw.strip(), "migration_digest_mismatch"
        )
        names.append(name)
        if index == 0:
            checked(
                entry["sha256"] == entry["after_dump_sha256"],
                "baseline_dump_identity_mismatch",
            )
        else:
            safe_statements(raw)
            image = read_file(base / "expected" / name, 2097152)
            checked(
                digest(image) == entry["after_dump_sha256"],
                "migration_postimage_mismatch",
            )
        catalog.append((entry, raw))
    files = sorted(p.name for p in (base / "migrations").iterdir())
    checked(
        names == sorted(set(names)) == files
        and len({n[:14] for n in names}) == len(names),
        "migration_inventory_mismatch",
    )
    images = base / "expected"
    no_links(images)
    actual_images = sorted(p.name for p in images.iterdir()) if images.exists() else []
    checked(actual_images == names[1:], "migration_postimage_inventory_mismatch")
    return catalog


# Only these schema-qualified, non-destructive native DDL forms are currently
# implemented. Unrecognized forms fail before a transaction; extend when a
# real change requires one. This is never a general SQL script executor.
_NAME = r"[a-z_][a-z0-9_]{0,62}"
_TYPE = r"(?:integer|bigint|boolean|text|jsonb|date|timestamp with time zone|numeric)"
_COL = rf"{_NAME} {_TYPE}(?: NOT NULL)?(?: DEFAULT (?:true|false|[0-9]+))?(?: PRIMARY KEY)?"
_TABLE = rf"football_notify\.{_NAME}"
_DDL = re.compile(
    rf"(?:ALTER TABLE {_TABLE} ADD COLUMN {_COL}"
    rf"|CREATE TABLE {_TABLE} \({_COL}(?:, {_COL})*\)"
    rf"|CREATE (?:UNIQUE )?INDEX {_NAME} ON {_TABLE} \({_NAME}(?:, {_NAME})*\))",
    re.IGNORECASE | re.ASCII,
)


def safe_statements(raw):
    text = raw.decode("utf-8").strip()
    chunks = text.split(";")
    checked(chunks.pop() == "" and 0 < len(chunks) <= 64, "unsupported_change_ddl")
    statements = [" ".join(chunk.split()) for chunk in chunks]
    checked(all(_DDL.fullmatch(stmt) for stmt in statements), "unsupported_change_ddl")
    return statements


def one(conn, sql, args=()):
    return conn.execute(sql, args).fetchone()


def supports_current_schema(conn, scope):
    # The complete baseline additionally uses pg_dump. Successor migrations can
    # use the catalog digest only inside this existing class of business objects.
    row = one(
        conn,
        """
       SELECT NOT EXISTS (
            SELECT FROM pg_catalog.pg_class c JOIN pg_catalog.pg_namespace n ON n.oid=c.relnamespace
            WHERE n.nspname=%s AND
               (c.relkind NOT IN ('r','v','S','i') OR c.relpersistence<>'p' OR
                c.relispartition OR c.relrowsecurity OR c.relforcerowsecurity OR
                c.relhassubclass OR c.reloptions IS NOT NULL OR (c.relkind='r' AND c.relreplident<>'d')))
           AND NOT EXISTS (
            SELECT FROM pg_catalog.pg_proc p JOIN pg_catalog.pg_namespace n ON n.oid=p.pronamespace WHERE n.nspname=%s)
           AND NOT EXISTS (
            SELECT FROM pg_catalog.pg_type t JOIN pg_catalog.pg_namespace n ON n.oid=t.typnamespace
            WHERE n.nspname=%s AND t.typrelid=0 AND t.typelem=0)
           AND NOT EXISTS (
            SELECT FROM pg_catalog.pg_rewrite r JOIN pg_catalog.pg_class c ON c.oid=r.ev_class
            JOIN pg_catalog.pg_namespace n ON n.oid=c.relnamespace WHERE n.nspname=%s AND r.rulename<>'_RETURN')
           AS supported
    """,
        (scope,) * 4,
    )
    checked(row["supported"], "unsupported_runtime_structure")


def structure(conn, scope):
    value = one(conn, CATALOG, (scope,))["selected_structure_sha256"]
    checked(bool(value), "missing_runtime_structure")
    return value


def verify_ledger(conn):
    owner = one(
        conn,
        """
        SELECT pg_catalog.pg_get_userbyid(n.nspowner)=current_user
          AND n.nspacl IS NULL
          AND c.relowner=n.nspowner AND c.relacl IS NULL
          AND NOT c.relhastriggers AND NOT c.relhasrules
          AND NOT EXISTS (SELECT FROM pg_catalog.pg_attribute a
                          WHERE a.attrelid=c.oid AND a.attacl IS NOT NULL)
          AND NOT EXISTS (
            SELECT FROM pg_catalog.pg_depend d WHERE d.refclassid='pg_catalog.pg_namespace'::regclass
              AND d.refobjid=n.oid AND (
                d.classid<>'pg_catalog.pg_class'::regclass OR d.objid<>c.oid))
          AS valid
        FROM pg_catalog.pg_namespace n JOIN pg_catalog.pg_class c
        ON c.relnamespace=n.oid AND c.relname='history'
        WHERE n.nspname=%s
    """,
        (LEDGER,),
    )
    checked(owner and owner["valid"], "unexpected_ledger_objects_or_privileges")
    supports_current_schema(conn, LEDGER)
    checked(structure(conn, LEDGER) == LEDGER_STRUCTURE, "ledger_structure_mismatch")


def begin_scope(conn, mode):
    if mode == "verify":
        conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
    else:
        conn.execute("SET TRANSACTION ISOLATION LEVEL READ COMMITTED")
    conn.execute("SET LOCAL transaction_timeout='15s'")
    conn.execute("SET LOCAL statement_timeout='6s'")
    conn.execute("SET LOCAL lock_timeout='1500ms'")
    conn.execute("SET LOCAL search_path = pg_catalog")


def lock_catalogs(conn):
    # READ COMMITTED intentionally takes a fresh statement snapshot AFTER all
    # catalog locks. Waiting behind another adopter cannot pin a stale RR snapshot.
    writable = one(
        conn, "SELECT NOT current_setting('transaction_read_only')::boolean AS valid"
    )
    checked(writable["valid"], "writable_transaction_required")
    conn.execute("SELECT pg_catalog.pg_advisory_xact_lock(%s)", (LOCK_KEY,))
    names = ", ".join("pg_catalog." + x for x in CATALOG_LOCKS)
    conn.execute("LOCK TABLE " + names + " IN SHARE ROW EXCLUSIVE MODE NOWAIT")
    safe = one(
        conn,
        "SELECT NOT EXISTS (SELECT FROM pg_catalog.pg_event_trigger WHERE evtenabled<>'D') AS valid",
    )
    checked(safe["valid"], "active_event_triggers")


def rows_for(conn):
    return list(
        conn.execute(
            'SELECT migration,sha256,structure_sha256,manifest_entry_sha256,recorded_at FROM football_notify_migrations.history ORDER BY migration COLLATE "C"'
        )
    )


def verify_history(rows, catalog):
    for previous, (entry, _) in zip(rows, catalog, strict=False):
        checked(
            (
                previous["migration"],
                previous["sha256"],
                previous["structure_sha256"],
                previous["manifest_entry_sha256"],
            )
            == (
                entry["name"],
                entry["sha256"],
                entry["structure_sha256"],
                entry_digest(entry),
            ),
            "migration_history_conflict",
        )


def receipt(conn, entry):
    r = one(
        conn,
        """
        INSERT INTO football_notify_migrations.history(migration,sha256,structure_sha256,manifest_entry_sha256)
        VALUES (%s,%s,%s,%s) RETURNING recorded_at
    """,
        (
            entry["name"],
            entry["sha256"],
            entry["structure_sha256"],
            entry_digest(entry),
        ),
    )
    return r["recorded_at"]


def _run(conn, catalog, mode, dump):
    begin_scope(conn, mode)
    if mode != "verify":
        lock_catalogs(conn)
    supported = one(
        conn, "SELECT current_setting('server_version_num')::integer/10000=18 AS valid"
    )
    checked(supported["valid"], "postgresql_18_required")
    state = one(
        conn, "SELECT pg_catalog.to_regnamespace(%s) IS NOT NULL AS exists", (LEDGER,)
    )
    baseline, original = catalog[0]
    supports_current_schema(conn, BUSINESS)
    if state["exists"]:
        verify_ledger(conn)
        if mode != "verify":
            conn.execute(
                "LOCK TABLE football_notify_migrations.history IN SHARE ROW EXCLUSIVE MODE NOWAIT"
            )
        seen = rows_for(conn)
        checked(seen, "empty_existing_ledger")
    else:
        checked(mode == "adopt", "baseline_not_adopted")
        seen = []
    checked(len(seen) <= len(catalog), "migration_history_conflict")
    verify_history(seen, catalog)
    expected = catalog[max(0, len(seen) - 1)][0]
    checked(
        structure(conn, BUSINESS) == expected["structure_sha256"],
        "runtime_structure_mismatch",
    )
    only_baseline = len(seen) <= 1
    before = dump(conn)
    if only_baseline:
        checked(before == original, "complete_baseline_dump_mismatch")
    checked(digest(before) == expected["after_dump_sha256"], "complete_schema_drift")
    names = []
    if not seen:
        # Sole adoption path: never execute the baseline SQL.
        conn.execute("CREATE SCHEMA football_notify_migrations")
        conn.execute(BOOTSTRAP)
        verify_ledger(conn)
        receipt(conn, baseline)
        names.append(baseline["name"])
    elif mode == "changes" and len(seen) < len(catalog):
        # Independently check the entire committed pg_dump before advancing
        # another change. Subsequent invocations start from this verified head.
        entry, raw = catalog[len(seen)]
        for stmt in safe_statements(raw):
            conn.execute(stmt)
        supports_current_schema(conn, BUSINESS)
        checked(
            structure(conn, BUSINESS) == entry["structure_sha256"],
            "migration_postcondition_mismatch",
        )
        verify_ledger(conn)
        receipt(conn, entry)
        names.append(entry["name"])
    after = rows_for(conn)
    checked(len(after) == len(seen) + len(names), "migration_history_conflict")
    verify_history(after, catalog)
    final = after[-1]
    checked(
        structure(conn, BUSINESS) == final["structure_sha256"],
        "runtime_structure_mismatch",
    )
    # pg_dump in a separate backend sees committed business DDL. During adoption
    # this transaction touches only the ledger, so these are exact before/after
    # business bytes. A future change uses its in-transaction catalog postcondition.
    after_dump = None
    if mode == "verify":
        after_dump = before
    elif mode != "changes" or not names:
        after_dump = dump(conn)
        checked(after_dump == before, "business_definition_changed")
    return {
        "mode": mode,
        "applied": names,
        "recorded_count": len(after),
        "pending": len(catalog) - len(after),
        "last_migration": final["migration"],
        "last_migration_sha256": final["sha256"],
        "recorded_utc": final["recorded_at"].astimezone(UTC).isoformat(),
        "business_before_sha256": digest(before),
        "business_after_sha256": digest(after_dump) if after_dump is not None else None,
        "business_structure_sha256": final["structure_sha256"],
    }


def run(conn, mode, dump, *, catalog_root=HERE):
    checked(mode in ("adopt", "verify", "changes"), "unknown_mode")
    # The existing runtime connector returns an idle, autocommit dictionary-row
    # connection. Never acknowledge a receipt inside a caller-owned transaction.
    checked(
        conn.autocommit and conn.info.transaction_status == 0,
        "idle_autocommit_connection_required",
    )
    catalog = load_catalog(catalog_root)
    try:
        with conn.transaction():
            status = _run(conn, catalog, mode, dump)
    except AdoptionError:
        raise
    except Exception as exc:
        code = getattr(exc, "sqlstate", None)
        if code and re.fullmatch("[0-9A-Z]{5}", code):
            raise AdoptionError("migration_database_error_" + code) from None
        raise AdoptionError("migration_operation_failed") from None
    status["committed"] = True
    if mode == "changes" and status["applied"]:
        # A fresh read-only transaction can now compare all committed definitions
        # using pg_dump. A new change and its receipt already committed together.
        # A failed post-read is not retried by replaying the DDL.
        try:
            with conn.transaction():
                verified = _run(conn, catalog, "verify", dump)
                checked(
                    verified["last_migration"] == status["last_migration"],
                    "head_changed_during_readback",
                )
        except Exception:
            raise AdoptionError("migration_committed_full_readback_failed") from None
        status["business_after_sha256"] = verified["business_after_sha256"]
    return status


def check_runtime_connector(raw):
    checked(digest(raw) in RUNTIME_FILE_SHA256, "runtime_connector_changed")
    source = raw.decode("utf-8")
    connectors = [
        node
        for node in ast.parse(source).body
        if isinstance(node, ast.FunctionDef) and node.name == "connect"
    ]
    checked(len(connectors) == 1, "runtime_connector_definition_changed")
    definition = ast.get_source_segment(source, connectors[0])
    checked(
        definition is not None
        and digest(definition.encode("utf-8")) == CONNECT_SOURCE_SHA256,
        "runtime_connector_definition_changed",
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("adopt", "verify", "changes"))
    parser.add_argument("--runtime-scripts", type=Path, required=True)
    parser.add_argument("--pg-dump", type=Path, required=True)
    args = parser.parse_args()
    try:
        path = args.runtime_scripts.absolute() / "football_store.py"
        check_runtime_connector(read_file(path, 1048576))
        sys.path.insert(0, str(path.parent))
        runtime = importlib.import_module("football_store")
        checked(
            Path(runtime.__file__).absolute() == path,
            "runtime_connector_origin_changed",
        )
        from tools.sports_paper_handoff.fx50.schema_export import export_business_schema

        with runtime.connect(read_only=args.mode == "verify") as conn:
            status = run(
                conn,
                args.mode,
                lambda db: export_business_schema(
                    db, args.pg_dump, BUSINESS, timeout_seconds=3
                ),
            )
        print(json.dumps(status, sort_keys=True))
        return 0
    except Exception as exc:
        kind = str(exc) if isinstance(exc, AdoptionError) else "operation_failed"
        print("FX-50 " + kind, file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
