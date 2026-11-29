"""Report the two registered OPT-4 diagnostics on frozen forward observations."""

from __future__ import annotations

import argparse
import json
import math
import runpy
from collections import Counter, defaultdict
from datetime import UTC, datetime
from pathlib import Path
from random import Random
from statistics import fmean

from tools.analysis.sports_market_benchmarks import AUDITOR

MIN_FIXTURES = 300
BOOTSTRAP_DRAWS = 400
SEED = 20261128
AUDIT = runpy.run_path(str(AUDITOR))


def probability(value):
    if (
        type(value) not in (int, float)
        or not math.isfinite(value)
        or not 0 <= value <= 1
    ):
        raise ValueError("Expected a finite probability between zero and one")
    return value


def fixture_week(row):
    kickoff = datetime.fromisoformat(row["kickoff"])
    if kickoff.tzinfo is None:
        raise ValueError("Kickoff time must include its time zone")
    return kickoff.astimezone(UTC).isocalendar()[:2]


def joint_coefficient(rows):
    if len(rows) < 4 or len({row["outcome"] for row in rows}) != 2:
        return None
    logit = AUDIT["logit"]
    xs = [
        [logit(row["market_probability"]), logit(row["model_probability"])]
        for row in rows
    ]
    try:
        beta, _ = AUDIT["logistic"](xs, [row["outcome"] for row in rows])
        if not all(math.isfinite(value) for value in beta):
            return None
        # Complete or quasi-complete separation has no finite maximum.
        linear = [beta[0] + beta[1] * x[0] + beta[2] * x[1] for x in xs]
        signed = [
            (2 * row["outcome"] - 1) * eta
            for row, eta in zip(rows, linear, strict=True)
        ]
        if min(signed) >= -1e-10 and max(signed) > 1e-10:
            return None
        # Check the last estimate actually solves the score equations. The archived
        # Newton solver returns its last iterate even if it exhausts its budget.
        grad = [0.0, 0.0, 0.0]
        for row, x, eta in zip(rows, xs, linear, strict=True):
            p = 1 / (1 + math.exp(-max(-700, min(eta, 700))))
            for i, factor in enumerate((1.0, *x)):
                grad[i] += factor * (row["outcome"] - p)
        if max(map(abs, grad)) > 1e-7 * len(rows):
            return None
        return beta[2]
    except (ZeroDivisionError, OverflowError, ValueError):
        return None


def week_interval(rows, statistic):
    groups = defaultdict(list)
    for row in rows:
        groups[fixture_week(row)].append(row)
    result = {"weeks": len(groups), "valid_draws": 0, "interval_95": None}
    if len(groups) < 2:
        return result | {"status": "fewer_than_two_utc_weeks"}
    blocks = [groups[key] for key in sorted(groups)]
    rng = Random(SEED)
    samples = []
    for _ in range(BOOTSTRAP_DRAWS):
        draw = [row for block in rng.choices(blocks, k=len(blocks)) for row in block]
        estimate = statistic(draw)
        if estimate is not None and math.isfinite(estimate):
            samples.append(estimate)
    result["valid_draws"] = len(samples)
    if len(samples) != BOOTSTRAP_DRAWS:
        return result | {"status": "some_week_resamples_unidentifiable"}
    samples.sort()
    return result | {
        "status": "estimated",
        "interval_95": [
            samples[int((len(samples) - 1) * quantile)] for quantile in (0.025, 0.975)
        ],
    }


def price_move(row):
    fields = ("entry_ask", "close_bid", "entry_fee", "close_fee")
    if any(row.get(field) is None for field in fields) or not row.get("direction"):
        return None
    entry, close, entry_fee, close_fee = (probability(row[field]) for field in fields)
    return close - entry - entry_fee - close_fee


def compare(rows):
    outcomes, moves = [], []
    sample_kinds = {row["sample_kind"] for row in rows}
    if len(sample_kinds) != 1:
        raise ValueError(
            "Separate descriptive and preregistered cohorts before scoring"
        )
    for row in rows:
        if row.get("outcome") is not None and (
            type(row["outcome"]) is not int or row["outcome"] not in (0, 1)
        ):
            raise ValueError("Binary outcome must be zero or one")
        for field in ("model_probability", "market_probability"):
            if row.get(field) is not None:
                probability(row[field])
        if all(
            row.get(field) is not None
            for field in ("outcome", "model_probability", "market_probability")
        ):
            outcomes.append(row)
        move = price_move(row)
        if move is not None:
            moves.append(row | {"net_move": move})

    def mean_move(sample):
        return fmean(r["net_move"] for r in sample)

    joint = joint_coefficient(outcomes)
    mean = mean_move(moves) if moves else None
    joint_ci = week_interval(outcomes, joint_coefficient)
    move_ci = week_interval(moves, mean_move)
    brier = {
        predictor: fmean((r[predictor] - r["outcome"]) ** 2 for r in outcomes)
        if outcomes
        else None
        for predictor in ("model_probability", "market_probability")
    }
    brier["model_minus_market"] = (
        brier["model_probability"] - brier["market_probability"] if outcomes else None
    )

    def positive(interval):
        return interval is not None and interval[0] > 0

    return {
        "fixtures": len(rows),
        "outcome_pairs": len(outcomes),
        "price_pairs": len(moves),
        "brier": brier,
        "joint_model_coefficient": joint,
        "joint_uncertainty": joint_ci,
        "sample_kind": next(iter(sample_kinds)),
        "price_pairs_with_raw_books": sum(
            row.get("raw_book_verified") is True for row in moves
        ),
        "price_direction_counts": dict(
            sorted(Counter(row["direction"] for row in moves).items())
        ),
        "net_price_move_per_share": mean,
        "price_uncertainty": move_ci,
        "meets_two_registered_metrics": (
            min(len(outcomes), len(moves)) >= MIN_FIXTURES
            and joint is not None
            and positive(joint_ci["interval_95"])
            and mean is not None
            and mean > 0
            and positive(move_ci["interval_95"])
        ),
    }


def report(document):
    if document.get("schema") == "sports-forward-midpoints-v1":
        from tools.analysis.sports_midpoint_scores import report as midpoint_report

        return midpoint_report(document)
    cohorts = defaultdict(dict)
    for row in document["rows"]:
        key = tuple(row[field] for field in ("league", "market", "model"))
        game = row["fixture_id"]
        if not game or game in cohorts[key]:
            raise ValueError("Missing or duplicate fixture within an OPT-4 cohort")
        fixture_week(row)
        cohorts[key][game] = row
    return {
        "minimum_independent_fixtures_for_each_metric": MIN_FIXTURES,
        "week_bootstrap_draws": BOOTSTRAP_DRAWS,
        "seed": SEED,
        "cohorts": [
            {
                "league": key[0],
                "market": key[1],
                "model": key[2],
                **compare(list(rows.values())),
            }
            for key, rows in sorted(cohorts.items())
        ],
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("input", type=Path)
    args = parser.parse_args()
    print(
        json.dumps(
            report(json.loads(args.input.read_bytes())),
            indent=2,
            sort_keys=True,
            allow_nan=False,
        )
    )


if __name__ == "__main__":
    main()
