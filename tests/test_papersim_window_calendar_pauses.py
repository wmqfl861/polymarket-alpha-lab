"""Registered pause and recovery must cover secondary readers of the same calendar."""
from datetime import UTC, date, datetime, timedelta
from hashlib import sha256
import json
from types import SimpleNamespace

import pytest

from polymarket_alpha_lab.papersim import euro_soccer_coverage as europe, euro_soccer_store as archive
from polymarket_alpha_lab.papersim import operating_sports_calendars as calendars
from polymarket_alpha_lab.papersim.football_scan.database import CalendarEvents
from tests.test_papersim_euro_soccer_sources import calendar, row
from tests.test_papersim_euro_soccer_store import NATIVE
from tests.test_papersim_report_store_native import _managed_test_postgres, repo as repo
from tests.test_sports_football_calendar_events import calendar_peer as calendar_peer, pause
from tests.test_sports_paper_runtime_adoption import db as db, native as native
from tools.sports_market_windows import operating


WEEK = date(2026, 11, 30)
TIP = datetime(2026, 12, 2, 18, tzinfo=UTC)


@NATIVE
def test_five_league_weekly_coverage_obeys_legacy_pause_and_rechecks_only_after_owner_recovery(repo, monkeypatch):
    root = repo[0]
    attempts = []
    current = [None]
    def download(request):
        attempts.append(request["url"])
        if current[0] is None:
            raise archive.PublicFetchError("refused", "http_refused", 401)
        return current[0]

    with _managed_test_postgres(root, monkeypatch) as (_, connection):
        study = archive.StudyStore(connection)
        old_key = "calendar-source/fotmob/paused"
        original = {"league": "por", "season": "2026/2027", "category": "http_refused",
                    "http_status": 401, "failed_utc": "2026-11-30T08:00:00+00:00"}
        study.save(old_key, original)
        monkeypatch.setattr(archive, "_download", download)
        def coverage():
            return europe.read_coverage(root, WEEK, leagues={"por"})["leagues"]["por"]
        def resume():
            status = archive.calendar_status(study)
            return archive.recover_calendar(study, status["pause_sha256"], "isolated owner instruction")

        assert coverage() == {"scheduled": None, "schedule_gap": "independent_calendar_unavailable/http_refused"}
        assert not attempts
        resume()
        assert coverage()["scheduled"] is None and len(attempts) == 1
        assert coverage()["scheduled"] is None and len(attempts) == 1
        resume()
        current[0] = calendar("por", "2026/2027", [row(10, kickoff=TIP)])
        result = coverage()
        assert result["scheduled"] == 1 and len(attempts) == 2
        assert study.latest(old_key) == original
        assert archive.calendar_status(study)["status"] == "active"


def test_unbound_operating_football_honors_seven_league_pause_and_keeps_other_calendar_and_books(calendar_peer, monkeypatch):
    monkeypatch.setattr(calendars, "connect_sports_paper_peer", calendar_peer)
    valid = json.dumps({"details": {"id": 47, "selectedSeason": "2026/2027"},
                        "fixtures": {"allMatches": [row(54, kickoff=TIP)]}}).encode()
    responses = iter((valid, b"<!--proxy--><HTML>wait</HTML>", valid))
    calls = []
    def fetch(url, *, max_age, decode_calendar):
        raw = next(responses)
        calls.append((url, max_age))
        at = datetime.now(UTC)
        return SimpleNamespace(payload=decode_calendar(raw, at), received_at=at,
                               sha256=sha256(raw).hexdigest(), receipt_sha256="b"*64)
    store = SimpleNamespace(fetch=fetch)
    basketball_reads = []
    def other(*args):
        basketball_reads.append(True)
        return [], []
    monkeypatch.setattr(calendars, "_espn", other)
    def both():
        games, sources, missing = calendars.for_week(store, WEEK, None, None, leagues={"epl", "nba"})
        assert "nba" in sources and "nba" not in missing
        return games, missing
    old_key = "calendar-source/fotmob/paused"
    original = pause(429)
    with calendar_peer() as owner:
        events = CalendarEvents(owner)
        events.save(old_key, original)
        def resume():
            receipt = archive.calendar_status(events)
            return archive.recover_calendar(events, receipt["pause_sha256"], "isolated owner instruction")

        assert both() == ([], {"epl":"independent_calendar_unavailable/http_refused"})
        assert not calls and basketball_reads
        # The unbound fixture still receives the existing market-collection call and a visible calendar gap.
        monkeypatch.setattr(operating, "connect_managed", lambda root: SimpleNamespace(close=lambda: None))
        monkeypatch.setattr(operating.capture, "MarketStore", lambda connection: store)
        observed = []
        monkeypatch.setattr(operating.capture, "capture_fixture", lambda info,*args: observed.append(info["id"]) or True)
        info = {"id":"operating-game", "league":"epl", "home":"H", "away":"A", "kickoff":TIP.isoformat()}
        scan = operating.scan(None,[info],None,None)
        assert observed == [info["id"]] and scan == {"saved":1, "football_calendar_gaps":{
            "epl":"independent_calendar_unavailable/http_refused"}}
        assert not calls
        resume()
        games, missing = both()
        assert [game["fixture_id"] for game in games] == ["54"] and not missing
        assert 0 <= calls[0][1].total_seconds() < 60
        assert both() == ([], {"epl":"independent_calendar_unavailable/html_instead_of_calendar"})
        assert both() == ([], {"epl":"independent_calendar_unavailable/html_instead_of_calendar"})
        assert len(calls) == 2 and archive.calendar_status(events)["http_status"] == 200
        resume()
        assert len(both()[0]) == 1 and len(calls) == 3
        assert events.latest(old_key) == original


def test_inaccessible_calendar_pause_registry_is_an_explicit_gap_before_network(monkeypatch):
    def unavailable():
        raise OSError("isolated peer unavailable")
    monkeypatch.setattr(calendars, "connect_sports_paper_peer", unavailable)
    store = SimpleNamespace(fetch=lambda *a, **kw: pytest.fail("unexpected network"))
    games, sources, missing = calendars.for_week(store, WEEK, None, None, leagues={"epl"})
    assert (games, sources, missing) == ([], {}, {"epl":"independent_calendar_unavailable/calendar_state_unavailable"})
