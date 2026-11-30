#!/usr/bin/env python3
"""Auditor's independent recomputation of the OPT-5 replay comparison.

Input: docs/paper-sim/research/phase-zero-20261128/opt5/predictions.json.gz
(first argument). An optional second argument is the published
comparison.json: every number recomputed here is then compared with it. Shares no code with the repository. Recomputes,
on the published per-fixture probabilities: three-way Brier of Bet365, the old
model and the candidate; the two gaps and the relative reduction; per-class
calibration slopes; and the per-class joint logistic regression of the outcome
on logit(Bet365) and logit(model). Standard library only.
"""
import gzip
import json
import math
import sys
from collections import defaultdict


def logit(p):
    return math.log(p / (1 - p))


def fit(xs, ys):
    """Unpenalised logistic regression by Newton steps; xs rows include the constant."""
    k = len(xs[0])
    beta = [0.0] * k
    for _ in range(100):
        grad = [0.0] * k
        hess = [[0.0] * k for _ in range(k)]
        for x, y in zip(xs, ys):
            z = sum(a * b for a, b in zip(x, beta))
            p = 1 / (1 + math.exp(-max(-35, min(35, z))))
            for i in range(k):
                grad[i] += x[i] * (y - p)
                for j in range(k):
                    hess[i][j] += x[i] * x[j] * p * (1 - p)
        # solve hess * step = grad by Gauss-Jordan elimination
        a = [row[:] + [g] for row, g in zip(hess, grad)]
        for c in range(k):
            piv = max(range(c, k), key=lambda r: abs(a[r][c]))
            a[c], a[piv] = a[piv], a[c]
            for r in range(k):
                if r != c:
                    f = a[r][c] / a[c][c]
                    a[r] = [u - f * v for u, v in zip(a[r], a[c])]
        step = [a[i][k] / a[i][i] for i in range(k)]
        beta = [b + s for b, s in zip(beta, step)]
        if max(abs(s) for s in step) < 1e-10:
            break
    return beta


def brier(rows, name):
    return sum(sum((p - (i == r["result"])) ** 2 for i, p in enumerate(r[name])) for r in rows) / len(rows)


def report(label, rows):
    b = {name: brier(rows, name) for name in ("bet365", "old", "candidate")}
    old_gap, new_gap = b["old"] - b["bet365"], b["candidate"] - b["bet365"]
    print(f"{label}: fixtures={len(rows)} brier bet365={b['bet365']:.5f} old={b['old']:.5f} candidate={b['candidate']:.5f} "
          f"old_gap={old_gap:.5f} candidate_gap={new_gap:.5f} reduction={(1 - new_gap / old_gap) * 100:.2f}%")
    return b


def main(path, published=None):
    rows = json.loads(gzip.open(path, "rb").read())
    by = defaultdict(list)
    for r in rows:
        by[r["league"]].append(r)
    pairs = []  # (recomputed, published) once the published file is read
    doc = json.load(open(published, encoding="utf-8")) if published else None
    pooled = report("all five leagues", rows)
    per_league = {league: report(league, by[league]) for league in sorted(by)}
    if doc:
        for name in ("bet365", "old", "candidate"):
            pairs.append((pooled[name], doc["all_leagues"]["scores"][name]["brier"]))
            for league, b in per_league.items():
                pairs.append((b[name], doc["individual_leagues"][league]["scores"][name]["brier"]))
        pairs.append((1 - (pooled["candidate"] - pooled["bet365"]) / (pooled["old"] - pooled["bet365"]), doc["all_leagues"]["relative_gap_reduction"]))
        pairs.append((len(rows), doc["all_leagues"]["common_fixtures"]))
    for name in ("bet365", "old", "candidate"):
        slopes = []
        for c in range(3):
            xs = [(1.0, logit(r[name][c])) for r in rows]
            ys = [int(r["result"] == c) for r in rows]
            slopes.append(fit(xs, ys)[1])
        print(f"calibration slope home/draw/away, {name}: " + " ".join(f"{s:.3f}" for s in slopes))
        if doc:
            pairs.extend(zip(slopes, (x["slope"] for x in doc["all_leagues"]["scores"][name]["calibration_by_home_draw_away"])))
    for name in ("old", "candidate"):
        coefs = []
        for c in range(3):
            xs = [(1.0, logit(r["bet365"][c]), logit(r[name][c])) for r in rows]
            ys = [int(r["result"] == c) for r in rows]
            coefs.append(fit(xs, ys))
        print(f"joint regression, model coefficient given Bet365, home/draw/away, {name}: "
              + " ".join(f"{b[2]:+.3f}" for b in coefs)
              + " | Bet365 coefficient: " + " ".join(f"{b[1]:+.3f}" for b in coefs))
        if doc:
            pairs.extend(zip((b[2] for b in coefs), doc["all_leagues"]["scores"][name]["model_coefficient_given_bet365_by_home_draw_away"]))
    if doc:
        print(f"compared with the published comparison.json: {len(pairs)} numbers, largest absolute difference {max(abs(a - b) for a, b in pairs):.1e}")


if __name__ == "__main__":
    main(*sys.argv[1:3])
