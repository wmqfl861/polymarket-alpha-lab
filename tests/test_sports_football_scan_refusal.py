"""Follow the operating scan from refusal to a second owner-controlled pause."""
from datetime import UTC, datetime, timedelta

from polymarket_alpha_lab.papersim import euro_soccer_store as events, fotmob
from polymarket_alpha_lab.papersim.football_scan import clubs, public_data, service
from polymarket_alpha_lab.papersim.football_scan.calendar_access import CalendarAccess, calendar_failure


class MemoryEvents(dict):
    latest = dict.get
    save = dict.setdefault


def test_football_scan_pauses_all_league_requests_and_retains_refusal_after_restart(monkeypatch, tmp_path):
    now = datetime(2026, 12, 2, 12, tzinfo=UTC)
    source = MemoryEvents()
    requests = []
    event = {"id": "129", "slug": "epl-home-away-2026-12-02", "gameId": "81",
             "startTime": (now + timedelta(hours=3)).isoformat(), "title": "Home vs. Away",
             "teams": [{"ordering": "home", "id": "10", "name": "Home"},
                       {"ordering": "away", "id": "20", "name": "Away"}]}

    def gamma(url, budget, clock):
        if "/sports" in url:
            return [{"sport": "epl", "tags": public_data.SOCCER_TAG}], clock()
        return [event], clock()

    def refused(competition, season, deadline, clock):
        requests.append((competition, season))
        raise fotmob.FotMobSourceRefusal("http_refused", 401 if len(requests) == 1 else 429)

    def scan(*, preview=False):
        rows, stats = public_data.discover(now, hours=24, calendar_access=CalendarAccess(source, preview=preview))
        summary = service.scan_summary(stats, [(row, now + timedelta(hours=3)) for row in rows], 0)
        assert len(rows) == 1 and "model" not in rows[0]
        assert summary["partial"] is False and summary["model_partial"] is True
        return summary["calendar_source"]

    monkeypatch.setattr(public_data, "_public", gamma)
    monkeypatch.setattr(clubs, "PUBLIC_SEEDS", [tmp_path / "empty"])
    monkeypatch.setattr(clubs, "_calendar", refused)
    monkeypatch.setattr(events, "_utc_now", lambda: now + timedelta(seconds=1))

    assert scan(preview=True) == {"status": "active"}
    assert not requests and not source
    first = scan()
    assert first["status"] == "paused" and first["http_status"] == 401
    assert first["since_utc"] and len(first["pause_sha256"]) == 64
    original = dict(source)
    assert scan() == scan(preview=True) == first
    assert len(requests) == 1 and original == source
    events.recover_calendar(source, first["pause_sha256"], "owner approved one further request")
    second = scan()
    assert len(requests) == 2 and second["http_status"] == 429
    assert second["pause_sha256"] != first["pause_sha256"]
    assert scan() == second and len(requests) == 2
    assert all(source[key] == value for key, value in original.items())


def test_calendar_failure_classifies_a_transient_error_without_pausing():
    from urllib.error import HTTPError

    from polymarket_alpha_lab.papersim.adapters.contracts import BudgetExhaustedError

    error = BudgetExhaustedError("requests_exhausted")
    error.__cause__ = HTTPError(None, 503, "", {}, None)
    assert calendar_failure(error) == {"error": "calendar_unavailable", "category": "http_error", "http_status": 503}


def test_recovery_requires_a_new_current_season_receipt_before_running_the_model(monkeypatch, tmp_path):
    from polymarket_alpha_lab.papersim.football_scan import lineups

    now = datetime(2026, 12, 2, 12, tzinfo=UTC)
    old_time = now - timedelta(minutes=2)
    kickoff = (now + timedelta(hours=4)).isoformat()
    match = {"home": "Home", "away": "Away", "home_short": "Home", "away_short": "Away",
             "home_id": "10", "away_id": "20", "kickoff": kickoff, "state": "scheduled", "score": [], "round": 12}
    fixture = {"home": "Home", "away": "Away", "home_alias": "Home", "away_alias": "Away",
               "league": "epl", "state": "scheduled", "kickoff": kickoff}
    block = {"calendar": {"7": match}, "calendar_at": old_time.isoformat(), "results": {}}
    cached = {"version": 1, "seasons": {"epl:2026": block, "epl:2025": block}}
    source = MemoryEvents()
    access = CalendarAccess(source)
    access.record_refusal("epl", 2026, old_time, fotmob.FotMobSourceRefusal("http_refused", 401))
    monkeypatch.setattr(events, "_utc_now", lambda: now - timedelta(minutes=1))
    events.recover_calendar(source, access.status()["pause_sha256"], "owner approved one further request")

    monkeypatch.setattr(clubs, "COMPETITIONS", {"epl": clubs.COMPETITIONS["epl"]})
    monkeypatch.setattr(clubs, "PUBLIC_SEEDS", [tmp_path / "empty"])
    monkeypatch.setattr(clubs, "_calendar", lambda *args: block | {"calendar_at": now.isoformat()})
    monkeypatch.setattr(clubs, "_fixture_model", lambda fixture, match, setup, current, prior, at:
                        {"observed_at": current["calendar_at"]})
    monkeypatch.setattr(lineups, "refresh", lambda *args: None)

    preview = fixture.copy()
    clubs.refresh_models([preview], lambda: now, cached, calendar_access=CalendarAccess(source, preview=True))
    assert "model" not in preview
    live = fixture.copy()
    clubs.refresh_models([live], lambda: now, cached, calendar_access=CalendarAccess(source))
    assert live["fixture_id"] == "7" and live["model"]["observed_at"] == now.isoformat()
    assert block["calendar_at"] == old_time.isoformat()
