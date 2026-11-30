"""Score the registered OPT-13 and OPT-12 studies from the same frozen fixture directions."""

from __future__ import annotations

import argparse
import gzip
import json
import math
from collections import Counter, defaultdict
from datetime import UTC, datetime
from hashlib import sha256
from pathlib import Path
from statistics import fmean

from tools.analysis import sports_history_resampling as stats
from tools.analysis.sports_history_closes import END, START
from tools.historical_replay.new_five import LEAGUES

SPLIT = datetime(2026, 1, 1, tzinfo=UTC)
MIN_FIXTURES = 30
DIRECTIONS = {
    "match_winner": ("home", "draw", "away"),
    "total_2_5": ("over", "under"),
    "basketball_moneyline": ("home", "away"),
}
FOOTBALL = ("match_winner", "total_2_5")
HORIZONS = ("30", "5")
REFERENCE = "bet365_power"
SECONDARY = "average_proportional"


def probability(p):
    if type(p) not in (int, float) or not math.isfinite(p) or not 0 <= p <= 1:
        raise ValueError("Invalid frozen probability")
    return p


def cost_price(p):
    """All-in cost per share, using registered spread and taker fee at the proxy fill."""
    ask = p + 0.005
    if ask > 1:
        return None
    return ask + 0.05 * ask * (1 - ask)


def unit_return(p, outcome):
    cost = cost_price(p)
    return None if cost is None else (outcome - cost) / cost


def price(row, horizon):
    point = row["windows"][horizon]
    return point["p"] if point is not None else None


def checked_rows(document):
    seen, kickoff_by_fixture = set(), {}
    for row in document["rows"]:
        sport, market, direction = row["sport"], row["market"], row["direction"]
        if market not in DIRECTIONS or direction not in DIRECTIONS[market]:
            raise ValueError("Unexpected registered market/direction")
        if sport != ("football" if market in FOOTBALL else "basketball"):
            raise ValueError("Inconsistent sport for market family")
        at = datetime.fromisoformat(row["kickoff"])
        if at.utcoffset() is None or not START <= at < END:
            raise ValueError("Kickoff outside registered period")
        at = at.astimezone(UTC)
        game = row["league"], row["fixture_id"]
        key = *game, market, direction
        if key in seen or kickoff_by_fixture.setdefault(game, at) != at:
            raise ValueError("Duplicate direction or inconsistent fixture time")
        seen.add(key)
        if type(row["outcome"]) is not int or row["outcome"] not in (0, 1):
            raise ValueError("Unsettled outcome")
        for horizon in HORIZONS:
            p = price(row, horizon)
            if p is None:
                continue
            probability(p)
            t = row["windows"][horizon]["t"]
            if type(t) is not int or not 0 <= int(at.timestamp()) - int(horizon) * 60 - t <= 300:
                raise ValueError("Frozen quote outside registered backward window")
        yield row | {"week": at.isocalendar()[:2], "half": "discovery" if at < SPLIT else "validation"}


def fixture_count(rows):
    return len({(r["league"], r["fixture_id"]) for r in rows})


def opt13_cell(rows, draws):
    ps = [price(r, "30") for r in rows]
    ys = [r["outcome"] for r in rows]
    probabilities_of_outcome = [p if y else 1 - p for p, y in zip(ps, ys)]
    impossible = probabilities_of_outcome.count(0)
    cost_rows = [(r, v) for r, p in zip(rows, ps) if (v := unit_return(p, r["outcome"])) is not None]
    returns = [(r["week"], v) for r, v in cost_rows]
    mean_price = fmean(ps) if rows else None
    rate = fmean(ys) if rows else None
    return {
        "contracts": len(rows),
        "fixtures": fixture_count(rows),
        "mean_price": mean_price,
        "yes_rate": rate,
        "yes_rate_minus_price": rate - mean_price if rows else None,
        "brier": fmean((p - y) ** 2 for p, y in zip(ps, ys)) if rows else None,
        "log_loss": fmean(-math.log(p) for p in probabilities_of_outcome)
        if rows and not impossible
        else None,
        "infinite_log_loss": bool(impossible),
        "zero_realized_probability_rows": impossible,
        "proxy_entry_above_one": len(rows) - len(returns),
        "proxy_cost_fixtures": fixture_count([r for r, _ in cost_rows]),
        "proxy_unit_net_return": stats.mean_summary(returns, draws),
    }


def opt13(rows, draws=stats.DRAWS):
    cells = defaultdict(list)
    groups = defaultdict(list)
    for r in rows:
        p = price(r, "30")
        if p is None:
            continue
        group = r["half"], r["sport"], r["market"]
        cells[*group, min(9, int(p * 10))].append(r)
        groups[group].append(r)
    table, calibration, candidates, selected = [], [], [], set()
    for half in ("discovery", "validation"):
        for market in DIRECTIONS:
            sport = "football" if market in FOOTBALL else "basketball"
            group = half, sport, market
            eligible = groups[group]
            observations = [(r["week"], (price(r, "30"),), r["outcome"]) for r in eligible]
            calibration.append(
                {
                    "half": half,
                    "sport": sport,
                    "market": market,
                    "fixtures": fixture_count(eligible),
                    **stats.coefficients(observations, ["polymarket"], interval=False),
                }
            )
            for band in range(10):
                measures = opt13_cell(cells[*group, band], draws)
                ret = measures["proxy_unit_net_return"]
                key = sport, market, band
                if (
                    half == "discovery"
                    and measures["proxy_cost_fixtures"] >= MIN_FIXTURES
                    and ret["mean"] is not None
                    and ret["mean"] > 0
                ):
                    selected.add(key)
                ci = ret["interval_95"]
                candidate = (
                    half == "validation"
                    and key in selected
                    and measures["proxy_cost_fixtures"] >= MIN_FIXTURES
                    and ci is not None
                    and ci[0] > 0
                )
                if candidate:
                    candidates.append({"sport": sport, "market": market, "bin": band})
                table.append(
                    {
                        "half": half,
                        "sport": sport,
                        "market": market,
                        "bin": band,
                        "fixed_by_discovery": key in selected,
                        "forward_check_candidate": candidate,
                        **measures,
                    }
                )
    return {
        "covered_fixtures": fixture_count(rows),
        "price_fixtures": fixture_count([r for r in rows if price(r, "30") is not None]),
        "priced_contracts": sum(len(v) for v in groups.values()),
        "calibration": calibration,
        "cells": table,
        "discovery_cells_fixed": len(selected),
        "prospective_checks": candidates,
        "decision_on_observed_data": "register_fixed_window_forward_checks"
        if candidates
        else "no_validated_cells_in_observed_contracts",
    }


def quote_gap(row):
    if row.get("history_receipt") is None:
        return "transport_failure" if row.get("transport_receipts") else "history_response_unavailable"
    return (
        "window_has_no_quote_within_five_minutes"
        if row.get("trace_points", 0)
        else "official_history_empty"
    )


def source_price(row, source):
    series = (row.get("bookmaker") or {}).get(source) or {}
    family = series.get(row["market"]) or {}
    value = family.get(row["direction"])
    return None if value is None else probability(value)


def cohort(rows, bookmaker_fixtures=()):
    fixtures = defaultdict(dict)
    for row in rows:
        if row["league"] in LEAGUES and row["market"] in FOOTBALL:
            fixtures[row["league"], row["fixture_id"]][row["market"], row["direction"]] = row
    included, gaps = [], Counter()
    joined = {}
    for key, directions in fixtures.items():
        ids = {
            (key[0], b["fixture_id"])
            for row in directions.values()
            if (b := row.get("bookmaker")) and b.get("status") == "matched"
        }
        for source_id in ids:
            joined.setdefault(source_id, set()).add(key)
    for registered in bookmaker_fixtures:
        key = registered["league"], registered["fixture_id"]
        if key not in joined:
            for market in FOOTBALL:
                for side in DIRECTIONS[market]:
                    gaps[
                        key[0], market, side, "both", "registered_fixture_without_exact_gamma_match"
                    ] += 1
    for game_key, directions in sorted(fixtures.items()):
        league = game_key[0]
        missing = set()
        ids = set()
        for market in FOOTBALL:
            for side in DIRECTIONS[market]:
                row = directions.get((market, side))
                if row is None:
                    missing.add((league, market, side, "both", "gamma_direction_missing"))
                    continue
                bookmaker = row.get("bookmaker") or {}
                if bookmaker.get("status") != "matched":
                    missing.add(
                        (league, market, side, "both", bookmaker.get("status") or "no_bookmaker_mapping")
                    )
                else:
                    ids.add(bookmaker["fixture_id"])
                    if len(joined[league, bookmaker["fixture_id"]]) != 1:
                        missing.add(
                            (
                                league,
                                market,
                                side,
                                "both",
                                "multiple_gamma_fixtures_for_registered_close",
                            )
                        )
                    if source_price(row, REFERENCE) is None:
                        missing.add((league, market, side, "both", "bet365_close_incomplete"))
                for horizon in HORIZONS:
                    if price(row, horizon) is None:
                        missing.add((league, market, side, horizon, quote_gap(row)))
        if len(ids) > 1:
            raise ValueError("Fixture maps to conflicting bookmaker identities")
        if missing:
            gaps.update(missing)
        else:
            if any(
                sum(directions[market, side]["outcome"] for side in DIRECTIONS[market]) != 1
                for market in FOOTBALL
            ):
                raise ValueError("Winner and total must each have a unique settled direction")
            included.extend(directions[k] for k in sorted(directions))
    return included, len(fixtures), gaps


def positive(interval):
    return interval is not None and interval[0] > 0


def deviation(gaps):
    if not gaps:
        return None
    ordered = sorted(gaps)
    return {
        "mean": fmean(ordered),
        "mean_absolute": fmean(abs(x) for x in ordered),
        "quantiles": {
            key: stats.quantile(ordered, q)
            for key, q in (
                ("min", 0),
                ("p10", 0.1),
                ("p25", 0.25),
                ("median", 0.5),
                ("p75", 0.75),
                ("p90", 0.9),
                ("max", 1),
            )
        },
    }


def opt12(rows, draws=stats.DRAWS, bookmaker_fixtures=()):
    strict, identified, gaps = cohort(rows, bookmaker_fixtures)
    calibration, joint, differences, mechanical = [], [], [], []
    supported = []
    for horizon in HORIZONS:
        for market in FOOTBALL:
            group = [r for r in strict if r["market"] == market]
            info = {"minutes_before_kickoff": int(horizon), "market": market}
            for source in (REFERENCE, SECONDARY):
                sample = [
                    (r, price(r, horizon), q)
                    for r in group
                    if (q := source_price(r, source)) is not None
                ]
                meta = info | {
                    "reference": source,
                    "directions": len(sample),
                    "fixtures": fixture_count([r for r, _, _ in sample]),
                }
                observations = [(r["week"], (p, q), r["outcome"]) for r, p, q in sample]
                for j, name in enumerate(("polymarket", source)):
                    single = [(w, (ps[j],), y) for w, ps, y in observations]
                    calibration.append(
                        meta | {"source": name, **stats.coefficients(single, [name], interval=False)}
                    )
                # Only the registered single-company comparison supplies the decision and its joint CI.
                regression = stats.coefficients(
                    observations, ["polymarket", source], interval=(source == REFERENCE), draws=draws
                )
                joint.append(meta | regression)
                selected, absolute_over, qualified = [], 0, 0
                for r, p, q in sample:
                    cost = cost_price(p)
                    if cost is None:
                        continue
                    qualified += 1
                    absolute_over += abs(q - p) > cost - p
                    if q > cost:
                        selected.append((r, unit_return(p, r["outcome"])))
                differences.append(
                    meta
                    | {
                        "reference_minus_polymarket": deviation([q - p for _, p, q in sample]),
                        "comparable_cost_proxy": qualified,
                        "absolute_gap_above_cost": absolute_over,
                        "absolute_gap_above_cost_fraction": absolute_over / qualified
                        if qualified
                        else None,
                        "reference_above_cost": len(selected),
                    }
                )
                returns = stats.mean_summary([(r["week"], v) for r, v in selected], draws)
                mechanical.append(
                    meta
                    | {
                        "selected_directions": len(selected),
                        "selected_fixtures": fixture_count([r for r, _ in selected]),
                        "proxy_unit_net_return": returns,
                    }
                )
                bet365_slope = regression["coefficients"][source]
                if (
                    source == REFERENCE
                    and positive(bet365_slope["interval_95"])
                    and returns["mean"] is not None
                    and returns["mean"] > 0
                    and positive(returns["interval_95"])
                ):
                    supported.append(info)
    return {
        "registered_bookmaker_fixtures": len(bookmaker_fixtures),
        "observed_five_league_fixtures": identified,
        "strict_intersection_fixtures": fixture_count(strict),
        "strict_intersection_directions": len(strict),
        "coverage_gaps": [
            {"league": lg, "market": m, "direction": s, "window": h, "reason": why, "fixtures": n}
            for (lg, m, s, h, why), n in sorted(gaps.items())
        ],
        "calibration": calibration,
        "joint": joint,
        "differences": differences,
        "mechanical": mechanical,
        "supported_market_windows": supported,
        "opt8_decision_on_observed_data": "ask_owner_about_paid_source"
        if supported
        else "withdraw_opt8",
    }


def portable(value):
    if isinstance(value, float):
        return round(value, 10) or 0.0
    if isinstance(value, dict):
        return {k: portable(v) for k, v in value.items()}
    if isinstance(value, list):
        return [portable(v) for v in value]
    return value


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("frozen", type=Path)
    parser.add_argument("--study", required=True, choices=("opt13", "opt12"))
    args = parser.parse_args()
    data = args.frozen.read_bytes()
    doc = json.loads(gzip.decompress(data) if data.startswith(b"\x1f\x8b") else data)
    rows = list(checked_rows(doc))
    result = (
        opt13(rows)
        if args.study == "opt13"
        else opt12(rows, bookmaker_fixtures=doc["bookmaker_fixtures"])
    )
    gaps = Counter(
        (r["league"], r["market"], r["direction"], h, quote_gap(r))
        for r in rows
        for h in HORIZONS
        if price(r, h) is None
    )
    report = {
        "study": args.study,
        "input_sha256": sha256(data).hexdigest(),
        "descriptive_only": True,
        "bootstrap_seed": stats.SEED,
        "bootstrap_draws": stats.DRAWS,
        "minimum_weeks": stats.MIN_WEEKS,
        "catalog_coverage": doc.get("league_coverage"),
        "endpoint_rejections": doc.get("endpoint_rejections"),
        "price_gaps": [
            {"league": lg, "market": m, "direction": side, "window": h, "reason": why, "count": n}
            for (lg, m, side, h, why), n in sorted(gaps.items())
        ],
        **result,
    }
    print(json.dumps(portable(report), indent=2, sort_keys=True, ensure_ascii=False, allow_nan=False))


if __name__ == "__main__":
    main()
