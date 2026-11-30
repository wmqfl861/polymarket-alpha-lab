#!/usr/bin/env python3
"""Descriptive only: the size and spread of the quantity the registered forward comparison
(line-up scenario against team baseline, three-way Brier) will measure, taken from the football
pilot evidence that main already publishes. Reads one git object; executes nothing from the
repository.

Usage: python3 -I forward_gain_magnitude.py <repo_dir> <commit>

These fixtures were all scored before the registration and are excluded from the registered
comparison. The figures only show the order of magnitude: what difference 300 fixtures could
tell apart, and how it compares with the distance between the model and the market.
"""
import gzip
import json
import math
import statistics
import subprocess
import sys

repo, commit = sys.argv[1], sys.argv[2]
PATH = "docs/paper-sim/research/news-iteration-20261130/pilot/football/evidence.json.gz"
raw = subprocess.run(["git", "-C", repo, "show", f"{commit}:{PATH}"], capture_output=True, check=True).stdout
observations = json.loads(gzip.decompress(raw))["observations"]


def brier(vector, index):
    return sum((p - (1.0 if i == index else 0.0)) ** 2 for i, p in enumerate(vector))


rows = []
for o in observations:
    if o["slot"] != "forward" or not o.get("outcome") or not o.get("baseline") or not o.get("context") or not o.get("market"):
        continue
    index = ("home", "draw", "away").index(o["outcome"]["label"])
    base = brier([o["baseline"][k] for k in ("home_win", "draw", "away_win")], index)
    lineup = brier([o["context"][k] for k in ("home_win", "draw", "away_win")], index)
    market = brier([o["market"][k] for k in ("home", "draw", "away")], index)
    rows.append((base, lineup, market))
n = len(rows)
gains = [b - l for b, l, _ in rows]
mean_base, mean_lineup, mean_market = (statistics.fmean(r[i] for r in rows) for i in range(3))
sd = statistics.stdev(gains)
print(f"forward observations with a result, both forecasts and a market price: {n}")
print(f"mean three-way Brier: team baseline {mean_base:.5f}, line-up scenario {mean_lineup:.5f}, market {mean_market:.5f}")
print(f"per-fixture gain (baseline minus line-up scenario): mean {statistics.fmean(gains):.5f}, standard deviation {sd:.5f},"
      f" standard error {sd / math.sqrt(n):.5f}; positive in {sum(g > 0 for g in gains)} of {n}")
print(f"baseline minus market: {mean_base - mean_market:.5f}; the mean gain is {100 * statistics.fmean(gains) / (mean_base - mean_market):.1f}% of that distance")
print(f"with this spread, 1.96 standard errors at 300 independent fixtures would be {1.96 * sd / math.sqrt(300):.5f}"
      f" (the registered interval resamples whole weeks and is usually wider)")
