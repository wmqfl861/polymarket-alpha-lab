"""Read the two existing sports archives without changing either PostgreSQL cluster.

Use the registered sports peer environment and pass the existing research checkout:
    python -m tools.analysis.sports_retention_capacity --study-root PATH
"""
import argparse
from contextlib import closing
from datetime import UTC, datetime
import json
import os
from pathlib import Path
import re

from polymarket_alpha_lab.papersim import euro_soccer_store, operating_sports_capture, sports_capture_windows
from polymarket_alpha_lab.papersim.sports_paper_peer import registered_postmaster
from polymarket_alpha_lab.papersim.store_psycopg import connect_managed, connect_sports_paper_peer


def volume(path):
    space = os.statvfs(path)
    return {"capacity_bytes": space.f_blocks * space.f_frsize, "available_bytes": space.f_bavail * space.f_frsize}


def segment(cursor, measured_at, relation, fields, selection="true", parameters=()):
    size, stored, received = fields
    # Names and expressions are constants in this module; data is bound separately.
    cursor.execute(
        f"""SELECT count(*) AS n, coalesce(sum({size}),0) AS logical,
            coalesce(sum({stored}),0) AS stored,
            count(*) FILTER (WHERE {received} > %s::timestamptz - interval '24 hours') AS n24,
            coalesce(sum({size}) FILTER (WHERE {received} > %s::timestamptz - interval '24 hours'),0) AS logical24,
            coalesce(sum({stored}) FILTER (WHERE {received} > %s::timestamptz - interval '24 hours'),0) AS stored24
            FROM {relation} WHERE {received} <= %s AND ({selection})""",
        (measured_at, measured_at, measured_at, measured_at, *parameters),
    )
    item = cursor.fetchone()
    if isinstance(item, dict):
        item = tuple(item[key] for key in ("n", "logical", "stored", "n24", "logical24", "stored24"))
    return dict(zip(("objects", "logical_bytes", "stored_payload_bytes", "new_objects_24h",
                     "new_logical_bytes_24h", "new_stored_payload_bytes_24h"), map(int, item), strict=True))


def relation_size(cursor, relation):
    cursor.execute("""SELECT pg_total_relation_size(oid) AS bytes, reltablespace = 0 AND
                   (SELECT dattablespace FROM pg_database WHERE datname=current_database()) =
                   (SELECT oid FROM pg_tablespace WHERE spcname='pg_default') AS default_volume
                   FROM pg_class WHERE oid=%s::regclass""", (relation,))
    row = cursor.fetchone()
    if isinstance(row, dict):
        row = (row["bytes"], row["default_volume"])
    if not row[1]:
        raise ValueError("relation_on_unverified_volume")
    return int(row[0])


def window_refs(cursor, at):
    prefixes = [euro_soccer_store._document_source(ns, prefix=True) for ns in
                (operating_sports_capture.NAMESPACE, sports_capture_windows.NAMESPACE)]
    cursor.execute("""SELECT content_sha256, content FROM papersim.snapshots
                   WHERE kind=%s AND fetched_at <= %s AND
                   (starts_with(source,%s) OR starts_with(source,%s))""",
                   (euro_soccer_store._DOCUMENT, at, *prefixes))
    digests = set()
    slots = 0
    for seal, raw in cursor.fetchall():
        doc = json.loads(bytes(raw))["document"]
        if doc.get("slot") not in sports_capture_windows.WINDOWS:
            continue
        slots += 1
        digests.add(seal)
        for key in ("book_sha256", "schedule_sha256", "schedule_receipt_sha256", "lineup_sha256", "lineup_receipt_sha256"):
            if doc.get(key):
                digests.add(doc[key])
        digests.update(doc.get("gamma_and_book_sha256s", []))
        for ref in doc.get("references", []):
            digests.update((ref["sha256"], ref["receipt_sha256"]))
    if any(not re.fullmatch("[a-f0-9]{64}", x) for x in digests):
        raise ValueError("invalid_window_reference")
    # Older European seals cite body hashes; include the archived receipts from the time of that window.
    cursor.execute("""SELECT content_sha256 FROM papersim.snapshots
                    WHERE kind=%s AND fetched_at <= %s AND
                    convert_from(content,'UTF8')::jsonb->>'body_sha256' = ANY(%s)""",
                   (euro_soccer_store._RECEIPT, at, sorted(digests)))
    digests.update(r[0] for r in cursor.fetchall())
    return slots, sorted(digests)


def measure(study_root):
    at = datetime.now(UTC).isoformat()
    with closing(connect_sports_paper_peer(read_only=True)) as db, db.transaction(), db.cursor() as cur:
        cur.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
        table = "football_notify.paper_book_response"
        runtime = segment(cur, at, table, ("octet_length(raw_body)", "pg_column_size(raw_body)", "first_received_at"))
        runtime["table_including_toast_indexes_bytes"] = relation_size(cur, table)
        runtime_path = registered_postmaster().data
        runtime["disk"] = volume(runtime_path)
    with closing(connect_managed(study_root)) as db, db.transaction(), db.cursor() as cur:
        cur.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
        table = "papersim.snapshots"
        fields = ("byte_length", "pg_column_size(content)", "fetched_at")
        count, refs = window_refs(cur, at)
        windows = segment(cur, at, table, fields, "content_sha256 = ANY(%s)", (refs,))
        if len(refs) != windows["objects"]:
            raise ValueError("at_least_one_window_reference_missing")
        research = segment(cur, at, table, fields)
        research.update(verified_window_objects=windows, sealed_windows=count,
                        table_including_toast_indexes_bytes=relation_size(cur, table))
        study_path = study_root / ".local/postgres/data"
        research["disk"] = volume(study_path)
    windows["available_divided_by_daily_stored_payload_days"] = (
        round(research["disk"]["available_bytes"] / windows["new_stored_payload_bytes_24h"], 2)
        if windows["new_stored_payload_bytes_24h"] else None
    )
    shared = runtime_path.stat().st_dev == study_path.stat().st_dev
    rates = [r["new_stored_payload_bytes_24h"] for r in (runtime, research)]
    for i, row in enumerate((runtime, research)):
        rate = sum(rates) if shared else rates[i]
        row["available_divided_by_daily_stored_payload_days"] = round(row["disk"]["available_bytes"]/rate, 2) if rate else None
    return dict(as_of_utc=at, hours=24, shared_filesystem=shared, paper_books=runtime, research_snapshots=research)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--study-root", type=Path, required=True)
    print(json.dumps(measure(parser.parse_args().study_root), indent=2, sort_keys=True))
