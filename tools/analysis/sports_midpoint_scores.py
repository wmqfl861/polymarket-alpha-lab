"""Evaluate the FX-62 tests on same-token forward and closing books."""

from collections import Counter, defaultdict
from math import fsum, isclose
from statistics import fmean

from tools.analysis import sports_forward_scores as original

SCHEMA = "sports-forward-midpoints-v1"


def price_components(row):
    if not row.get("direction"):
        return None, row.get("price_pair_gap") or "direction_missing"
    entry, close = row.get("forward_book"), row.get("closing_book")
    if not entry or not close:
        return None, "window_missing"
    for field in ("contract_identity_sha256", "contract_terms_sha256"):
        if not entry.get(field) or entry[field] != close.get(field):
            return None, "contract_or_terms_mismatch"

    for slot, book in (("forward", entry), ("closing", close)):
        if book.get("bid") is None or book.get("ask") is None:
            return None, slot + "_side_missing"
        bid, ask = original.probability(book["bid"]), original.probability(book["ask"])
        if not 0 < bid < ask < 1:
            return None, slot + "_quote_invalid"
    for price, expected in ((entry["ask"], row.get("entry_ask")), (close["bid"], row.get("close_bid"))):
        if expected is not None and not isclose(price, expected, rel_tol=0, abs_tol=1e-12):
            raise ValueError("Executable book and frozen price disagree")

    entry_mid = (entry["bid"] + entry["ask"]) / 2
    close_mid = (close["bid"] + close["ask"]) / 2
    entry_half = (entry["ask"] - entry["bid"]) / 2
    close_half = (close["ask"] - close["bid"]) / 2
    entry_fee, close_fee = row.get("entry_fee"), row.get("close_fee")
    if entry_fee is not None:
        original.probability(entry_fee)
    if close_fee is not None:
        original.probability(close_fee)
    both_fees = None if entry_fee is None or close_fee is None else entry_fee + close_fee
    directed = row.get("directed_model_probability")
    move = close_mid - entry_mid
    return {
        "kickoff": row["kickoff"],
        "move": move,
        "gap": None if directed is None else original.probability(directed) - entry_mid,
        "entry_half_spread": entry_half,
        "close_half_spread": close_half,
        "spread_cost": entry_half + close_half,
        "both_fees": both_fees,
        "entry_cost": None if entry_fee is None else entry_half + entry_fee,
        "net": None if both_fees is None else move - entry_half - close_half - both_fees,
    }, None


def movement_slope(sample):
    denominator = fsum(r["gap"] ** 2 for r in sample)
    if denominator == 0:
        return None
    return fsum(r["gap"] * r["move"] for r in sample) / denominator


def mean_movement(sample):
    return fmean(r["move"] for r in sample)


def summarize(rows):
    legacy = original.compare(rows)
    pairs, gaps = [], Counter()
    for row in rows:
        prices, reason = price_components(row)
        if reason:
            gaps[reason] += 1
        else:
            pairs.append(prices)
    costs = {}
    for key in ("entry_half_spread", "close_half_spread", "spread_cost", "both_fees", "entry_cost", "net"):
        observed = [pair[key] for pair in pairs if pair[key] is not None]
        costs[key] = {"pairs": len(observed), "mean": fmean(observed) if observed else None}
    slopes = [pair for pair in pairs if pair["gap"] is not None]
    move = mean_movement(pairs) if pairs else None
    move_interval = original.week_interval(pairs, mean_movement)
    move_bounds = move_interval["interval_95"]
    coefficient_bounds = legacy["joint_uncertainty"]["interval_95"]
    metrics_pass = bool(
        min(legacy["outcome_pairs"], len(pairs)) >= original.MIN_FIXTURES
        and coefficient_bounds and coefficient_bounds[0] > 0
        and move is not None and move > 0 and move_bounds and move_bounds[0] > 0
    )
    return {
        "fixtures": len(rows),
        "outcome_pairs": legacy["outcome_pairs"],
        "joint_model_coefficient": legacy["joint_model_coefficient"],
        "joint_uncertainty": legacy["joint_uncertainty"],
        "brier": legacy["brier"],
        "midpoint_pairs": len(pairs),
        "midpoint_move": move,
        "midpoint_uncertainty": move_interval,
        "slope_pairs": len(slopes),
        "movement_per_percentage_point_of_disagreement": movement_slope(slopes),
        "slope_uncertainty": original.week_interval(slopes, movement_slope),
        "costs": costs,
        "legacy_net_pairs": legacy["price_pairs"],
        "legacy_net": legacy["net_price_move_per_share"],
        "gaps": dict(sorted(gaps.items())),
        "sample_kind": legacy["sample_kind"],
        "pooled_metrics_pass": metrics_pass,
    }


def report(document):
    if document.get("schema") != SCHEMA:
        raise ValueError("Expected versioned FX-62 midpoint inputs")
    by_group = defaultdict(dict)
    for row in document["rows"]:
        original.fixture_week(row)
        key = row["model"], row["market"]
        fixture = row["fixture_id"]
        if not fixture or not row["league"] or fixture in by_group[key]:
            raise ValueError("Missing or duplicate fixture within a pooled model and market")
        by_group[key][fixture] = row
    groups = []
    for (model, market), records in sorted(by_group.items()):
        rows = list(records.values())
        pooled = summarize(rows)
        by_league = defaultdict(list)
        for row in rows:
            by_league[row["league"]].append(row)
        per_league = []
        for league, items in sorted(by_league.items()):
            local = pooled.copy() if len(items) == len(rows) else summarize(items)
            del local["pooled_metrics_pass"]
            coefficient, move = local["joint_model_coefficient"], local["midpoint_move"]
            local["both_local_point_estimates_negative"] = (
                None if coefficient is None or move is None else coefficient < 0 and move < 0
            )
            if not pooled["pooled_metrics_pass"]:
                local["pooled_test_result_for_league"] = "pooled_metrics_not_met"
            elif local["both_local_point_estimates_negative"] is None:
                local["pooled_test_result_for_league"] = "local_points_unavailable"
            elif local["both_local_point_estimates_negative"]:
                local["pooled_test_result_for_league"] = "excluded_both_local_points_negative"
            else:
                local["pooled_test_result_for_league"] = "pooled_metrics_met"
            per_league.append({"league": league, **local})
        groups.append({"model": model, "market": market, **pooled, "leagues": per_league})
    return {
        "schema": SCHEMA,
        "minimum_fixtures_per_pooled_metric": original.MIN_FIXTURES,
        "week_bootstrap_draws": original.BOOTSTRAP_DRAWS,
        "seed": original.SEED,
        "groups": groups,
    }
