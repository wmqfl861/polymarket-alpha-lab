from datetime import UTC, datetime, timedelta

import pytest

from tools.analysis.recommendation_quality import compare


END = datetime(2026, 12, 5, 3, 30, tzinfo=UTC)


def selection(key, days_back, outcome, *, accepted=True, **extra):
    tick = END - timedelta(days=days_back)
    return {"fixture_key": key, "market_id": key, "token_id": "1", "sport": "basketball", "league": "NCAA",
            "market_kind": "match_winner", "submitted_at": tick.isoformat(), "accepted": accepted,
            "confirmed_at": tick.isoformat() if accepted else None, "kickoff": (tick + timedelta(hours=1)).isoformat(),
            "outcome": outcome, "model_probability": "0.7", "market_probability": "0.6",
            "market_probability_basis": "paired_midpoints", "price": 0.55, "fee_rate": 0.05,
            "settlement_basis": "official_score", "best_ask_verified": True, **extra}


def test_quality_comparison_keeps_denominators_paired_and_delivery_cohorts_separate():
    rows = [selection("a", 8, "won", accepted=False), selection("a", 7, "won"),
            selection("b", 6, "lost", market_probability=None, market_probability_basis="missing"),
            selection("c", 0.1, "unplayed"), selection("d", 5, "split", settlement_basis="official_and_exchange",
                                                       terminal_payout="0.5"),
            selection("e", 4, "won", confirmed_at=(END + timedelta(seconds=1)).isoformat()),
            selection("f", 3, "lost", token_id=None), selection("g", 15, "won")]
    result = compare(rows, END)["cohorts"]
    recent = result["platform_accepted"]["recent"]
    assert (recent["wins"], recent["losses"], recent["picks"], recent["coverage"]) == (1, 1, 4, 0.5)
    assert recent["excluded_submissions"] == {"identity_unverified": 1}
    assert recent["mature_at_least_24h"]["picks"] == 3
    assert recent["model"]["brier"] == pytest.approx((0.3**2 + 0.7**2) / 2)
    paired = recent["market_comparison"]["paired_midpoints"]
    assert paired["market"]["n"] == paired["model"]["n"] == 1
    assert paired["market"]["brier"] == pytest.approx(0.4**2)
    assert recent["one_share"]["corroborated_payout"]["mean_per_share"] == pytest.approx(0.5 - 0.55 - 0.012375)
    assert result["all_submitted"]["previous"]["wins"] == 1
    assert result["all_submitted"]["recent"]["excluded_submissions"] == {"duplicate": 1, "identity_unverified": 1}
    assert result["platform_accepted"]["previous"]["hit_rate"] is None


def test_a_legacy_price_without_a_known_cost_basis_can_score_the_pick_but_not_its_return():
    row = selection("a", 2, "won", best_ask_verified=False)
    recent = compare([row], END)["cohorts"]["platform_accepted"]["recent"]
    assert recent["wins"] == recent["one_share"]["missing_cost"] == 1
    assert recent["one_share"]["binary_outcome_theoretical"]["sum_per_one_share_each"] is None


def test_forward_view_starts_at_registration_and_keeps_unplayed_highlights():
    rows = [selection("before", 4, "won"), selection("after", 1, "unplayed"),
            selection("future_receipt", 1, "lost", confirmed_at=(END + timedelta(seconds=1)).isoformat())]
    shadow = compare(rows, END, forward_start=END - timedelta(days=2))
    assert not shadow["two_weeks_complete"]
    report = shadow["cohorts"]["platform_accepted"]["forward"]
    assert report["outcomes"] == {"unplayed": 1} and report["hit_rate"] is None
