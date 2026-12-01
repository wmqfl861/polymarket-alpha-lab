from datetime import UTC, datetime, timedelta

import pytest

from tools.historical_replay import epl_scores, football_opponent_ratings


def test_forecast_shares_kickoff_fit_and_excludes_late_results_and_all_current_prices():
    kickoff = datetime(2024, 1, 12, 20, tzinfo=UTC)
    cutoff = kickoff - timedelta(hours=1)

    def game(at, home, away, score):
        return {"kickoff": at.isoformat(), "home": home, "away": away, "score": score, "close": {}}

    eligible = [game(cutoff - timedelta(days=8), "A", "B", [2, 1]),
                game(cutoff - timedelta(hours=48), "B", "A", [0, 1])]
    too_recent = game(cutoff - timedelta(hours=48) + timedelta(seconds=1), "A", "B", [9, 0])
    targets = [game(kickoff, "A", "C", [2, 0]), game(kickoff, "D", "B", [1, 1])]
    first = epl_scores.forecast_season(eligible, targets)
    changed = epl_scores.forecast_season([*eligible, too_recent], [
        {**g, "score": [8, 4], "close": {"over_2_5": [0.01, 0.99]}} for g in targets])
    original = football_opponent_ratings.league_ratings(eligible, cutoff)
    for a, b in zip(first, changed, strict=True):
        assert a["team"] == b["team"] and a["league"] == b["league"]
        assert a["last_training_kickoff"] == eligible[-1]["kickoff"] and a["training_count"] == 2
        assert a["team"]["winner"] == football_opponent_ratings.probabilities(original, a["home"], a["away"])
    assert first[0]["league"] == first[1]["league"]


def test_scores_respect_market_direction_and_keep_a_fixture_without_closing_totals():
    close = epl_scores.closing_probabilities({"AvgCH": 2, "AvgCD": 4, "AvgCA": 4,
                                              "AvgC>2.5": "", "AvgC<2.5": 3})
    assert close == {"winner": [0.5, 0.25, 0.25], "over_2_5": None}
    forecasts = {"over_2_5": [0.8, 0.2], "winner": [0.5, 0.25, 0.25]}
    game = {"kickoff": "2024-03-30T12:30:00+00:00", "score": [2, 0], "team": forecasts,
            "league": forecasts, "close": close}
    large = epl_scores.summarize([game], "over_2_5")
    assert large["all"]["team"]["brier"] == pytest.approx(0.64) and large["fixtures"] == 1
    assert large["missing_market"] == 1 and large["market_paired"] == 0 and large["paired"] == {}
    assert epl_scores.summarize([game], "winner")["paired"]["close"]["brier"] == pytest.approx(0.375)
    assert epl_scores.scores([0.8, 0.2], 0)["brier"] == pytest.approx(0.04)
