"""Compare publication-time queue contents, including what the original consumer can read."""

from contextlib import contextmanager, redirect_stdout
from copy import deepcopy
from datetime import datetime, UTC, timedelta
import io
import json
import os
from pathlib import Path
import sys
from unittest.mock import patch

from psycopg.types.json import Jsonb
import pytest

from polymarket_alpha_lab.papersim.football_scan import __main__ as cli, database, public_data
from tests.test_sports_paper_runtime_adoption import native as native
from tools.sports_paper_handoff.fx48.basketball_study.verify_native import restore_reference


NOW = datetime(2026, 11, 29, 8, tzinfo=UTC)
TABLES = ("fixture", "fixture_alias", "job", "scan_state", "source_cache")


def fixture(key, minutes, *, now=NOW, watch=False, league="epl", sport="football"):
    return {
        "id": key,
        "kickoff": (now + timedelta(minutes=minutes)).isoformat().replace("+00:00", "Z"),
        "home": "Home " + key,
        "away": "Away " + key,
        "league": league,
        "sport": sport,
        "state": "scheduled",
        "watch": watch,
    }


def seed(connect):
    with connect() as connection:
        connection.execute("CREATE ROLE scan_worker")
        connection.execute("CREATE DATABASE scan_seed TEMPLATE fx50_template")
    with connect("scan_seed") as connection:
        connection.execute("SET search_path = football_notify, pg_catalog")
        connection.execute("GRANT USAGE ON SCHEMA football_notify TO scan_worker")
        connection.execute("GRANT SELECT ON ALL TABLES IN SCHEMA football_notify TO scan_worker")
        connection.execute(
            "GRANT INSERT,UPDATE ON fixture,fixture_alias,job,scan_state,source_cache TO scan_worker"
        )
        connection.execute("""INSERT INTO binding (target_digest,marker_digest,legacy_receipt_prefix)
                              VALUES (repeat('a',64),repeat('b',64),repeat('c',16))""")
        for key, sport in (("old-football", "football"), ("old-basketball", "basketball")):
            item = fixture(key, 170, sport=sport)
            connection.execute(
                """INSERT INTO fixture(id,revision,kickoff,fixture_state,info,watch,highlight,first_seen,last_seen)
                VALUES(%s,1,%s,'scheduled',%s,false,false,%s,%s)""",
                (key, item["kickoff"], Jsonb(item), NOW - timedelta(hours=1), NOW - timedelta(hours=1)),
            )
    with connect() as connection:
        for name in ("scan_original", "scan_candidate"):
            connection.execute("CREATE DATABASE " + name + " TEMPLATE scan_seed")


def state(connection, consumer, now):
    with connection.transaction():
        connection.execute("SET TRANSACTION READ ONLY")
        rows = {
            name: [
                row["value"]
                for row in connection.execute(
                    "SELECT to_jsonb(r) AS value FROM " + name + " r ORDER BY to_jsonb(r)::text"
                ).fetchall()
            ]
            for name in TABLES
        }
        available = [
            (row["fixture_key"], row["stage"], row["revision"])
            for row in consumer.due_pregame_rows(connection, now)
        ]
        assert not connection.execute(
            "SELECT has_table_privilege(current_user,'sports_portfolio_position','INSERT') AS allowed"
        ).fetchone()["allowed"]
    return rows, available


def run(connect, name, ordinary, store, feed, consumer, *, original):
    @contextmanager
    def business(*, read_only=False):
        with connect(name) as connection:
            connection.execute("SET ROLE scan_worker")
            connection.execute("SET search_path = football_notify, pg_catalog")
            if read_only:
                connection.execute("SET default_transaction_read_only = on")
            yield connection

    def invoke(*args):
        out = io.StringIO()
        argv = ["football_daily", "scan", *args] if original else ["football_scan", *args]
        with patch.object(sys, "argv", argv), redirect_stdout(out):
            rc = ordinary.main()
        return rc, json.loads(out.getvalue())

    inputs = [fixture("tracked", 85, watch=True), fixture("standard", 120)]
    inputs[0]["review_context"] = {"unverified": True}
    moment = NOW
    partial = False
    failure = False

    def discover(now, *, hours, source_cache, calendar_access=None):
        assert now == moment and hours == 72
        assert (calendar_access is None) == original
        if calendar_access is not None:
            assert calendar_access.preview is (step == "preview")
        if failure:
            raise ValueError("synthetic unavailable")
        stats = {
            "partial": partial,
            "model_partial": True,
            "rejected": 0,
            "sources": {"fixture": {"pages": 1}},
            "window_start": now.isoformat(),
            "window_end": (now + timedelta(hours=hours)).isoformat(),
            "source_cache": {"version": 1, "retained": 2},
        }
        if calendar_access is not None:
            stats["calendar_source"] = calendar_access.status()
        return deepcopy(inputs), stats

    states = []
    binder = store if original else ordinary
    with (
        patch.object(binder, "connect", business),
        patch.object(store, "db_now", lambda _: moment),
        patch.object(feed, "discover", discover),
    ):
        for step in ("preview", "complete", "repeat", "partial", "moved", "recovered", "failed"):
            if step == "partial":
                moment += timedelta(seconds=1)
                partial = True
            if step == "moved":
                moment += timedelta(seconds=1)
                partial = False
                inputs[0] = fixture("tracked", 80, watch=True)
            if step == "recovered":
                moment += timedelta(seconds=1)
                inputs.pop(0)
            if step == "failed":
                moment += timedelta(seconds=1)
                failure = True
            rc, output = invoke("--preview") if step == "preview" else invoke()
            with business(read_only=True) as connection:
                rows, jobs = state(connection, consumer, moment)
            states.append((step, rc, output, rows, jobs))
        with connect(name) as blocker:
            blocker.execute("SELECT pg_advisory_lock(%s,%s)", (store.LOCK_NAMESPACE, store.SCAN_LOCK))
            assert invoke() == (0, {"state": "another_scan_running"})
        with connect(name) as admin:
            admin.execute("DELETE FROM football_notify.binding")
        assert invoke() == (1, {"state": "error", "reason": "notification_owner_binding_uninitialized"})
    return states


def test_scan_and_original_pregame_consumer(native, tmp_path, monkeypatch):
    root = restore_reference(tmp_path / "reference")
    monkeypatch.syspath_prepend(str(root))
    import football_daily
    import football_feed
    import football_store

    connect, _ = native
    seed(connect)
    expected = run(
        connect, "scan_original", football_daily, football_store, football_feed, football_store, original=True
    )
    new = run(connect, "scan_candidate", cli, database, public_data, football_store, original=False)
    # These scheduled fixtures have no model inputs and the source has no recorded pause.
    diagnostics = {"model_partial": True, "calendar_source": {"status": "active"}}
    for step, _, output, rows, _ in expected:
        if step != "failed":
            output.update(diagnostics)
            if step != "preview":
                (scan_state,) = rows["scan_state"]
                scan_state["summary"].update(diagnostics)
    assert new == expected
    snapshots = {step: (rc, output, rows, jobs) for step, rc, output, rows, jobs in new}
    assert not snapshots["preview"][2]["job"]
    first = snapshots["complete"]
    repeat = snapshots["repeat"]
    moved = snapshots["moved"]
    assert first[0] == 0 and first[1]["state"] == "complete" and first[1]["fixtures"] == 2
    assert len(first[2]["job"]) == len(repeat[2]["job"]) == 5
    assert set(first[3]) == {("tracked", "t90", 1), ("standard", "advance", 1)}
    (tracked,) = [row for row in first[2]["fixture"] if row["id"] == "tracked"]
    assert "review_context" not in tracked["info"]
    assert snapshots["partial"][1]["state"] == "partial"

    def missing(step, key):
        return next(row["missing_scans"] for row in snapshots[step][2]["fixture"] if row["id"] == key)

    assert missing("partial", "old-football") == missing("repeat", "old-football") == 2
    assert missing("partial", "old-basketball") == 0
    assert {
        row["state"] for row in moved[2]["job"] if row["fixture_key"] == "tracked" and row["revision"] == 1
    } == {"suppressed"}
    assert ("tracked", "t90", 2) in moved[3] and ("tracked", "t90", 1) not in moved[3]
    assert snapshots["failed"][0] == 1 and snapshots["failed"][1]["reason"] == "public_discovery_unavailable"
    assert snapshots["failed"][2]["scan_state"][0]["result"] == "failed"
    if destination := os.environ.get("FOOTBALL_SCAN_TRIAL"):
        receipt = {
            "tested_utc": datetime.now(UTC).isoformat(),
            "ordinary_runs_per_database": len(new),
            "compared_complete_business_tables": list(TABLES),
            "ordinary_cli_and_original_consumer_equivalent": True,
            "candidate_calendar_diagnostics": diagnostics,
            "private_databases": 2,
            "full_scan_queue_rows": len(first[2]["job"]),
            "due_original_consumer_stages": sorted(row[1] for row in first[3]),
            "moved_suppresses_old_revision": True,
            "worker_can_insert_paper_positions": False,
            "lock_contention": "another_scan_running",
            "missing_activation": "notification_owner_binding_uninitialized",
            "synthetic_public_discovery_inputs": True,
            "scenarios": {
                step: {
                    "exit": rc,
                    "state": out["state"],
                    "queue_rows": len(rows["job"]),
                    "consumer_due": len(jobs),
                }
                for step, rc, out, rows, jobs in new
            },
        }
        Path(destination).write_text(json.dumps(receipt, sort_keys=True, indent=2) + "\n")
