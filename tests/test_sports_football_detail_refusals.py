"""A provider refusal from historical xG or lineup details pauses the operating scan."""
from datetime import UTC, datetime, timedelta
from unittest.mock import Mock

import pytest

from polymarket_alpha_lab.papersim import fotmob
from polymarket_alpha_lab.papersim.football_scan import clubs
from polymarket_alpha_lab.papersim.football_scan.calendar_access import CalendarAccess


NOW = datetime(2026, 12, 2, 12, tzinfo=UTC)


class MemoryEvents(dict):
    latest = dict.get
    save = dict.setdefault


def match(home, away, kickoff, *, finished=True):
    return {"state": "finished" if finished else "scheduled", "kickoff": kickoff.isoformat(),
            "home_id": home, "away_id": away, "home": f"Club {home}", "away": f"Club {away}",
            "home_short": home, "away_short": away, "score": [1, 0] if finished else [], "round": 12}


def season_block(calendar, results):
    return {"calendar": calendar, "calendar_at": NOW.isoformat(), "calendar_sha256": "a" * 64,
            "results": results, "source": "calendar_fixture"}


@pytest.mark.parametrize("transient_first", [False, True])
def test_historical_xg_refusal_stops_all_seven_leagues_and_survives_restart(monkeypatch, transient_first):
    seasons, owners = {}, {}
    for code, competition in clubs.COMPETITIONS.items():
        for year in (2025, 2026):
            mid = f"{competition.fotmob_id}{year}"
            owners[mid] = (code, year)
            seasons[f"{code}:{year}"] = season_block({mid: match("1", "2", NOW - timedelta(days=9))}, {})
    assert len(owners) == 14
    refusal = fotmob.FotMobSourceRefusal("http_refused", 429)
    responses = [TimeoutError("temporary"), refusal] if transient_first else [refusal]
    detail = Mock(side_effect=responses)
    monkeypatch.setattr(fotmob, "fetch_match_details", detail)
    monkeypatch.setattr(clubs, "_calendar", lambda *args: pytest.fail("fresh calendar was fetched again"))
    monkeypatch.setattr(clubs, "PUBLIC_SEEDS", ())

    events = MemoryEvents()
    access = CalendarAccess(events)
    sources, cache = clubs.refresh_models([], lambda: NOW, {"version": 1, "seasons": seasons}, calendar_access=access)
    assert detail.call_count == len(responses)
    code, year = owners[detail.call_args.args[0]]
    assert access.pause == {"scope": "football-scan/seven-leagues", "league": code, "season": year,
                            "failed_utc": NOW.isoformat(), "category": "http_refused", "http_status": 429}
    assert sources[f"{code}:{year}"]["error"] == "calendar_paused"
    retries = {mid for block in cache["seasons"].values() for mid in block["retry"]}
    assert retries == ({detail.call_args_list[0].args[0]} if transient_first else set())
    restarted = CalendarAccess(events)
    clubs.refresh_models([], lambda: NOW, cache, calendar_access=restarted)
    assert len(events) == 1 and restarted.status() == access.status()
    assert detail.call_count == len(responses)


def test_lineup_refusal_stops_pending_requests_and_withdraws_models_built_in_this_scan(monkeypatch):
    competitions = {code: clubs.COMPETITIONS[code] for code in ("epl", "lal")}
    monkeypatch.setattr(clubs, "COMPETITIONS", competitions)
    monkeypatch.setattr(clubs, "PUBLIC_SEEDS", ())
    monkeypatch.setattr(clubs, "_calendar", lambda *args: pytest.fail("fresh calendar was fetched again"))
    build_model = Mock(side_effect=lambda *args: {"observed_at": NOW.isoformat()})
    monkeypatch.setattr(clubs, "_fixture_model", build_model)

    fixtures, seasons = [], {}
    for code, competition in competitions.items():
        prefix = str(competition.fotmob_id)
        upcoming = match("10", "20", NOW + timedelta(hours=3), finished=False)
        fixtures.append({"id": code, "league": code, "home": upcoming["home"], "away": upcoming["away"],
                         "home_alias": "10", "away_alias": "20", "kickoff": upcoming["kickoff"], "state": "scheduled"})
        calendar, results = {prefix + "00": upcoming}, {}
        for day in range(1, 6):
            for home, away in (("10", str(50 + day)), (str(60 + day), "20")):
                mid = f"{prefix}{home}{away}"
                calendar[mid] = match(home, away, NOW - timedelta(days=day + 1))
                results[mid] = [1.2, 0.5, 1, 0]
        seasons[f"{code}:2026"] = season_block(calendar, results)
        prior = prefix + "99"
        seasons[f"{code}:2025"] = season_block({prior: match("10", "20", NOW - timedelta(days=365))},
                                                 {prior: [1.2, 0.5, 1, 0]})
    old_history = {"policy": "previous", "matches": {}, "retry": {}}
    cached = {"version": 1, "seasons": seasons, "lineup_history": old_history}
    detail = Mock(side_effect=fotmob.FotMobSourceRefusal("html_instead_of_calendar", 200))
    monkeypatch.setattr(fotmob, "fetch_match_details", detail)
    events = MemoryEvents()
    access = CalendarAccess(events)

    sources, cache = clubs.refresh_models(fixtures, lambda: NOW, cached, calendar_access=access)

    assert build_model.call_count == len(fixtures) == 2
    detail.assert_called_once()
    assert access.pause["league"] == "epl" and access.pause["season"] == 2026
    assert sources["epl:2026"]["category"] == "html_instead_of_calendar" and sources["epl:2026"]["http_status"] == 200
    assert all("model" not in fixture and "lineup_history" not in fixture for fixture in fixtures)
    assert all(fixture["reason"] == "独立赛历来源已暂停，仅观察" for fixture in fixtures)
    assert cache["lineup_history"] == old_history
    restarted = CalendarAccess(events)
    clubs.refresh_models(fixtures, lambda: NOW, cache, calendar_access=restarted)
    assert len(events) == 1 and restarted.status() == access.status()
    detail.assert_called_once()
