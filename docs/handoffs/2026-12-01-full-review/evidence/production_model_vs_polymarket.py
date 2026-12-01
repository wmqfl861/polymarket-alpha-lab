#!/usr/bin/env python3
"""The production ten-variant soccer model against Polymarket's own prices, on the comparison the
repository published on 2026-11-19 (seven leagues, prices about 60 minutes before kick-off).

Part A re-derives the published per-league summary from the published per-fixture inputs, to show the
file is being read the same way. Parts B to E are the auditor's additions and are exploratory: pooled
differences, the coefficient of the model given the market, and what the frozen entry arithmetic selects.

Reads two git objects; executes nothing from the repository; standard library only.
Usage: python3 -I production_model_vs_polymarket.py <repo_dir> <commit>

Price basis: the file holds one price per contract from the public price-history endpoint (not an
executable ask). Entries below add half a cent and the sports fee. The price of "under" is taken as
one minus the price of "over". The file holds the model's median only, so the two variant-agreement
gates cannot be applied.
"""
import gzip
import json
import math
import random
import subprocess
import sys
from collections import defaultdict

repo, commit = sys.argv[1], sys.argv[2]
BASE = "docs/paper-sim/research/league-admission-20261119/europe-football/"


def blob(name):
    return subprocess.run(["git", "-C", repo, "show", f"{commit}:{BASE}{name}"], capture_output=True, check=True).stdout


fixtures = json.loads(gzip.decompress(blob("comparison-inputs.json.gz")))["fixtures"]
published = json.loads(blob("summary.json"))["leagues"]
MODELS = ("production10", "recalibrated")
FEE_RATE, HALF_SPREAD = 0.05, 0.005


def accepted(league, family):
    rows = []
    for row in fixtures:
        if row["league"] != league or row["timing"] != "eligible":
            continue
        legs = [row["markets"][s] for s in (("H", "D", "A") if family == "1X2" else ("O2.5",))]
        if any(x["status"] != "ok" for x in legs) or max(x["t"] for x in legs) - min(x["t"] for x in legs) > 300:
            continue
        h, a = row["score"]
        price = [x["p"] for x in legs]
        if family == "1X2":
            outcome = 0 if h > a else 1 if h == a else 2
            market = [p / sum(price) for p in price]
            model = {m: row["models"][m]["prob"] for m in MODELS}
            raw = {m: row["models"][m]["raw"] for m in MODELS}
        else:
            outcome = int(h + a < 3)
            market = [price[0], 1 - price[0]]
            price = market
            model = {m: [row["models"][m]["over"], 1 - row["models"][m]["over"]] for m in MODELS}
            raw = model
        rows.append({"block": row["block_id"], "outcome": outcome, "market": market, "price": price, "model": model, "raw": raw})
    return rows


def quantile(values, fraction):
    index = fraction * (len(values) - 1)
    lo = math.floor(index)
    return values[lo] + (values[math.ceil(index)] - values[lo]) * (index - lo)


def ratio_interval(items, draws=4000, seed=13):
    groups = defaultdict(lambda: [0.0, 0.0])
    for block, num, den in items:
        groups[block][0] += num
        groups[block][1] += den
    totals = list(groups.values())
    rng = random.Random(seed)
    reps = []
    for _ in range(draws):
        pick = rng.choices(totals, k=len(totals))
        den = sum(x[1] for x in pick)
        if den:
            reps.append(sum(x[0] for x in pick) / den)
    reps.sort()
    return sum(x[0] for x in totals) / sum(x[1] for x in totals), quantile(reps, 0.025), quantile(reps, 0.975)


def solve(matrix, vector):
    n = len(vector)
    m = [row[:] + [vector[i]] for i, row in enumerate(matrix)]
    for c in range(n):
        pivot = max(range(c, n), key=lambda r: abs(m[r][c]))
        m[c], m[pivot] = m[pivot], m[c]
        for r in range(n):
            if r != c:
                f = m[r][c] / m[c][c]
                m[r] = [x - f * y for x, y in zip(m[r], m[c])]
    return [m[i][n] / m[i][i] for i in range(n)]


def conditional_logit(rows):
    width = len(rows[0][0][0])
    beta = [1.0] + [0.0] * (width - 1)
    for _ in range(40):
        grad = [0.0] * width
        hess = [[0.0] * width for _ in range(width)]
        for features, k in rows:
            scores = [sum(b * x for b, x in zip(beta, f)) for f in features]
            top = max(scores)
            expo = [math.exp(s - top) for s in scores]
            p = [e / sum(expo) for e in expo]
            mean = [sum(p[i] * features[i][j] for i in range(len(features))) for j in range(width)]
            for j in range(width):
                grad[j] += features[k][j] - mean[j]
                for l in range(width):
                    hess[j][l] += sum(p[i] * features[i][j] * features[i][l] for i in range(len(features))) - mean[j] * mean[l]
        step = solve(hess, grad)
        beta = [b + s for b, s in zip(beta, step)]
        if max(abs(s) for s in step) < 1e-10:
            break
    return beta


def clustered(rows_by_block, draws=400, seed=17):
    order = sorted(rows_by_block)
    point = conditional_logit([r for b in order for r in rows_by_block[b]])
    rng = random.Random(seed)
    samples = []
    for _ in range(draws):
        pick = rng.choices(order, k=len(order))
        samples.append(conditional_logit([r for b in pick for r in rows_by_block[b]]))
    return [(v, quantile(sorted(s[j] for s in samples), 0.025), quantile(sorted(s[j] for s in samples), 0.975)) for j, v in enumerate(point)]


def fmt(t, scale=1.0, digits=3):
    return f"{scale * t[0]:+.{digits}f} [{scale * t[1]:+.{digits}f}, {scale * t[2]:+.{digits}f}]"


print("== A. the published per-league summary, re-derived from the published per-fixture inputs")
compared, worst = 0, 0.0
pooled = {"1X2": [], "O2.5": []}
for league, families in published.items():
    for family, pub in families.items():
        rows = accepted(league, family)
        pooled[family] += rows
        mine = {"market": sum(-math.log(r["market"][r["outcome"]]) for r in rows) / len(rows),
                **{m: sum(-math.log(r["model"][m][r["outcome"]]) for r in rows) / len(rows) for m in MODELS}}
        checks = [(len(rows), pub["n"]), (len({r["block"] for r in rows}), pub["blocks"])]
        checks += [(mine[k], pub["logloss"][k]) for k in mine]
        checks += [(mine[m] - mine["market"], pub["paired"][m + "_minus_market"]["delta"]) for m in MODELS]
        for a, b in checks:
            compared += 1
            worst = max(worst, abs(a - b))
print(f"  league-by-market cells: {sum(len(f) for f in published.values())}; numbers compared: {compared}; largest absolute difference {worst:.2g}")
cells = [(lg, fam, published[lg][fam]["paired"]["production10_minus_market"]["delta"]) for lg in published for fam in published[lg]]
print(f"  cells where the production model's log loss is worse than the market's: {sum(d > 0 for _, _, d in cells)} of {len(cells)};"
      f" better in: {', '.join(lg + ' ' + fam for lg, fam, d in cells if d <= 0)}")

print("\n== B. all seven leagues together (log loss; intervals resample whole league rounds, 4,000 draws)")
for family, rows in pooled.items():
    n, blocks = len(rows), len({r["block"] for r in rows})
    loss = {"market": [-math.log(r["market"][r["outcome"]]) for r in rows],
            **{m: [-math.log(r["model"][m][r["outcome"]]) for r in rows] for m in MODELS}}
    line = "; ".join(f"{k} {sum(v) / n:.4f}" for k, v in loss.items())
    print(f"  {family}: {n} fixtures in {blocks} league rounds; {line}")
    for m in MODELS:
        d = ratio_interval([(r["block"], loss[m][i] - loss["market"][i], 1.0) for i, r in enumerate(rows)])
        print(f"    {m} minus market: {fmt(d, digits=4)}")

print("\n== C. calibration of the market, and the coefficient of each model given the market (1 = trust fully, 0 = adds nothing)")
for family, rows in pooled.items():
    grouped = defaultdict(list)
    for r in rows:
        grouped[r["block"]].append(([[math.log(p)] for p in r["market"]], r["outcome"]))
    print(f"  {family}: market calibration slope {fmt(clustered(grouped)[0])}")
    for m in MODELS:
        grouped = defaultdict(list)
        for r in rows:
            grouped[r["block"]].append(([[math.log(q), math.log(min(max(p, 1e-6), 1 - 1e-6))] for q, p in zip(r["market"], r["model"][m])], r["outcome"]))
        market_c, model_c = clustered(grouped)
        print(f"    {m}: market {fmt(market_c)}; model {fmt(model_c)}")

print("\n== D. what the frozen entry arithmetic selects (per share, cents): net edge = model - entry - fee >= 5 cents,")
print("   entry = price + half a cent, fee = 0.05 * entry * (1 - entry), entry within 0.10..0.92; second line adds the coin-flip haircut")
for family, rows in pooled.items():
    for m in MODELS:
        for haircut in (False, True):
            bets = []
            for r in rows:
                for i, price in enumerate(r["price"]):
                    q = r["raw"][m][i]
                    entry = price + HALF_SPREAD
                    fee = FEE_RATE * entry * (1 - entry)
                    net = q - entry - fee
                    barred = net * (0.5 if haircut and 0.45 <= q <= 0.55 else 1.0)
                    if 0.10 <= entry <= 0.92 and barred >= 0.05:
                        bets.append((r["block"], net, (1.0 if i == r["outcome"] else 0.0) - entry - fee, entry))
            if not bets:
                print(f"  {family}, {m}{', with haircut' if haircut else ''}: 0 bets")
                continue
            realised = ratio_interval([(b, x, 1.0) for b, _, x, _ in bets])
            stake = ratio_interval([(b, x, e) for b, _, x, e in bets])
            print(f"  {family}, {m}{', with haircut' if haircut else ''}: {len(bets)} bets; claimed net {100 * sum(b[1] for b in bets) / len(bets):+.2f};"
                  f" realised net {fmt(realised, 100, 2)}; return on stake {fmt(stake, 100, 1)}%")

print("\n== E. the same selection without costs, by threshold (model minus price; realised = outcome minus price)")
for family, rows in pooled.items():
    for m in MODELS:
        parts = []
        for threshold in (0.03, 0.05, 0.08):
            bets = [(r["block"], r["raw"][m][i] - price, (1.0 if i == r["outcome"] else 0.0) - price)
                    for r in rows for i, price in enumerate(r["price"]) if r["raw"][m][i] - price >= threshold and 0.10 <= price <= 0.92]
            realised = ratio_interval([(b, x, 1.0) for b, _, x in bets])
            parts.append(f"{100 * threshold:.0f} points: {len(bets)} bets, claimed {100 * sum(b[1] for b in bets) / len(bets):+.1f}, realised {fmt(realised, 100, 1)}")
        print(f"  {family}, {m}: " + "; ".join(parts))
