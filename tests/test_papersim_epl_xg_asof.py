from dataclasses import replace
from datetime import UTC, datetime, timedelta
from itertools import permutations

from polymarket_alpha_lab.papersim import gates, soccer_model
from polymarket_alpha_lab.papersim.optimize.dataset import HistoricalMatch, HistoryAudit
from tools.historical_replay.epl_xg_asof import fixture_inputs, forecast, price_checks


def test_future_and_within_lag_xg_cannot_change_any_production_variant():
    clubs = [f"club-{i}" for i in range(20)]

    def match(i, season, kickoff, home, away):
        return HistoricalMatch(str(i), "EPL", season, None, kickoff, home, away, 1.5, 1.2, 2, 1)

    first = datetime(2024, 8, 1, tzinfo=UTC)
    prior = tuple(
        match(i, "2024", first + timedelta(hours=12 * i), home, away)
        for i, (home, away) in enumerate(permutations(clubs, 2))
    )
    at = datetime(2025, 9, 20, 16, tzinfo=UTC)
    target = match(555, "2025", at, clubs[0], clubs[1])
    current = tuple(
        match(600 + i, "2025", at - timedelta(days=8), club, clubs[(i + 1) % 20])
        for i, club in enumerate(clubs)
    )
    waiting = match(700, "2025", at - timedelta(hours=24), clubs[0], clubs[1])
    future = match(701, "2025", at + timedelta(days=8), clubs[1], clubs[0])
    late_report = replace(waiting, match_id="702", kickoff=at - timedelta(days=5), available_at=at)
    roster = tuple(("EPL", season, team, str(i)) for season in ("2024", "2025") for i, team in enumerate(clubs))
    audit = HistoryAudit((*prior, *current, late_report, waiting, target, future), (), (), (), roster)
    original = forecast(audit, target)
    changed = replace(audit, matches=(
        *prior, *current, replace(late_report, away_xg=18), replace(waiting, home_xg=19),
        replace(target, home_goals=12), replace(future, away_xg=15),
    ))
    assert fixture_inputs(audit, target)[1] == fixture_inputs(changed, target)[1]
    assert original["training_fixtures"] == 400
    assert original["status"] == "available" and len(original["variants"]) == 10
    assert original == forecast(changed, target)
    past = replace(audit, matches=(*prior, replace(current[0], home_xg=9), *current[1:],
                                   late_report, waiting, target, future))
    assert forecast(past, target)["variants"] != original["variants"]


def test_registered_price_checks_match_production_and_leave_csv_depth_unknown():
    variants = [0.57, 0.58] * 5
    for entry in (0.08, 0.20, 0.48137, 0.56, 0.93):
        row = price_checks(variants, entry)
        production = gates.evaluate_candidate(
            {"model_median": soccer_model.median(variants), "qs_variants": variants},
            [(entry, 10_000)],
        )
        assert row["checks"] == {
            "entry_window": production.checks["entry_window"],
            "variant_spread": production.checks["variant_spread<=6c"],
            "worst_edge": production.checks["worst>=+4c"],
            "net_after_haircut": production.checks["exec>=+5c"],
        }
        assert row["adjusted_edge"] == production.exec_edge_haircut
        assert row["depth"] is row["liquidity"] is row["news"] is None
