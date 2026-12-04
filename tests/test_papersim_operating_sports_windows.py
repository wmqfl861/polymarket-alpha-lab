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
    deeper = row("12")
    deeper["bids"].append({"price": ".50", "size": "0"})
    deeper["asks"].append({"price": ".35", "size": "0"})
    assert gaps([row("11"), deeper]) == set()
    deeper["asks"][0]["size"] = "0"
    assert gaps([row("11"), deeper]) == {"executable_levels_missing"}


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


@pytest.mark.parametrize("league", ["ucl", "cbb"])
def test_binding_requires_one_exact_match_for_both_sides_time_and_competition(league):
    from polymarket_alpha_lab.papersim import operating_sports_calendars as calendars

    receipt = {"sha256": "a" * 64, "receipt_sha256": "b" * 64, "received_at": AT.isoformat()}
    row = {"league": league, "fixture_id": "22", "home_id": "12", "away_id": "13", "kickoff": TIP.isoformat(),
           "home_names": ["Home Club"], "away_names": ["Visitors"], "calendar_reference": receipt}
    info = {"league": league, "id": "base", "home": "Home Club", "away": "Visitors", "kickoff": TIP.isoformat()}
    football = SimpleNamespace(same_team=lambda a, b: a == b)
    basketball = SimpleNamespace(_side_matches=lambda i, side, name: i[side] == name)

    def bind(schedules, inventory=None):
        return calendars.bind_inventory(inventory or [info], schedules, football, basketball)

    enriched, = bind([row])
    assert capture.operating_identity(enriched)["fixture_id"] == "22"
    assert enriched["calendar_reference"] == receipt
    assert enriched["prior_identity"] == capture.operating_identity(info)
    assert "calendar_reference" not in info
    assert bind([row, row | {"fixture_id": "23"}]) == [info]
    assert bind([row | {"away_names": ["Home Club", "Visitors"]}]) == [info]
    assert bind([row | {"kickoff": (TIP + timedelta(seconds=1)).isoformat()}]) == [info]
    assert bind([row | {"league": "other"}]) == [info]
    existing = info | {"id": "second", "basketball_official": {"id": "22", "home_id": "12", "away_id": "13"},
                       "fixture_id": "22", "fotmob_home_id": "12", "fotmob_away_id": "13"}
    assert bind([row], [info, existing]) == [info, existing]


def test_ncaa_verified_team_spelling_only_resolves_live_ordered_fixture():
    from polymarket_alpha_lab.papersim import operating_sports_calendars as calendars

    tip = datetime(2026, 11, 30, 23, tzinfo=UTC)
    at = tip - timedelta(minutes=25)
    info = {"league": "cwbb", "id": "gamma-basketball-event", "kickoff": tip.isoformat(),
            "home": "American Eagles", "home_id": "181037", "away": "Washington Adventist Shock"}
    row = {"league": "cwbb", "fixture_id": "401919468", "home_id": "44", "away_id": "408",
           "kickoff": tip.isoformat(), "home_names": ["American", "American University Eagles"],
           "away_names": ["Washington Adventist Shock"], "calendar_reference": {"received_at": at.isoformat()}}
    basketball = SimpleNamespace(_side_matches=lambda market, side, name: market[side] == name)

    def bind(fixtures, markets, when=at):
        return calendars.bind_inventory(markets, fixtures, None, basketball, forward_at=when)

    bound, = bind([row], [info])
    assert capture.operating_identity(bound)["fixture_id"] == row["fixture_id"]
    assert bound["calendar_reference"] == row["calendar_reference"]
    assert bound["prior_identity"] == capture.operating_identity(info)
    exact = row | {"home_names": ["American Eagles"], "calendar_reference": {}}
    assert capture.operating_identity(bind([exact], [info])[0])["fixture_id"] == row["fixture_id"]
    assert bind([exact | {"home_id": "different"}], [info]) == [info]
    assert bind([exact | {"provider": "different"}], [info]) == [info]
    already_bound = info | {"basketball_official": bound["basketball_official"]}
    assert bind([row], [already_bound]) == [already_bound]
    for when in (None, tip, at - timedelta(days=2)):
        assert bind([row], [info], when) == [info]
    for changed in ({"home_id": "different"}, {"home": "Eagles"}, {"away": "Other School"}):
        market = info | changed
        assert bind([row], [market]) == [market]
    for changed in ({"home_names": ["American University Eagles"]}, {"home_id": "55"},
                    {"kickoff": (tip + timedelta(seconds=1)).isoformat()},
                    {"league": "cbb"}, {"provider": "other"}, {"calendar_reference": {}},
                    {"calendar_reference": {"received_at": tip.isoformat()}},
                    {"calendar_reference": {"received_at": tip.replace(tzinfo=None).isoformat()}},
                    {"home_names": row["away_names"], "away_names": row["home_names"]}):
        assert bind([row | changed], [info]) == [info]
    assert bind([row, row | {"fixture_id": "another"}], [info]) == [info]
    markets = [info, info | {"id": "second-market"}]
    assert bind([row], markets) == markets
