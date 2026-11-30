from datetime import datetime

import pytest

from tools.analysis import polymarket_public_history as http
from tools.analysis import sports_history_contracts as contracts
from tools.analysis import sports_history_freeze as freeze
from tools.analysis import sports_history_inventory as inventory


def test_prices_take_last_observation_at_or_before_registered_window():
    kickoff = "2026-03-01T14:00:00+00:00"
    at = int(datetime.fromisoformat(kickoff).timestamp())
    payload = {
        "history": [
            {"t": at - 31 * 60, "p": 0.07},
            {"t": at - 30 * 60 + 1, "p": 0.8},
            {"t": at - 10 * 60, "p": 0.3},
            {"t": at - 5 * 60 + 1, "p": 1.0},
        ]
    }
    windows, count = contracts.points_at_windows(payload, kickoff)
    assert count == 4
    assert windows["30"] == {"t": at - 31 * 60, "p": 0.07}
    assert windows["5"] == {"t": at - 10 * 60, "p": 0.3}
    assert contracts.points_at_windows(
        {"history": [{"t": at - 35 * 60 - 1, "p": 0}]}, kickoff
    )[0] == {"30": None, "5": None}
    with pytest.raises(ValueError, match="Conflicting"):
        contracts.points_at_windows(
            {"history": [{"t": at, "p": 0}, {"t": at, "p": 1}]}, kickoff
        )


def test_rejected_route_remains_stopped_with_new_parameters(monkeypatch):
    reader = inventory.ArchivedReader.__new__(inventory.ArchivedReader)
    reader.conn = None
    reader.receipts = {}
    reader.collect = True
    reader.rejected = {
        inventory.endpoint(http.EVENTS): {"status": 406, "receipt_sha256": "b" * 64}
    }
    monkeypatch.setattr(
        http,
        "fetch_and_archive",
        lambda *_: pytest.fail("request after archived refusal"),
    )
    with pytest.raises(http.Rejected) as err:
        reader.get(http.events_page_url("42", 20, season=True))
    assert err.value.status == 406


def test_basketball_moneyline_directions_follow_official_away_first_order():
    kickoff = "2026-03-01T14:00:00Z"
    base = "nba-away-home-2026-03-01"
    row = {
        "slug": base,
        "sportsMarketType": "moneyline",
        "gameStartTime": kickoff,
        "closed": True,
        "umaResolutionStatus": "resolved",
        "outcomes": ["Visitors", "Hosts"],
        "outcomePrices": [1, 0],
        "clobTokenIds": ["52", "38"],
        "conditionId": "0x" + "a" * 64,
        "events": [
            {
                "slug": base,
                "startTime": kickoff,
                "title": "Visitors vs. Hosts",
                "series": [{"id": "7"}],
            }
        ],
    }
    registry = {"nba": {"series": "7", "ordering": "away"}}
    rows, why = contracts.contracts(row, "nba", registry)
    assert why is None
    assert [(r["direction"], r["outcome"], r["home"]) for r in rows] == [
        ("away", 1, "Hosts"),
        ("home", 0, "Hosts"),
    ]
    assert (
        contracts.contracts(row, "cbb", registry)[1] == "other_or_unidentified_league"
    )
    assert (
        contracts.contracts(row | {"outcomePrices": [0.5, 0.5]}, "nba", registry)[1]
        == "unconfirmed_settlement"
    )
    assert (
        contracts.contracts(
            row
            | {"events": [row["events"][0] | {"startTime": "2026-03-01T12:00:00Z"}]},
            "nba",
            registry,
        )[1]
        == "event_start_mismatch"
    )


def test_multiple_contracts_for_one_fixture_direction_are_excluded():
    row = {"fixture_id": "unique-game", "market": "match_winner", "direction": "draw"}
    kept, excluded = freeze.gate_fixtures(
        [row | {"token_id": "1"}, row | {"token_id": "2"}]
    )
    assert kept == []
    assert excluded[0]["tokens"] == ["1", "2"]
    assert freeze.score_outcomes((2, 1)) == {
        "home": 1,
        "draw": 0,
        "away": 0,
        "over": 1,
        "under": 0,
    }
