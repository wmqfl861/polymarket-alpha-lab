"""Exercise football discovery and scanned queue activation through the project entry."""

from datetime import datetime, UTC, timedelta
from urllib.parse import urlsplit

import pytest

from polymarket_alpha_lab.papersim.football_scan import __main__ as cli
from polymarket_alpha_lab.papersim.football_scan import clubs, database, public_data
from tests.test_sports_paper_runtime_adoption import db as db, native as native


def test_discover_uses_public_event_and_reports_unavailable_domestic_input(monkeypatch, tmp_path):
    now = datetime(2026, 11, 29, 8, tzinfo=UTC)
    event = {
        "id": "129",
        "slug": "epl-home-away-2026-11-29",
        "gameId": "81",
        "startTime": (now + timedelta(hours=2)).isoformat(),
        "title": "Home vs. Away",
        "teams": [
            {"ordering": "home", "id": "10", "name": "Home"},
            {"ordering": "away", "id": "20", "name": "Away"},
        ],
    }

    def fetch(url, _budget, clock):
        path = urlsplit(url).path
        if path == "/sports":
            return [{"sport": "epl", "tags": public_data.SOCCER_TAG}], clock()
        assert path == "/events"
        return [event], clock()

    def missing_calendar(*_args, **_kwargs):
        raise OSError("calendar unavailable in fixture")

    monkeypatch.setattr(public_data, "_public", fetch)
    monkeypatch.setattr(public_data, "_clock", lambda stamp: lambda: stamp)
    monkeypatch.setattr(clubs, "PUBLIC_SEEDS", [tmp_path / "empty"])
    monkeypatch.setattr(clubs.fotmob, "fetch_fotmob_league", missing_calendar)
    rows, stats = public_data.discover(now)
    assert len(rows) == 1
    assert rows[0]["kickoff"] == public_data.utc_iso(now + timedelta(hours=2))
    assert rows[0]["league"] == "epl" and (rows[0]["home"], rows[0]["away"]) == ("Home", "Away")
    assert rows[0]["reason"] == "赛程源暂不可用，仅观察"
    assert stats["partial"] is False and stats["model_partial"] is True
    assert stats["events"] == 1 and stats["modeled"] == 0
    assert all(row["error"] == "calendar_unavailable" for row in stats["sources"]["fotmob"].values())


def test_native_activation_and_preflight_are_read_only(db):
    connect, _ = db
    with connect() as connection:
        connection.execute("SET search_path = football_notify, pg_catalog")
        with connection.transaction():
            connection.execute("SET TRANSACTION READ ONLY")
            with pytest.raises(database.StoreError, match="notification_owner_binding_uninitialized"):
                cli.preflight(connection)
        connection.execute("""INSERT INTO binding (target_digest,marker_digest,legacy_receipt_prefix)
                              VALUES (repeat('a',64),repeat('b',64),repeat('c',16))""")
        with connection.transaction():
            connection.execute("SET TRANSACTION READ ONLY")
            assert cli.preflight(connection) == {"state": "ready", "task": "scan"}
            assert database.binding(connection) is None
            assert connection.execute("SELECT COUNT(*) AS n FROM job").fetchone()["n"] == 0
