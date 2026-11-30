from datetime import UTC, datetime
from types import SimpleNamespace

import pytest

from tools.analysis import sports_history_closes as closes


def game(fixture_id, kickoff=None):
    return SimpleNamespace(league="por", fixture_id=fixture_id,
                           kickoff=kickoff or datetime(2025, 12, 13, 15, 30, tzinfo=UTC))


def test_requires_registered_league_exact_kickoff_and_ordered_team_aliases():
    index = closes.CloseIndex()
    fixture = game("12345")
    index.add(fixture, ("Benfica",), ("CD Tondela",), {"status": "matched", "fixture_id": fixture.fixture_id})
    at = "2025-12-13T16:30:00+01:00"
    assert index.lookup("por", at, "Sport Lisboa e Benfica", "Tondela")["fixture_id"] == "12345"
    assert index.lookup("por", at, "Tondela", "Benfica")["status"] == "ordered_teams_unmatched"
    assert index.lookup("por", at, "Benfic", "Tondela")["status"] == "ordered_teams_unmatched"
    assert index.lookup("por", "2025-12-13T15:29:00Z", "Benfica", "Tondela")["status"] == "no_registered_fixture_at_kickoff"
    assert index.lookup("por", "2025-12-13T15:30:00", "Benfica", "Tondela")["fixture_id"] is None
    assert index.lookup("bel1", at, "Benfica", "Tondela")["fixture_id"] is None
    assert index.lookup("nba", at, "Benfica", "Tondela")["status"] == "league_outside_registered_odds"


def test_duplicate_or_indistinguishable_identities_cannot_be_selected():
    index = closes.CloseIndex()
    match = game("1")
    for i in ("1", "2"):
        index.add(game(i), ("Benfica",), ("Tondela",), {"fixture_id": i})
    match_result = index.lookup("por", match.kickoff, "Benfica", "Tondela")
    assert match_result["status"] == "ambiguous_registered_fixture"
    assert match_result["bet365_power"] == {"match_winner": None, "total_2_5": None}
    assert index.lookup("por", match.kickoff, "Benfica", "Benfica")["status"] == "invalid_gamma_team_identity"
    with pytest.raises(ValueError, match="Duplicate fixture"):
        index.add(match, ("Benfica",), ("Tondela",), {})
    with pytest.raises(ValueError, match="Ambiguous home/away"):
        index.add(game("3"), ("Benfica",), ("Sport Lisboa e Benfica",), {})


def test_bookmaker_column_families_and_missing_sides_remain_separate():
    decimals = {"B365CH": 2.1, "B365CD": 3.2, "B365CA": 3.4, "B365C>2.5": 1.7,
                "B365<2.5": 2.1, "PSC<2.5": 2.2, "AvgC<2.5": 2.3}
    avg = {"total_2_5": [0.56, 0.44]}
    named, average = closes._prices(decimals, avg)
    assert named["match_winner"] == dict(zip(("home", "draw", "away"),
                                             closes.benchmarks.power_probabilities([2.1, 3.2, 3.4]), strict=True))
    assert average == {"match_winner": None, "total_2_5": {"over": 0.56, "under": 0.44}}
    assert named["total_2_5"] is None
    decimals["B365C<2.5"] = 2.1
    named, _ = closes._prices(decimals, avg)
    assert named["total_2_5"]["over"] > named["total_2_5"]["under"]
    assert sum(named["total_2_5"].values()) == pytest.approx(1)
