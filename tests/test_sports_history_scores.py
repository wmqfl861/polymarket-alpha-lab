from datetime import UTC, datetime, timedelta

import pytest

from tools.analysis import sports_history_resampling as stats
from tools.analysis import sports_history_scores as scores


def fixture(identifier, kickoff, **extra):
    root = {
        "league": "por",
        "sport": "football",
        "fixture_id": identifier,
        "kickoff": kickoff.isoformat(),
    }
    prices = {
        "match_winner": {"home": 0.5, "draw": 0.3, "away": 0.2},
        "total_2_5": {"over": 0.48, "under": 0.52},
    }
    bookmaker = {
        "status": "matched",
        "fixture_id": identifier,
        "bet365_power": prices,
        "average_proportional": prices,
    }
    return [
        dict(
            root,
            market=m,
            direction=side,
            outcome=int(side in ("home", "over")),
            bookmaker=bookmaker,
            windows={h: {"p": p, "t": int(kickoff.timestamp()) - int(h) * 60} for h in ("30", "5")},
            **extra,
        )
        for m, sides in prices.items()
        for side, p in sides.items()
    ]


def test_discovery_selection_is_frozen_across_halves_and_utc_weeks():
    rows = []
    for half in (datetime(2025, 7, 1, tzinfo=UTC), datetime(2026, 1, 1, tzinfo=UTC)):
        for i in range(32):
            kickoff = half + timedelta(days=i * 2)
            row = fixture(str(half.year) + "-" + str(i), kickoff)[0]
            p = 0.8 if half.year == 2025 or i < 31 else 0.05
            row["windows"]["30"]["p"] = p
            rows.append(row)
    report = scores.opt13(list(scores.checked_rows({"rows": rows})), draws=30)
    assert len(report["cells"]) == 60
    assert report["prospective_checks"] == [{"market": "match_winner", "sport": "football", "bin": 8}]
    late_cheap = next(
        c
        for c in report["cells"]
        if c["half"] == "validation" and c["market"] == "match_winner" and c["bin"] == 0
    )
    assert late_cheap["fixtures"] == 1 and not late_cheap["fixed_by_discovery"]


def test_all_five_directions_and_both_times_are_required_for_each_pair():
    kickoff = datetime(2025, 12, 1, tzinfo=UTC)
    complete = fixture("good", kickoff)
    partial = fixture("early", kickoff)
    partial[-1]["windows"]["5"] = None
    rows = list(scores.checked_rows({"rows": complete + partial}))
    report = scores.opt12(
        rows,
        draws=20,
        bookmaker_fixtures=[{"league": "por", "fixture_id": key} for key in ("good", "early", "absent")],
    )
    assert report["strict_intersection_fixtures"] == 1
    assert report["strict_intersection_directions"] == 5
    assert report["registered_bookmaker_fixtures"] == 3
    assert any(
        g["reason"] == "registered_fixture_without_exact_gamma_match" for g in report["coverage_gaps"]
    )
    assert next(g for g in report["coverage_gaps"] if g["window"] == "5")["direction"] == "under"
    assert all(r["fixtures"] == 1 for r in report["mechanical"])
    assert report["opt8_decision_on_observed_data"] == "withdraw_opt8"


def test_duplicate_fixture_and_future_or_stale_points_fail_closed():
    row = fixture("test", datetime(2025, 12, 1, tzinfo=UTC))[0]
    with pytest.raises(ValueError, match="Duplicate direction"):
        list(scores.checked_rows({"rows": [row, row]}))
    row["windows"]["30"]["t"] += 1
    with pytest.raises(ValueError, match="backward window"):
        list(scores.checked_rows({"rows": [row]}))
    row["windows"]["30"]["t"] -= 302
    with pytest.raises(ValueError, match="backward window"):
        list(scores.checked_rows({"rows": [row]}))


def test_proxy_fill_fee_threshold_and_boundary_preserve_scores():
    p, y = 0.2, 1
    cost = p + 0.005 + 0.05 * 0.205 * 0.795
    assert scores.unit_return(p, y) == pytest.approx((1 - cost) / cost)
    row = fixture("bound", datetime(2026, 2, 1, tzinfo=UTC))[0]
    row["windows"]["30"]["p"] = 1
    row["outcome"] = 0
    checked = list(scores.checked_rows({"rows": [row]}))
    out = scores.opt13(checked, draws=10)
    cell = next(c for c in out["cells"] if c["contracts"])
    assert cell["bin"] == 9 and cell["brier"] == 1
    assert cell["proxy_entry_above_one"] == 1 and cell["proxy_unit_net_return"]["n"] == 0
    assert cell["infinite_log_loss"] and not cell["log_loss"]


def test_week_block_logistic_refits_preserve_cluster_and_detect_singularity():
    rows = []
    for week in range(8):
        for p, q, y in (
            (0.2, 0.3, 0),
            (0.2, 0.3, 1),
            (0.6, 0.2, 0),
            (0.6, 0.2, 1),
            (0.7, 0.8, 1),
            (0.7, 0.8, 0),
        ):
            rows.append((week, (p, q), y))
    report = stats.coefficients(rows, ["pm", "book"], interval=True, draws=30)
    for name in ("intercept", "pm", "book"):
        value = report["coefficients"][name]
        assert value["estimate"] == pytest.approx(0, abs=1e-9)
        assert value["interval_95"] == pytest.approx([0, 0], abs=1e-9)
    joint = stats.coefficients(
        [(w, (p, p), y) for w, (p, q), y in rows], ["p", "q"], interval=True, draws=10
    )
    assert joint["fit"] == "unidentifiable"
    assert joint["coefficients"]["p"]["interval_95"] is None
