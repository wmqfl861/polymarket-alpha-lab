"""Exercise football discovery and scanned queue activation through the project entry."""

from datetime import datetime, UTC, timedelta
from urllib.parse import urlsplit

import pytest

from polymarket_alpha_lab.papersim.football_scan import __main__ as cli
from polymarket_alpha_lab.papersim.football_scan import clubs, database, public_data, service
from tests.test_sports_paper_runtime_adoption import db as db, native as native


@pytest.mark.parametrize("league", ["por", "scop", "bel1", "nor", "tur", "bra", "uru1", "uzb1", "col2", "aseanc",
                                     "bel2", "epl"])
@pytest.mark.parametrize("highlight", [False, True])
def test_discovery_distinguishes_registered_research_without_changing_watch(league, highlight):
    now = datetime(2026, 12, 6, tzinfo=UTC)
    event = {"id": "12", "gameId": "34", "slug": f"{league}-home-away-2026-12-06", "featured": highlight,
             "startTime": (now + timedelta(hours=2)).isoformat(), "title": "Home vs. Away"}
    fixtures, rejected = public_data._event_fixtures({"12": event}, {"12"}, now, now + timedelta(days=1), {})
    game, = fixtures
    assert rejected == 0
    if league == "epl":
        assert game["reason"] == "联赛模型复核"
    elif league == "bel2":
        assert game["reason"] == ("重点比赛，联赛未纳入模型" if highlight else "联赛未纳入模型，仅观察")
    else:
        assert game["reason"] == "联赛已登记研究模型"
    assert game["watch"] == (highlight or league == "epl")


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
    assert rows[0]["source_failure"]["provider"] == "fotmob"
    assert rows[0]["source_failure"]["reason_code"] == "calendar_unavailable"
    assert stats["partial"] is False and stats["model_partial"] is True
    assert stats["events"] == 1 and stats["modeled"] == 0
    failures = [row for row in stats["sources"]["fotmob"].values()
                if row.get("error") == "calendar_unavailable"]
    assert failures and all(row["category"] == "connection_error" for row in failures)


def test_discover_passes_managed_connection_to_model_refresh(monkeypatch):
    now = datetime(2026, 11, 29, 8, tzinfo=UTC)
    connection = object()
    observed = {}

    def fetch(url, _budget, clock):
        if urlsplit(url).path == "/sports":
            return [{"sport": "epl", "tags": public_data.SOCCER_TAG}], clock()
        return [], clock()

    def refresh(fixtures, clock, source_cache, *, calendar_access, pitchapi_connection):
        observed["connection"] = pitchapi_connection
        assert fixtures == []
        return {"pitchapi": {"status": "active", "requests": 0}}, source_cache

    monkeypatch.setattr(public_data, "_public", fetch)
    monkeypatch.setattr(public_data, "_clock", lambda stamp: lambda: stamp)
    monkeypatch.setattr(clubs, "refresh_models", refresh)

    rows, stats = public_data.discover(now, hours=24, pitchapi_connection=connection)

    assert rows == []
    assert stats["sources"]["pitchapi"] == {"status": "active", "requests": 0}
    assert observed["connection"] is connection


def test_scan_summary_reports_zero_model_coverage_as_blocked():
    now = datetime(2026, 11, 29, 8, tzinfo=UTC)
    fixtures = [({"id": "epl-1", "league": "epl", "state": "scheduled"}, now)]

    summary = service.scan_summary({"partial": False, "model_partial": True}, fixtures, 0)

    assert summary["state"] == "blocked"
    assert summary["partial"] is False
    assert summary["acquisition_state"] == "complete"
    assert summary["model_state"] == "blocked"
    assert summary["model_coverage"] == {
        "required": 1,
        "modeled": 0,
        "missing": 1,
        "status": "blocked",
    }


def test_scan_summary_reports_partial_model_coverage_as_degraded():
    now = datetime(2026, 11, 29, 8, tzinfo=UTC)
    fixtures = [
        ({"id": "epl-1", "league": "epl", "state": "scheduled", "model": {"p": 0.6}}, now),
        ({"id": "epl-2", "league": "epl", "state": "scheduled"}, now),
    ]

    summary = service.scan_summary({"partial": False, "model_partial": True}, fixtures, 0)

    assert summary["state"] == "degraded"
    assert summary["partial"] is False
    assert summary["model_state"] == "partial"
    assert summary["model_coverage"] == {
        "required": 2,
        "modeled": 1,
        "missing": 1,
        "status": "partial",
    }


def test_scan_summary_reports_complete_model_coverage():
    now = datetime(2026, 11, 29, 8, tzinfo=UTC)
    fixtures = [
        ({"id": "epl-1", "league": "epl", "state": "scheduled", "model": {"p": 0.6}}, now),
        ({"id": "epl-2", "league": "epl", "state": "scheduled", "model": {"p": 0.4}}, now),
    ]

    summary = service.scan_summary({"partial": False, "model_partial": False}, fixtures, 0)

    assert summary["state"] == "complete"
    assert summary["model_state"] == "complete"
    assert summary["model_coverage"] == {
        "required": 2,
        "modeled": 2,
        "missing": 0,
        "status": "complete",
    }


def test_scan_summary_marks_unsupported_fixture_coverage_not_applicable():
    now = datetime(2026, 11, 29, 8, tzinfo=UTC)
    fixtures = [({"id": "other-1", "league": "mls", "state": "scheduled"}, now)]

    summary = service.scan_summary({"partial": False, "model_partial": False}, fixtures, 0)

    assert summary["state"] == "complete"
    assert summary["model_state"] == "not_applicable"
    assert summary["model_coverage"] == {
        "required": 0,
        "modeled": 0,
        "missing": 0,
        "status": "not_applicable",
    }


def test_basketball_summary_counts_both_nba_models_once_and_keeps_college_in_its_own_scan():
    from polymarket_alpha_lab.papersim.basketball_scan import league_feed

    now = datetime(2026, 11, 29, 8, tzinfo=UTC)
    ratings = {"model_version": league_feed.models.NBA_RATINGS_VERSION}
    fixtures = [
        ({"league": "nba", "model": {"model_version": league_feed.models.NBA_VERSION},
          "nba_ratings_model": ratings}, now),
        ({"league": "nba", "nba_ratings_model": ratings}, now),
        ({"league": "bkbbl"}, now), ({"league": "cbb"}, now),
        ({"league": "nba", "state": "postponed"}, now),
    ]
    summary = service.scan_summary({"partial": False}, fixtures, 0, modeled_leagues=league_feed.RESEARCH_LEAGUES,
                                   model_keys=("model", "nba_ratings_model"))
    assert summary["state"] == "degraded"
    assert summary["acquisition_state"] == "complete"
    assert summary["model_coverage"] == {"required": 3, "modeled": 2, "missing": 1, "status": "partial"}


def test_zero_model_coverage_persists_as_partial_scan_state(monkeypatch):
    now = datetime(2026, 11, 29, 8, tzinfo=UTC)
    fixture = {
        "id": "epl-1",
        "home": "Home",
        "away": "Away",
        "league": "epl",
        "kickoff": (now + timedelta(hours=2)).isoformat(),
    }
    persisted = []

    class Connection:
        class Transaction:
            def __enter__(self):
                return self

            def __exit__(self, *_args):
                return False

        def transaction(self):
            return self.Transaction()

        def execute(self, *_args):
            return None

    monkeypatch.setattr(database, "binding", lambda _connection: None)
    monkeypatch.setattr(database, "lock_scan", lambda _connection: True)
    monkeypatch.setattr(database, "db_now", lambda _connection: now)
    monkeypatch.setattr(database, "CalendarEvents", lambda _connection: object())
    monkeypatch.setattr(database, "source_cache", lambda _connection: None)
    monkeypatch.setattr(database, "lock_queue", lambda _connection: None)
    monkeypatch.setattr(database, "save_source_cache", lambda *_args: None)
    monkeypatch.setattr(service, "CalendarAccess", lambda *_args, **_kwargs: object())
    monkeypatch.setattr(
        database,
        "save_scan_state",
        lambda _connection, _started, _finished, state, summary: persisted.append((state, summary)),
    )
    monkeypatch.setattr(service, "replace_fixture", lambda *_args: {"id": "epl-1"})
    monkeypatch.setattr(
        public_data,
        "discover",
        lambda *_args, **_kwargs: ([fixture], {"partial": False, "model_partial": True}),
    )

    summary = service.scan(Connection())

    assert summary["state"] == "blocked"
    assert summary["model_coverage"]["modeled"] == 0
    assert persisted[0][0] == "partial"
    assert persisted[0][1]["state"] == "blocked"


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
