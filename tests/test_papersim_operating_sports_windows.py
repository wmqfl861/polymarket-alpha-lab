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
