"""Compare submitted and delivered sports highlights using their evidence as of a fixed time."""
import argparse
from collections import Counter, defaultdict
from datetime import datetime, timedelta
import gzip
import json
from math import isfinite, sqrt
from pathlib import Path
from statistics import NormalDist, fmean

from polymarket_alpha_lab.papersim.gates import fee_cost
from polymarket_alpha_lab.papersim.optimize.metrics import binary_brier


def instant(value):
    at = datetime.fromisoformat(value)
    if at.utcoffset() is None:
        raise ValueError("timezone_required")
    return at


def probability(value):
    if value is None:
        return None
    result = float(value)
    if not isfinite(result) or not 0 <= result <= 1:
        raise ValueError("probability_out_of_range")
    return result


def interval(wins, count):
    if not count:
        return None
    z = NormalDist().inv_cdf(0.975)
    rate = wins / count
    divisor = 1 + z * z / count
    center = (rate + z * z / (2 * count)) / divisor
    radius = z * sqrt(rate * (1 - rate) / count + z * z / (4 * count * count)) / divisor
    return [max(0.0, center - radius), min(1.0, center + radius)]


def win_loss(rows):
    counts = Counter(row["outcome"] for row in rows)
    wins, losses = counts["won"], counts["lost"]
    n = wins + losses
    return {"picks": len(rows), "outcomes": dict(sorted(counts.items())), "wins": wins, "losses": losses,
            "graded": n, "coverage": n / len(rows) if rows else None,
            "hit_rate": wins / n if n else None, "wilson_95": interval(wins, n)}


def forecast_scores(rows, field):
    predictions = [(probability(row[field]), row["outcome"] == "won") for row in rows
                   if row["outcome"] in {"won", "lost"} and row.get(field) is not None]
    return {"n": len(predictions),
            "mean_probability": fmean(p for p, won in predictions) if predictions else None,
            "hit_rate": fmean(won for p, won in predictions) if predictions else None,
            "brier": fmean(binary_brier(p, won) for p, won in predictions) if predictions else None}


def returns(rows):
    theoretical, corroborated = [], []
    missing_cost = 0
    for row in rows:
        if row.get("best_ask_verified") is not True or row.get("price") is None or row.get("fee_rate") is None:
            missing_cost += 1
            continue
        price = probability(row["price"])
        rate = probability(row["fee_rate"])
        cost = price + fee_cost(price, rate)
        if row["outcome"] in {"won", "lost"}:
            theoretical.append((row["outcome"] == "won") - cost)
        if row.get("settlement_basis") == "official_and_exchange" and row.get("terminal_payout") is not None:
            corroborated.append(probability(row["terminal_payout"]) - cost)
    output = {name: {"n": len(values), "sum_per_one_share_each": sum(values) if values else None,
                     "mean_per_share": fmean(values) if values else None}
              for name, values in (("binary_outcome_theoretical", theoretical), ("corroborated_payout", corroborated))}
    return {**output, "missing_cost": missing_cost}


def grouped(rows, key):
    result = defaultdict(list)
    for row in rows:
        result[str(row.get(key) or "unknown")].append(row)
    return result


def market_comparison(rows):
    output = {}
    for basis, sample in sorted(grouped(rows, "market_probability_basis").items()):
        paired = [r for r in sample if r.get("market_probability") is not None and r.get("model_probability") is not None]
        sides = defaultdict(list)
        for row in sample:
            market = probability(row.get("market_probability"))
            tag = "missing" if market is None else "tie" if market == 0.5 else "agrees" if market > 0.5 else "opposes"
            sides[tag].append(row)
        output[basis] = {"picks": len(sample), "model": forecast_scores(paired, "model_probability"),
                         "market": forecast_scores(paired, "market_probability"),
                         "selected_direction": {tag: {**win_loss(group), "one_share": returns(group)}
                                                for tag, group in sorted(sides.items())}}
    return output


def summarize(rows, cutoff):
    return {**win_loss(rows), "model": forecast_scores(rows, "model_probability"),
            "mature_at_least_24h": win_loss([r for r in rows if instant(r["kickoff"]) <= cutoff - timedelta(days=1)]),
            "one_share": returns(rows), "market_comparison": market_comparison(rows),
            "groups": {field: {name: {**win_loss(group), "model": forecast_scores(group, "model_probability")}
                               for name, group in sorted(grouped(rows, field).items())}
                       for field in ("sport", "league", "market_kind")}}


def compare(submissions, cutoff, *, forward_start=None):
    start = forward_start if forward_start is not None else cutoff - timedelta(days=14)
    if start >= cutoff:
        raise ValueError("empty_time_window")
    middle = cutoff - timedelta(days=7)
    rows = []
    for row in submissions:
        when = instant(row["submitted_at"])
        if start <= when < cutoff and when < instant(row["kickoff"]):
            rows.append(row)
    rows.sort(key=lambda r: (instant(r["submitted_at"]), r.get("job_sha256", "")))
    report = {"as_of": cutoff.isoformat(), "start": start.isoformat(), "cohorts": {}}
    if forward_start is None:
        report["middle"] = middle.isoformat()
    else:
        report["two_weeks_complete"] = cutoff >= start + timedelta(days=14)
    for name in ("platform_accepted", "all_submitted"):
        seen = set()
        windows = {"forward": []} if forward_start is not None else {"previous": [], "recent": []}
        skipped = {window: Counter() for window in windows}
        for row in rows:
            if name == "platform_accepted" and not (
                row["accepted"] is True and row.get("confirmed_at")
                and instant(row["submitted_at"]) <= instant(row["confirmed_at"]) <= cutoff
            ):
                continue
            window = "forward"
            if forward_start is None:
                window = "recent" if instant(row["submitted_at"]) >= middle else "previous"
            key = (row["fixture_key"], row.get("market_id"), row.get("token_id"))
            if not all(key):
                skipped[window]["identity_unverified"] += 1
            elif key in seen:
                skipped[window]["duplicate"] += 1
            else:
                seen.add(key)
                windows[window].append(row)
        report["cohorts"][name] = {
            window: {**summarize(sample, cutoff), "excluded_submissions": dict(skipped[window])}
            for window, sample in windows.items()}
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("input", type=Path, help="as-of evidence export (JSON or JSON gzip)")
    parser.add_argument("--forward-start", type=instant, help="evaluate only submissions since registration")
    args = parser.parse_args()
    reader = gzip.open if args.input.suffix == ".gz" else open
    with reader(args.input, "rt", encoding="utf-8") as source:
        document = json.load(source)
    cutoff = instant(document["cutoff"])
    if instant(document["start"]) > (args.forward_start or cutoff - timedelta(days=14)):
        raise ValueError("evidence_does_not_cover_requested_window")
    print(json.dumps(compare(document["submissions"], cutoff, forward_start=args.forward_start),
                     ensure_ascii=False, indent=2, sort_keys=True, allow_nan=False))


if __name__ == "__main__":
    main()
