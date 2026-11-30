from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from polymarket_alpha_lab.papersim import operating_sports_capture as capture


TIP = datetime(2026, 11, 30, tzinfo=UTC)


def fixture(league):
    return {
        "league": league,
        "kickoff": TIP.isoformat(),
        "basketball_official": {"id": "1234", "home_id": "1", "away_id": "2"},
    }


@pytest.mark.parametrize("league", ["nba", "cbb", "cwbb"])
def test_unproductive_pregame_summary_is_never_requested(league):
    store = Mock()
    assert not capture.capture_fixture(
        fixture(league), store, None, None, clock=lambda: TIP - timedelta(minutes=50)
    )
    assert store.mock_calls == []


@pytest.mark.parametrize(
    "league,lead,expect_lineups",
    [
        ("nba", 25, False),
        ("cbb", 2, False),
        ("cwbb", 25, False),
        ("euroleague", 50, True),
        ("bkeurocup", 50, True),
    ],
)
def test_other_captures_keep_their_registered_source(league, lead, expect_lineups, monkeypatch):
    store = SimpleNamespace(latest=lambda key: None, save=Mock())
    capture_lineup = Mock(return_value=())
    collect = Mock(return_value=([], [], {"event_missing"}))
    monkeypatch.setattr(capture, "lineup_evidence", capture_lineup)
    monkeypatch.setattr(capture, "_collect_contracts", collect)
    assert capture.capture_fixture(fixture(league), store, None, None, clock=lambda: TIP - timedelta(minutes=lead))
    assert capture_lineup.call_count == int(expect_lineups)
    collect.assert_called_once()
    store.save.assert_called_once()
