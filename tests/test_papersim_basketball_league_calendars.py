import json
from datetime import UTC, date, datetime
from types import SimpleNamespace

import pytest

from polymarket_alpha_lab.papersim import basketball_league_calendars as schedule
from polymarket_alpha_lab.papersim import operating_sports_calendars as calendars
from polymarket_alpha_lab.papersim import operating_sports_capture as capture

MONDAY = date(2026, 11, 23)


def page(data):
    stream = "5:" + json.dumps(["$", "table", None, {"data": data}]) + "\n"
    packet = json.dumps([1, stream])
    return ("<script>self.__next_f.push(" + packet + ")</script>").encode()


def archived(content):
    return SimpleNamespace(raw=content, payload=None, sha256="a" * 64, receipt_sha256="e" * 64,
                           received_at=datetime(2026, 11, 28, tzinfo=UTC))


def acb_edition():
    teams = [{"clubId": i + 1, "fullName": f"Club {i}"} for i in range(18)]
    wheel = list(range(18))
    rounds = []
    for leg in range(2):
        for rnd in range(17):
            matches = []
            for j in range(9):
                h, a = wheel[j], wheel[-j-1]
                if leg:
                    h, a = a, h
                matches.append({"id": len(rounds)*9+j+1, "seasonStartYear": 2026, "matchStatus": "NOT_STARTED",
                                "startDateTime": "2026-11-07T15:00:00Z" if not leg else "2026-12-15T15:00:00Z",
                                "homeTeam": f"$5:props:data:teams:{h}", "awayTeam": f"$5:props:data:teams:{a}"})
            rounds.append({"roundNumber": len(rounds)+1, "matches": matches})
            wheel = [wheel[0], wheel[-1], *wheel[1:-1]]
    return {"teams": teams, "teamsMap": {}, "selectedFilters": {"competition": 1, "season": 91},
            "availableFilters": {"competitions": [{"id": 1, "name": "Liga Endesa"}],
                                 "seasons": [{"id": 91, "startYear": 2026, "endYear": 2027}]},
            "rounds": rounds}


def test_acb_complete_week_can_be_zero_and_incomplete_or_unconfirmed_never_counts():
    data = acb_edition()
    store = SimpleNamespace(fetch=lambda *_a, **_k: archived(page(data)))
    rows, evidence, gaps = calendars.for_week(store, MONDAY, None, None, leagues={"bkligend"})
    assert rows == [] and len(evidence["bkligend"]) == 1 and not gaps
    data["rounds"][1]["matches"][0]["startDateTime"] = "2026-12-13T15:00:00Z"
    rows, _, gaps = calendars.for_week(store, date(2026, 12, 7), None, None, leagues={"bkligend"})
    assert not gaps and [(r["fixture_id"], r["home_id"], r["away_id"], r["provider"]) for r in rows] == [
        ("10", "1", "17", "acb")]
    info = {"league": "bkligend", "id": "old", "home": "Club 0", "away": "Club 16", "kickoff": rows[0]["kickoff"]}
    matcher = SimpleNamespace(_side_matches=lambda item, side, name: item[side] == name)
    assert calendars.bind_inventory([info], rows, None, matcher)[0]["basketball_official"]["provider"] == "acb"
    data["rounds"][1]["matches"][0]["matchStatus"] = "UNSCHEDULED"
    assert "bkligend" in calendars.for_week(store, date(2026, 12, 7), None, None, leagues={"bkligend"})[2]
    data["rounds"].pop()
    assert "bkligend" in calendars.for_week(store, MONDAY, None, None, leagues={"bkligend"})[2]


def test_fiba_group_and_competition_identity_precede_empty_week():
    source = {"competitionCode": "BCL", "competitionType": "Clubs", "ageCategory": "Senior", "gender": "Men",
              "fibaZone": "Europe", "official": "Official", "discipline": "Basketball", "season": 2027,
              "competitionId": 40}
    rnd = {"roundCode": "RS", "roundName": "Regular Season", "gameSystemCode": "HA",
           "startDate": "2026-10-01", "endDate": "2026-12-30"}
    games = []
    for g in range(8):
        teams = [{"organisationId": g*4+i+1, "code": str(g*4+i+1)} for i in range(4)]
        for h in teams:
            for a in teams:
                if h != a:
                    games.append({"competition": {"competitionId": 40}, "round": rnd, "gameId": len(games)+1,
                                  "groupId": g+10, "gameDateTimeUTC": "2026-12-15T12:00:00", "teamA": h,
                                  "teamB": a, "isPostponed": False, "hasTimeGameDateTime": True, "statusCode": "INIT"})
    data = {"event": {"fibaSourceDatas": source}, "games": games, "startSlot": None, "endSlot": None}
    store = SimpleNamespace(fetch=lambda *_a, **_k: archived(page(data)))
    assert schedule.bcl(store, MONDAY)[0] == []
    source["gender"] = "Women"
    with pytest.raises(ValueError, match="competition"):
        schedule.bcl(store, MONDAY)
    source["gender"] = "Men"
    games.pop()
    with pytest.raises(ValueError, match="incomplete official round robin"):
        schedule.bcl(store, MONDAY)


def test_lba_single_matchday_cannot_cover_other_days_and_midnight_is_unknown():
    edition = {"id": 40, "year": 2026, "championship_series_id": 1, "ctype_code": "RS", "cserie_code": "A1"}
    rounds = [{"event_serial": i, "id": i+6} for i in (1, 2)]
    matches = {}
    for serial, day, home, away in ((1, "2026-11-08", 1, 2), (2, "2026-11-29", 2, 1)):
        matches[serial] = {"championship_id": 40, "id": serial+14, "year": 2026, "day_serial": serial,
                           "championships_day_id": serial+6, "match_datetime": day+"T15:00:00+01:00",
                           "game_status": "0", "match_hh": 15, "match_mm": 0, "h_team_id": home, "v_team_id": away,
                           "h_team_name": str(home), "v_team_name": str(away), "h_club_code": "H", "v_club_code": "V"}
    def fetch(url, **kwargs):
        if url == schedule.LBA_SEASONS:
            body = {"pagination": {"pages": 1, "count": 1, "next": None}, "competitions": [edition]}
        else:
            day = int(url.split("&d=")[1]) if "&d=" in url else 1
            body = {"filters": {"days": rounds}, "competition": edition, "matches": [matches[day]]}
        return SimpleNamespace(payload=body)
    store = SimpleNamespace(fetch=fetch)
    current, refs = schedule.lba(store, MONDAY)
    assert len(refs) == 4 and current[0][0]["tip"].isoformat() == "2026-11-29T14:00:00+00:00"
    matches[2].update(match_datetime="2026-11-29T00:00:00+01:00", match_hh=0)
    with pytest.raises(ValueError, match="unconfirmed LBA tip"):
        schedule.lba(store, MONDAY)
    matches[2]["day_serial"] = 1
    with pytest.raises(ValueError, match="mismatched LBA matchday"):
        schedule.lba(store, MONDAY)


def test_html_fetch_registration_is_limited_to_exact_calendar_origins_and_paths():
    for url in (schedule.ACB, schedule.BCL):
        assert capture._request(url, None)["response_media_type"] == "text/html"
        with pytest.raises(ValueError):
            capture._request(url + "?edition=1", None)
        with pytest.raises(ValueError):
            capture._request(url, [{"id": "1"}])
    assert "response_media_type" not in capture._request(schedule.LBA_CALENDAR+"602&d=30", None)
    with pytest.raises(ValueError):
        capture._request(schedule.LBA_CALENDAR+"602&d=30&other=1", None)


@pytest.mark.parametrize(("league", "url", "provider"), [
    ("bkfr1", "https://www.chorale-roanne.com/championnat/", "chorale-roanne"),
    ("bkfr2", "https://basket.staderochelais.com/les-equipes/elite-2/calendrier-elite-2/?j=1re-journee", "stade-rochelais"),
])
def test_registered_french_sources_use_the_html_transport(league, url, provider):
    assert callable(schedule.READERS[league])
    assert schedule.PROVIDERS[league] == provider
    assert capture._request(url, None) == {"method": "GET", "url": url, "body": None, "response_media_type": "text/html"}
    with pytest.raises(ValueError):
        capture._request(url + "&next=1", None)
    with pytest.raises(ValueError):
        capture._request(url, [{"id": "1"}])
