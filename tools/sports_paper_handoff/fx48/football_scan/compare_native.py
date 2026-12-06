"""Compare publication-time queue contents, including what the original consumer can read."""

from contextlib import contextmanager, nullcontext, redirect_stdout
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
        connection.execute("CREATE DATABASE scan_archive")
    with connect("scan_archive") as archive:
        archive.execute("CREATE TABLE public.discovery_receipt (step text PRIMARY KEY)")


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

    @contextmanager
    def managed_archive(root):
        assert root.is_absolute() and step != "preview"
        with connect("scan_archive") as archive:
            yield archive

    def discover(now, *, hours, source_cache, calendar_access=None, pitchapi_connection=None):
        assert now == moment and hours == 72
        assert (calendar_access is None) == original
        assert (pitchapi_connection is None) == (original or step == "preview")
        if calendar_access is not None:
            assert calendar_access.preview is (step == "preview")
        if failure:
            raise ValueError("synthetic unavailable")
        if pitchapi_connection is not None:
            assert pitchapi_connection.execute("SELECT current_database() AS db").fetchone()["db"] == "scan_archive"
            pitchapi_connection.execute("INSERT INTO public.discovery_receipt VALUES (%s)", (step,))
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
        nullcontext() if original else patch.object(ordinary, "connect_managed", managed_archive),
    ):
        with business(read_only=True) as connection:
            before_preview = state(connection, consumer, moment)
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
            if step == "preview":
                assert (rows, jobs) == before_preview
                with connect("scan_archive") as archive:
                    assert archive.execute("SELECT step FROM public.discovery_receipt").fetchall() == []
            states.append((step, rc, output, rows, jobs))
        with connect(name) as blocker:
            blocker.execute("SELECT pg_advisory_lock(%s,%s)", (store.LOCK_NAMESPACE, store.SCAN_LOCK))
            assert invoke() == (0, {"state": "another_scan_running"})
        with connect(name) as admin:
            admin.execute("DELETE FROM football_notify.binding")
        assert invoke() == (1, {"state": "error", "reason": "notification_owner_binding_uninitialized"})
    with connect("scan_archive") as archive:
        receipts = [row["step"] for row in archive.execute("SELECT step FROM public.discovery_receipt ORDER BY step")]
        assert receipts == ([] if original else ["complete", "moved", "partial", "recovered", "repeat"])
    return states


def compare_runs(reference, candidate):
    offsets = {"preview": 0, "complete": 0, "repeat": 0, "partial": 1, "moved": 2, "recovered": 3, "failed": 4}
    last_success = last_complete = None
    for step, original, actual in zip(offsets, reference, candidate, strict=True):
        reference_step, rc, output, rows, jobs = original
        assert reference_step == step
        assert set(rows) == set(TABLES)
        at = NOW + timedelta(seconds=offsets[step])
        if step == "failed":
            assert rc == 1 and output == {"state": "error", "reason": "public_discovery_unavailable"}
            revised_output = output
            original_result = revised_result = "failed"
            original_summary = revised_summary = {"error": "public_discovery_unavailable"}
        else:
            required = 1 if step == "recovered" else 2
            partial = step == "partial"
            original_result = "partial" if partial else "complete"
            original_summary = {
                "fixtures": required, "highlighted": 0, "leagues": 1, "matched": 0, "modeled": 0,
                "partial": partial, "rejected": 0, "sources": {"fixture": {"pages": 1}},
                "window_start": at.isoformat(), "window_end": (at + timedelta(hours=72)).isoformat(),
            }
            assert rc == 0 and output == original_summary | {"state": original_result}
            revised_output = original_summary | {
                "state": "partial" if partial else "blocked", "acquisition_state": original_result,
                "model_state": "blocked", "model_partial": True, "calendar_source": {"status": "active"},
                "model_coverage": {"required": required, "modeled": 0, "missing": required, "status": "blocked"},
                "missing_model_reasons": {"unknown": required}, "research_xg_modeled": 0,
            }
            revised_summary = revised_output
            revised_result = "partial"
            if step != "preview":
                last_success = at.isoformat()
                if not partial:
                    last_complete = last_success
        if step == "preview":
            assert rows["scan_state"] == []
            expected_rows = rows
        else:
            original_state = {
                "singleton": True, "started_at": at.isoformat(), "finished_at": at.isoformat(),
                "last_success_at": last_success, "last_complete_at": last_complete,
                "result": original_result, "summary": original_summary,
            }
            assert rows["scan_state"] == [original_state]
            # This sample never acquires a model. A successful partial scan cannot advance last_complete_at.
            revised_state = original_state | {"last_complete_at": None, "result": revised_result, "summary": revised_summary}
            expected_rows = rows | {"scan_state": [revised_state]}
        assert actual == (step, rc, revised_output, expected_rows, jobs)


def test_scan_and_original_pregame_consumer(native, tmp_path, monkeypatch):
    root = restore_reference(tmp_path / "reference")
    monkeypatch.syspath_prepend(str(root))
    import football_daily
    import football_feed
    import football_store

    connect, _ = native
    seed(connect)
    reference = run(
        connect, "scan_original", football_daily, football_store, football_feed, football_store, original=True
    )
    new = run(connect, "scan_candidate", cli, database, public_data, football_store, original=False)
    compare_runs(reference, new)
    snapshots = {step: (rc, output, rows, jobs) for step, rc, output, rows, jobs in new}
    assert not snapshots["preview"][2]["job"]
    first = snapshots["complete"]
    repeat = snapshots["repeat"]
    moved = snapshots["moved"]
    assert first[0] == 0 and first[1]["state"] == "blocked" and first[1]["fixtures"] == 2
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
            "ordinary_cli_and_original_consumer_equivalent": False,
            "queues_and_original_consumer_equivalent": True,
            "reference_cli_and_scan_state_verified_exactly": True,
            "preview_unchanged_business_rows_and_archive": True,
            "candidate_calendar_diagnostics": {"calendar_source": first[1]["calendar_source"],
                                               "model_partial": first[1]["model_partial"]},
            "private_databases": 2,
            "private_archive_databases": 1,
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
                    "reference_state": original[2]["state"],
                    "acquisition_state": out.get("acquisition_state"),
                    "model_state": out.get("model_state"),
                    "model_coverage": out.get("model_coverage"),
                    "stored_result": rows["scan_state"][0]["result"] if rows["scan_state"] else None,
                    "reference_stored_result": original[3]["scan_state"][0]["result"] if original[3]["scan_state"] else None,
                    "last_complete_at": rows["scan_state"][0]["last_complete_at"] if rows["scan_state"] else None,
                    "queue_rows": len(rows["job"]),
                    "consumer_due": len(jobs),
                }
                for (step, rc, out, rows, jobs), original in zip(new, reference, strict=True)
            },
        }
        Path(destination).write_text(json.dumps(receipt, sort_keys=True, indent=2) + "\n")
