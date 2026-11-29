from datetime import UTC, datetime, timedelta

import pytest

from tools.historical_replay.football_opponent_ratings import league_ratings, probabilities

CUTOFF = datetime(2026, 9, 10, 12, tzinfo=UTC)


def game(home, away, goals, age):
    return {"home": home, "away": away, "score": goals, "kickoff": (CUTOFF - age).isoformat()}


def test_only_completed_matches_behind_the_original_publication_lag_affect_forecast():
    eligible = [game("a", "b", (1, 1), timedelta(hours=48)),
                game("b", "a", (2, 1), timedelta(days=7))]
    late = [game("a", "b", (12, 0), timedelta(hours=47, minutes=59)),
            game("a", "b", (0, 12), timedelta(days=-7))]
    known = league_ratings(eligible, CUTOFF)
    assert league_ratings(eligible + late, CUTOFF) == known
    assert known[-1] == 2
    assert known[0] > known[1]
    assert probabilities(known, "promoted1", "promoted2") == probabilities(known, "new1", "new2")
    assert sum(probabilities(known, "a", "b")) == pytest.approx(1)


def test_recent_results_have_more_weight_and_opposition_changes_a_teams_rating():
    recent = game("a", "b", (4, 1), timedelta(days=10))
    earlier = game("a", "b", (1, 1), timedelta(days=375))
    h_rate, a_rate, _, _, _ = league_ratings([recent, earlier], CUTOFF)
    assert h_rate == pytest.approx(3.0)
    assert a_rate == pytest.approx(1.0)

    same_scores = [game("a", "b", (2, 1), timedelta(days=4)), game("d", "c", (2, 1), timedelta(days=4))]
    # b generally concedes less than c; scoring two against b counts for more.
    context = [game("e", "c", (6, 1), timedelta(days=6)), game("e", "b", (1, 1), timedelta(days=6))]
    _, _, attack, _, _ = league_ratings(same_scores + context, CUTOFF)
    assert attack["a"] > attack["d"]
