"""Reconstruct EPL inputs and run the frozen football model at each registered cutoff."""

from dataclasses import replace
from datetime import timedelta
from statistics import fmean

from polymarket_alpha_lab.papersim import gates, soccer_model
from polymarket_alpha_lab.papersim.optimize.dataset import Fold, production_snapshot


RESULT_LAG = timedelta(hours=48)


def fixture_inputs(audit, target):
    cutoff = target.kickoff - timedelta(hours=1)
    seasons = {str(int(target.season) - 1), target.season}
    available = (
        game for game in audit.matches
        if game.league == target.league and game.season in seasons
        and game.kickoff + RESULT_LAG <= cutoff
        and (game.available_at is None or game.available_at <= cutoff)
    )
    training = tuple(sorted(available, key=lambda game: (game.kickoff, game.match_id)))
    visible = {(game.season, team) for game in training for team in (game.home_team, game.away_team)}
    visible.update((target.season, team) for team in (target.home_team, target.away_team))
    roster = tuple(row for row in audit.rosters if row[0] == target.league and (row[1], row[2]) in visible)
    fold = Fold(target.league, target.season, target.matchweek or 0, cutoff, training, (target,),
                frozenset(), RESULT_LAG.total_seconds() / 3600)
    return fold, production_snapshot(replace(audit, rosters=roster), fold)


def forecast(audit, target):
    fold, snapshot = fixture_inputs(audit, target)
    latest = max((game.kickoff for game in fold.train), default=None)
    last_five = [
        [g for g in fold.train if team in (g.home_team, g.away_team)][-5:]
        for team in (target.home_team, target.away_team)
    ]
    result = {
        "cutoff": fold.cutoff.isoformat(),
        "training_fixtures": len(fold.train),
        "latest_training_kickoff": latest.isoformat() if latest is not None else None,
        "o25_hits": (sum(g.home_goals + g.away_goals > 2.5 for games in last_five for g in games)
                     if all(len(games) == 5 for games in last_five) else None),
    }
    if snapshot is None:
        return {**result, "status": "incomplete_previous_season"}
    variants = soccer_model.fixture_variants(
        snapshot, target.home_team, target.league, target.away_team, target.league, season=target.season,
    )
    if not variants:
        return {**result, "status": "production_fixture_unavailable"}
    result["variants"] = [
        {
            "name": variant.spec.name,
            "winner": [variant.outputs.home_win, variant.outputs.draw, variant.outputs.away_win],
            "over_2_5": soccer_model.over_probability(variant.outputs, 2.5),
        }
        for variant in variants
    ]
    result["winner"] = [
        soccer_model.median([variant["winner"][direction] for variant in result["variants"]])
        for direction in range(3)
    ]
    result["over_2_5"] = soccer_model.median([variant["over_2_5"] for variant in result["variants"]])
    result["lambdas"] = [soccer_model.median([v.lambdas[i] for v in variants]) for i in (0, 1)]
    baseline = soccer_model.variant_outputs(
        fmean(game.home_goals for game in fold.train), fmean(game.away_goals for game in fold.train),
    )
    result["league"] = {
        "winner": [baseline.home_win, baseline.draw, baseline.away_win],
        "over_2_5": soccer_model.over_probability(baseline, 2.5),
    }
    return {**result, "status": "available"}


def price_checks(variants, entry, *, under_risk=False):
    """Run the four registered price checks at the CSV proxy without assuming fill, liquidity or news."""
    # A single level at the CSV price makes the frozen gate function evaluate that
    # price. Only its four price-dependent results describe the historical row.
    median = soccer_model.median(variants)
    quote = {"model_median": median, "qs_variants": variants}
    if entry <= 0:
        raise ValueError("expected a positive proxy price")
    level = (entry, gates.DEFAULT_NOTIONAL_USD / entry)
    result = gates.evaluate_candidate(quote, [level], fee_rate=gates.FEE_RATE_SPORTS, under_risk=under_risk)
    return {
        "checks": {
            "entry_window": result.checks["entry_window"],
            "variant_spread": result.checks["variant_spread<=6c"],
            "worst_edge": result.checks["worst>=+4c"],
            "net_after_haircut": result.checks["exec>=+8c" if under_risk else "exec>=+5c"],
        },
        "median": median, "spread": result.variant_spread, "worst_edge": result.worst_variant_edge,
        "adjusted_edge": result.exec_edge_haircut, "depth": None, "liquidity": None, "news": None,
    }
