from copy import deepcopy

import pytest

from tools.analysis import sports_forward_scores, sports_midpoint_scores


def observation():
    identity = {"contract_identity_sha256": "a" * 64, "contract_terms_sha256": "b" * 64}
    return {
        "fixture_id": "one", "model": "team-v1", "league": "one", "market": "total",
        "kickoff": "2026-11-13T19:00:00Z", "sample_kind": "historical_description",
        "direction": "under", "outcome": 1, "model_probability": 0.6, "market_probability": 0.52,
        "directed_model_probability": 0.60, "entry_ask": 0.54, "close_bid": 0.49,
        "entry_fee": 0.012, "close_fee": 0.016,
        "forward_book": identity | {"bid": 0.50, "ask": 0.54},
        "closing_book": identity | {"bid": 0.49, "ask": 0.55},
    }


def score(rows):
    return sports_forward_scores.report({"schema": sports_midpoint_scores.SCHEMA, "rows": rows})["groups"][0]


def test_wider_spread_with_unchanged_midpoint_preserves_original_costs():
    group = score([observation()])
    assert group["midpoint_move"] == pytest.approx(0)
    assert group["costs"]["entry_half_spread"]["mean"] == pytest.approx(0.02)
    assert group["costs"]["close_half_spread"]["mean"] == pytest.approx(0.03)
    assert group["costs"]["entry_cost"]["mean"] == pytest.approx(0.032)
    assert group["costs"]["both_fees"]["mean"] == pytest.approx(0.028)
    assert group["costs"]["net"]["mean"] == pytest.approx(group["legacy_net"])
    assert group["legacy_net"] == pytest.approx(-0.078)


@pytest.mark.parametrize(("field", "value", "reason"), (
    ("ask", None, "closing_side_missing"),
    ("bid", 0.57, "closing_quote_invalid"),
    ("contract_identity_sha256", "c" * 64, "contract_or_terms_mismatch"),
    ("contract_terms_sha256", "c" * 64, "contract_or_terms_mismatch"),
))
def test_one_sided_crossed_or_mismatched_books_stay_out_of_midpoint_test(field, value, reason):
    row = observation()
    row["closing_book"][field] = value
    group = score([row])
    assert group["midpoint_pairs"] == 0
    assert group["legacy_net_pairs"] == group["outcome_pairs"] == 1
    assert group["gaps"] == {reason: 1}


def test_slope_uses_directed_model_and_pools_independent_fixtures_across_leagues():
    first = observation()
    first["closing_book"].update(bid=0.50, ask=0.56)
    first["close_bid"] = 0.50
    second = deepcopy(first)
    second.update(fixture_id="two", league="two", kickoff="2026-11-20T19:00:00Z",
                  directed_model_probability=0.68, close_bid=0.51, close_fee=None)
    second["closing_book"].update(bid=0.51, ask=0.57)
    group = score([first, second])
    assert group["midpoint_pairs"] == group["slope_pairs"] == 2
    assert group["legacy_net_pairs"] == group["costs"]["net"]["pairs"] == 1
    assert group["movement_per_percentage_point_of_disagreement"] == pytest.approx(0.125)
    assert group["slope_uncertainty"]["interval_95"] == pytest.approx([0.125, 0.125])
    assert {row["league"] for row in group["leagues"]} == {"one", "two"}
    second["fixture_id"] = first["fixture_id"]
    with pytest.raises(ValueError, match="duplicate fixture"):
        score([first, second])
