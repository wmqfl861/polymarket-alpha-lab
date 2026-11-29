#!/usr/bin/env python3
"""Auditor's own recomputation of the two closing benchmarks on the five-league replay.

Inputs (both published in the repository, nothing is fetched, nothing is written):
  1. docs/paper-sim/research/sports-historical-20261128/new-five-fixtures.json.gz
     per fixture: frozen-model probabilities, proportionally normalised average closing
     probabilities, final score;
  2. docs/paper-sim/research/phase-zero-20261128/closing-odds.json.gz
     per fixture: the decimal odds the publisher labels as Pinnacle closing.

The program shares no code with tools/analysis/sports_market_benchmarks.py.  It removes the
margin from the single-book odds with the power method (find k with sum((1/odds)^k) = 1),
then on the fixtures where the model, the average close and the single book are all present
it reports Brier scores, calibration slopes, and the coefficient of the model in a logistic
regression of the outcome on both the single-book probability and the model probability.

Usage: python3 -I independent_benchmark_check.py <new-five-fixtures.json.gz> <closing-odds.json.gz>
Python 3.10+ standard library only; the bootstrap seed is fixed.
"""
from __future__ import annotations

import gzip
import json
import sys
from collections import defaultdict
from datetime import datetime
from math import exp, log, sqrt
from random import Random
from statistics import fmean

EPS = 1e-9


def logit(p):
    p = min(max(p, EPS), 1 - EPS)
    return log(p / (1 - p))


def solve(a, b):
    n = len(b)
    m = [row[:] + [b[i]] for i, row in enumerate(a)]
    for c in range(n):
        piv = max(range(c, n), key=lambda r: abs(m[r][c]))
        m[c], m[piv] = m[piv], m[c]
        for r in range(n):
            if r != c:
                f = m[r][c] / m[c][c]
                for k in range(c, n + 1):
                    m[r][k] -= f * m[c][k]
    return [m[i][n] / m[i][i] for i in range(n)]


def logistic(xs, ys):
    k = len(xs[0]) + 1
    beta = [0.0] * k
    hess = [[0.0] * k for _ in range(k)]
    for _ in range(60):
        grad = [0.0] * k
        hess = [[0.0] * k for _ in range(k)]
        for x, y in zip(xs, ys):
            row = [1.0] + list(x)
            z = sum(b * v for b, v in zip(beta, row))
            p = 1 / (1 + exp(-max(min(z, 35), -35)))
            w = p * (1 - p)
            for i in range(k):
                grad[i] += (y - p) * row[i]
                for j in range(k):
                    hess[i][j] += w * row[i] * row[j]
        step = solve(hess, grad)
        beta = [b + s for b, s in zip(beta, step)]
        if max(abs(s) for s in step) < 1e-10:
            break
    cov = [solve(hess, [1.0 if i == j else 0.0 for i in range(k)]) for j in range(k)]
    return beta, [sqrt(max(cov[i][i], 0.0)) for i in range(k)]


def power_probabilities(odds):
    inverse = [1 / o for o in odds]
    low, high = 0.5, 3.0
    for _ in range(200):
        mid = (low + high) / 2
        if sum(q ** mid for q in inverse) > 1:
            low = mid
        else:
            high = mid
    k = (low + high) / 2
    return [q ** k for q in inverse]


def slope(probabilities, outcomes):
    beta, se = logistic([[logit(p)] for p in probabilities], outcomes)
    return beta[1], se[1]


def bootstrap(rows, statistic, draws=400, seed=20261130):
    blocks = defaultdict(list)
    for row in rows:
        blocks[row["week"]].append(row)
    ordered = [blocks[w] for w in sorted(blocks)]
    rng = Random(seed)
    values = []
    for _ in range(draws):
        sample = [r for block in rng.choices(ordered, k=len(ordered)) for r in block]
        try:
            values.append(statistic(sample))
        except (ZeroDivisionError, OverflowError):
            continue
    values.sort()
    return values[int((len(values) - 1) * 0.025)], values[int((len(values) - 1) * 0.975)], len(values)


def main(fixtures_path, odds_path):
    with gzip.open(fixtures_path, "rt", encoding="utf-8") as handle:
        fixtures = json.load(handle)["reconstructed_rows"]
    with gzip.open(odds_path, "rt", encoding="utf-8") as handle:
        odds = {(r["league"], str(r["fixture_id"])): r["pinnacle_closing_decimal"]
                for r in json.load(handle)["rows"]}
    print(f"fixtures in the replay export: {len(fixtures)}; rows in the single-book extract: {len(odds)}")
    families = {"match_winner": ("home", "draw", "away"), "total_2_5": ("over", "under")}
    for family, sides in families.items():
        rows = []
        missing = 0
        for f in fixtures:
            model = f["probabilities"].get(family)
            average = f["archived_bookmaker_close"].get(family)
            if not model or not average:
                continue
            quote = (odds.get((f["league"], str(f["fixture_id"]))) or {}).get(family)
            if not quote or any(o is None or o <= 1 for o in quote):
                missing += 1
                continue
            home, away = f["score"]
            if family == "match_winner":
                truth = [int(home > away), int(home == away), int(home < away)]
            else:
                truth = [int(home + away > 2), int(home + away <= 2)]
            week = datetime.fromisoformat(f["kickoff"]).isocalendar()[:2]
            rows.append({"model": model, "average": average, "book": power_probabilities(quote),
                         "truth": truth, "week": week, "league": f["league"]})
        print(f"\n== {family}: model and average close on {len(rows) + missing} fixtures; "
              f"single-book close complete on {len(rows)}, missing on {missing}")

        def brier(key, sample=rows, family=family):
            if family == "match_winner":
                return fmean(sum((p - y) ** 2 for p, y in zip(r[key], r["truth"])) for r in sample)
            return fmean((r[key][0] - r["truth"][0]) ** 2 for r in sample)

        for key in ("model", "average", "book"):
            print(f"   Brier {key:8s} {brier(key):.5f}")
        print(f"   model - average {brier('model') - brier('average'):+.5f}; "
              f"model - single book {brier('model') - brier('book'):+.5f}")
        low, high, n = bootstrap(rows, lambda s: brier("model", s) - brier("book", s))
        print(f"   week-block 95% interval of model - single book: {low:+.5f} .. {high:+.5f} ({n} draws)")
        watched = range(len(sides)) if family == "match_winner" else (0,)
        for index in watched:
            y = [r["truth"][index] for r in rows]
            line = [f"   {sides[index]:5s} calibration slope"]
            for key in ("model", "average", "book"):
                value, error = slope([r[key][index] for r in rows], y)
                line.append(f"{key} {value:.3f} (se {error:.3f})")
            print("; ".join(line))
            beta, se = logistic([[logit(r["book"][index]), logit(r["model"][index])] for r in rows], y)

            def coefficient(sample, index=index):
                b, _ = logistic([[logit(r["book"][index]), logit(r["model"][index])] for r in sample],
                                [r["truth"][index] for r in sample])
                return b[2]

            low, high, n = bootstrap(rows, coefficient)
            print(f"   {sides[index]:5s} outcome ~ single book + model: book {beta[1]:.3f}, "
                  f"model {beta[2]:.3f} (se {se[2]:.3f}; week-block 95% {low:.3f} .. {high:.3f}, {n} draws)")


if __name__ == "__main__":
    if len(sys.argv) != 3:
        raise SystemExit(__doc__)
    main(sys.argv[1], sys.argv[2])
