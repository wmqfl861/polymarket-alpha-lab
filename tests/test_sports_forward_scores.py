"""Regression tests for the preregistered sports scoring diagnostics."""

import json
from copy import deepcopy
from pathlib import Path

import pytest

from tools.analysis.sports_forward_scores import report

EVIDENCE = (
    Path(__file__).resolve().parents[1] / "docs/paper-sim/research/phase-zero-20261128"
)


def observation():
    return {
        "league": "test_league",
        "market": "winner",
        "model": "fixed",
        "fixture_id": "one",
        "kickoff": "2026-11-28T12:00:00Z",
        "direction": "away",
        "entry_ask": 0.57,
        "close_bid": 0.53,
        "entry_fee": 0.01,
        "close_fee": 0.02,
        "raw_book_verified": True,
        "model_probability": 0.38,
        "market_probability": 0.42,
        "outcome": 1,
        "sample_kind": "historical_description",
    }


def test_net_change_charges_entry_and_exit_and_scores_frozen_outcome_side():
    scores = report({"rows": [observation()]})["cohorts"][0]
    assert scores["net_price_move_per_share"] == pytest.approx(-0.07)
    assert scores["price_direction_counts"] == {"away": 1}
    assert scores["brier"]["model_probability"] == pytest.approx((0.38 - 1) ** 2)
    assert scores["price_uncertainty"]["interval_95"] is None
    assert scores["meets_two_registered_metrics"] is False


def test_missing_exit_fee_and_unsettled_result_stay_missing():
    row = observation() | {"close_fee": None, "outcome": None}
    scores = report({"rows": [row]})["cohorts"][0]
    assert scores["price_pairs"] == scores["outcome_pairs"] == 0
    assert scores["net_price_move_per_share"] is None
    assert scores["joint_model_coefficient"] is None


def test_duplicate_fixture_cannot_inflate_a_cohort():
    row = observation()
    with pytest.raises(ValueError, match="duplicate fixture"):
        report({"rows": [row, deepcopy(row)]})


def test_first_published_scores_reproduce_including_indeterminate_intervals():
    observations = json.loads((EVIDENCE / "forward-inputs.json").read_bytes())
    expected = json.loads((EVIDENCE / "forward-scores.json").read_bytes())
    actual = report(observations)
    assert actual == expected
    nba = next(c for c in actual["cohorts"] if c["model"] == "wp-nba-v1")
    assert nba["fixtures"] == nba["price_pairs"] == 40
    assert nba["price_pairs_with_raw_books"] == 0
    assert nba["price_direction_counts"] == {"away": 23, "home": 17}
    assert nba["joint_uncertainty"]["interval_95"] is None
