"""Persistent seven-league FotMob source pauses through the football scan entry point."""

from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
import json
from threading import Barrier

import pytest

from polymarket_alpha_lab.papersim import euro_soccer_store as policy
from polymarket_alpha_lab.papersim.football_scan import __main__ as cli
from polymarket_alpha_lab.papersim.football_scan import database
from tests.test_sports_paper_runtime_adoption import db as db, native as native


@pytest.fixture
def calendar_peer(db, monkeypatch):
    new_connection, _ = db

    def connect(*, read_only=False):
        connection = new_connection()
        connection.execute("SET search_path = football_notify, pg_catalog")
        if read_only:
            connection.execute("SET default_transaction_read_only = on")
        return connection

    with connect() as connection:
        connection.execute("""INSERT INTO binding (target_digest,marker_digest,legacy_receipt_prefix)
                              VALUES (repeat('a',64),repeat('b',64),repeat('c',16))""")
    monkeypatch.setattr(cli, "connect", connect)
    return connect


def pause(status):
    return {"scope": database.CALENDAR_SCOPE, "league": "epl", "season": "2026/2027",
            "failed_utc": "2026-12-02T14:00:00+00:00", "category": "http_refused", "http_status": status}


def test_cli_recovers_only_the_exact_pause_and_preserves_each_recovery(calendar_peer, capsys):
    def run(*args, code=0):
        assert cli.main(args) == code
        return json.loads(capsys.readouterr().out)

    assert run("--calendar-status") == {"scope": database.CALENDAR_SCOPE, "status": "active", "last_recovery": None}
    with calendar_peer() as connection:
        store = database.CalendarEvents(connection)
        first_key = policy.calendar_state(store)[0]
        first = store.save(first_key, pause(401))
        assert store.save(first_key, pause(403)) == first
        first_digest = sha256(policy.document_bytes(first_key, first)).hexdigest()
        other_scope = {key: value for key, value in first.items() if key != "scope"}
        foreign_digest = sha256(policy.document_bytes(first_key, other_scope)).hexdigest()
        assert first_digest != foreign_digest
        assert database.lock_scan(connection)
        assert run("--calendar-status")["pause_sha256"] == first_digest
        busy = run("--resume-calendar", first_digest, "--basis", "owner decision", code=1)
        assert busy == {"state": "error", "reason": "another_scan_running"}
    rejected = run("--resume-calendar", foreign_digest, "--basis", "different scope", code=1)
    assert rejected["reason"] == "calendar_pause_reference_mismatch"
    assert run("--calendar-status")["pause_sha256"] == first_digest
    recovered = run("--resume-calendar", first_digest, "--basis", "owner decision")
    assert recovered["last_recovery"]["pause_sha256"] == first_digest
    assert run("--resume-calendar", first_digest, "--basis", "owner decision") == recovered
    assert run("--calendar-status") == recovered
    with calendar_peer() as connection:
        store = database.CalendarEvents(connection)
        next_key, active_pause, _, first_recovery = policy.calendar_state(store)
        assert next_key != first_key and active_pause is None and first_recovery == recovered["last_recovery"]
        assert store.save(next_key, pause(429))["http_status"] == 429
    second = run("--calendar-status")
    assert second["http_status"] == 429 and second["pause_sha256"] != first_digest
    stale = run("--resume-calendar", first_digest, "--basis", "owner decision", code=1)
    invalid_basis = run("--resume-calendar", second["pause_sha256"], "--basis", " ", code=1)
    assert stale["reason"] == "calendar_pause_reference_mismatch"
    assert invalid_basis["reason"] == "calendar_recovery_basis_required"
    assert run("--calendar-status") == second
    final = run("--resume-calendar", second["pause_sha256"], "--basis", "new decision")
    assert final["last_recovery"]["pause_sha256"] == second["pause_sha256"]
    assert run("--calendar-status") == final


def test_concurrent_first_writers_share_one_committed_record_outside_feed_cache(calendar_peer):
    barrier = Barrier(2)
    key = "calendar-source/fotmob/paused"

    def save(status):
        with calendar_peer() as connection:
            barrier.wait(timeout=5)
            return database.CalendarEvents(connection).save(key, pause(status))

    with ThreadPoolExecutor(max_workers=2) as writers:
        first, other = writers.map(save, (401, 403))
    assert first == other and first in (pause(401), pause(403))
    with calendar_peer() as connection:
        database.save_source_cache(connection, {"version": 1})
        events = database.CalendarEvents(connection)
        with pytest.raises(RuntimeError, match="queue failed"):
            with connection.transaction():
                with pytest.raises(database.StoreError, match="requires_idle_connection"):
                    events.save("new-key", pause(429))
                database.save_source_cache(connection, {"version": 2})
                raise RuntimeError("queue failed")
    with calendar_peer(read_only=True) as connection:
        assert database.source_cache(connection) == {"version": 1}
        assert database.CalendarEvents(connection).latest(key) == first
        assert database.CalendarEvents(connection).latest("new-key") is None
        assert connection.execute("SELECT count(*) AS n FROM source_cache").fetchone()["n"] == 2


@pytest.mark.parametrize("args", [("--resume-calendar", "a" * 64), ("--calendar-status", "--basis", "unbound")])
def test_recovery_requires_explicit_digest_and_basis(args, monkeypatch):
    monkeypatch.setattr(cli, "connect", lambda **_: pytest.fail("invalid command reached the database"))
    with pytest.raises(SystemExit) as error:
        cli.main(args)
    assert error.value.code == 2
