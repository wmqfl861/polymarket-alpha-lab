"""Exercise source refusals, recovery and peer locking against isolated PostgreSQL."""

from contextlib import contextmanager
from datetime import timedelta
from io import BytesIO
import json
from urllib.error import HTTPError

import pytest

from polymarket_alpha_lab.papersim import euro_soccer_store as archive, fotmob, source_pauses
from polymarket_alpha_lab.papersim.football_evidence import __main__ as cli, collect
from tests.test_sports_paper_runtime_adoption import db as db, native as native


def test_evidence_cli_persists_first_refusal_across_workers_ticks_and_failed_summary(db, monkeypatch, capsys):
    connect, _ = db

    @contextmanager
    def open_session(*, read_only):
        with connect() as connection:
            connection.execute("SET search_path = football_notify, pg_catalog")
            connection.read_only = read_only
            yield connection

    with connect() as conn:
        start = collect.store.db_now(conn)
    calls = []

    def due(connection, now, phase):
        assert phase == "close"
        return {
            (str(i), 1): [{"fixture_id": str(i), "provider_league_id": "47", "team_ids": ["201", "202"],
                            "kickoff": start + timedelta(minutes=2)}]
            for i in range(10, 17)
        }

    def refuse(request, **kwargs):
        calls.append(request)
        raise HTTPError(request.full_url, 401, "synthetic refusal", None, BytesIO())

    monkeypatch.setattr(cli.service, "connect", open_session)
    monkeypatch.setattr(collect, "_due_contracts", due)
    monkeypatch.setattr(fotmob.urllib.request, "urlopen", refuse)
    with monkeypatch.context() as broken:
        def fail(*args):
            raise RuntimeError("synthetic_summary_failure")

        broken.setattr(cli.service, "save_cache", fail)
        with pytest.raises(SystemExit, match="football_evidence_failed_RuntimeError"):
            cli.main([])
    assert len(calls) == 1

    with open_session(read_only=False) as conn:
        events = source_pauses.CacheEvents(conn)
        first = archive.source_status(events, source_pauses.EVIDENCE_PAUSE)
        assert first["state"] == "paused" and first["pause"]["http_status"] == 401
        initial = events.latest(source_pauses.EVIDENCE_PAUSE)
        # A competing operator session cannot release a collection currently in progress.
        with connect() as other:
            _, spec, keys = source_pauses._peer_scope("football-evidence")
            with source_pauses._peer_lock(conn, spec, keys):
                result = source_pauses._inspect_or_release(source_pauses.CacheEvents(other),
                            source_pauses.EVIDENCE_PAUSE, source_pauses._peer_lock(other, spec, keys),
                            first["pause_sha256"], "isolated recovery")
                assert result["state"] == "busy"
        for seconds in (10, 26):
            with monkeypatch.context() as tick:
                tick.setattr(collect.store, "db_now", lambda _: start + timedelta(seconds=seconds))
                cli.main([])
            assert json.loads(capsys.readouterr().out)["pause_sha256"] == first["pause_sha256"]
        assert len(calls) == 1

        monkeypatch.setattr(source_pauses, "connect_sports_paper_peer", lambda *, read_only: connect())
        assert source_pauses.main(["football-evidence", "--resume", first["pause_sha256"],
                                   "--basis", "owner authorized synthetic retry"]) == 0
        assert json.loads(capsys.readouterr().out)["state"] == "active"
        cli.main([])
        second = json.loads(capsys.readouterr().out)
        assert second["state"] == "paused" and second["pause_sha256"] != first["pause_sha256"]
        assert len(calls) == 2 and events.latest(source_pauses.EVIDENCE_PAUSE) == initial
        assert source_pauses.main(["football-evidence", "--resume", first["pause_sha256"],
                                   "--basis", "stale approval"]) == 1
        assert json.loads(capsys.readouterr().out)["reason"] == "calendar_pause_reference_mismatch"
        assert archive.source_status(events, source_pauses.EVIDENCE_PAUSE) == second
