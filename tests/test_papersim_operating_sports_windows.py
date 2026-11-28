from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest

from polymarket_alpha_lab.papersim import operating_sports_capture as capture


TIP = datetime(2026, 12, 1, 15, tzinfo=UTC)
AT = TIP - timedelta(minutes=2)
CID = '0x' + 'f' * 64


@pytest.mark.parametrize("url,body", [
    (capture.pm.GAMMA_EVENTS_URL + "/9", None),
    (capture.pm.CLOB_BASE_URL + "/books", [{"token_id": str(i)} for i in range(1, 24)]),
    ("https://www.fotmob.com/api/data/leagues?id=48&season=2026%2F2027", None),
    (capture.ESPN + "/nba/summary?event=123", None),
])
def test_operating_public_reads(url, body):
    assert capture._request(url, body)["method"] == ("GET" if body is None else "POST")


@pytest.mark.parametrize("url,body", [
    (capture.pm.CLOB_BASE_URL + "/orders", [{"token_id": "1"}]),
    (capture.pm.CLOB_BASE_URL + "/books", [{"token_id": "1"}, {"token_id": "1"}]),
    (capture.pm.GAMMA_EVENTS_URL + "/football/slug", None),
    ("https://www.fotmob.com/api/data/leagues?id=999&season=2026", None),
    (capture.ESPN + "/nba/summary?event=123&redirect=yes", None),
    (capture.ESPN + "/hockey/summary?event=123", None),
])
def test_operating_public_request_bounds(url, body):
    with pytest.raises(ValueError):
        capture._request(url, body)


def test_one_batch_requires_all_assets_at_current_executable_levels():
    contract = {"tokens": {"home": "11", "away": "12"}, "condition": CID}
    def row(token):
        return {"asset_id": token, "market": CID, "timestamp": str(int(AT.timestamp()*1000)),
                "bids": [{"price": ".4", "size": "8"}], "asks": [{"price": ".45", "size": "9"}]}
    def gaps(rows):
        return capture.validate_batch([contract], SimpleNamespace(payload=rows, received_at=AT), TIP, "closing")
    assert gaps([row("11"), row("12")]) == set()
    assert gaps([row("11")]) == {"unexpected_or_missing_batch_tokens"}
    assert gaps([row("11"), row("11")]) == {"unexpected_or_missing_batch_tokens"}
    assert gaps([row("11") | {"timestamp": str(int((AT-timedelta(minutes=2)).timestamp()*1000))},
                 row("12")]) == {"book_outside_window_or_stale"}
    assert gaps([row("11"), row("12") | {"market": "different"}]) == {"condition_mismatch"}
    assert gaps([row("11"), row("12") | {"asks": []}]) == {"executable_levels_missing"}


def test_competition_calendar_ids_cannot_collide_with_unconfirmed_runtime_inventory():
    football = {"league": "elc", "id": "runtime-event", "home": "Home", "away": "Away", "kickoff": TIP.isoformat()}
    qualified = football | {"fixture_id":"123","fotmob_home_id":"17","fotmob_away_id":"18"}
    assert capture.operating_identity(qualified)["fixture_id"] == "123"
    assert capture.operating_identity(football)["fixture_id"] == "operating/runtime-event"
    hoops = football | {"league":"nba", "basketball_official":{"id":"765","home_id":"4","away_id":"6"}}
    assert capture.operating_identity(hoops)["fixture_id"] == "765"


@pytest.mark.parametrize("league,season_code", [("euroleague", "E2026"), ("bkeurocup", "U2026")])
def test_euroleague_starters_bind_both_originals_and_reject_wrong_or_played_players(league, season_code):
    received = TIP - timedelta(minutes=55)
    official = {"provider": "euroleague", "season_year": 2026, "id": season_code + "_10",
                "home_id": "FEN", "away_id": "MAD"}
    info = {"league": league, "kickoff": TIP.isoformat(), "basketball_official": official}
    header = SimpleNamespace(payload=official | {"state": "scheduled", "kickoff": TIP.isoformat()},
                             received_at=received)

    def roster(team):
        return [{"player": {"person": {"code": team + str(i)}, "club": {"code": team},
                            "season": {"code": season_code}, "active": True},
                 "stats": {"startFive": True, "timePlayed": 0, "points": 0}} for i in range(5)]

    stats = SimpleNamespace(payload={"local": {"players": roster("FEN")}, "road": {"players": roster("MAD")}},
                            received_at=received)
    url = f"https://api-live.euroleague.net/v2/competitions/{season_code[0]}/seasons/{season_code}/games/10"
    store = SimpleNamespace(fetch=lambda link, **kwargs: {url: header, url + "/stats": stats}[link])
    basketball = SimpleNamespace(models=SimpleNamespace(eurocl_fixture=lambda raw: raw))
    assert capture.lineup_evidence(info, store, basketball) == (header, stats)
    visitor = stats.payload["road"]["players"][0]
    visitor["stats"]["timePlayed"] = 3
    assert capture.lineup_evidence(info, store, basketball) is None
    visitor["stats"]["timePlayed"] = 0
    visitor["player"]["club"]["code"] = "FEN"
    assert capture.lineup_evidence(info, store, basketball) is None
    visitor["player"]["club"]["code"] = "MAD"
    visitor["stats"]["startFive"] = False
    assert capture.lineup_evidence(info, store, basketball) is None
    visitor["stats"]["startFive"] = True
    header.received_at = TIP - timedelta(minutes=85)
    assert capture.lineup_evidence(info, store, basketball) is None
