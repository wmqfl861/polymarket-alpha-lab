#!/usr/bin/env python3
"""Descriptive diagnostics on the published English Premier League replay, for the optimisation report.

Reads one git object (the per-fixture predictions); executes nothing from the repository;
standard library only. Nothing here is a registered study: the replay's own registration
covers Brier and log-loss comparisons only. These tables ask the questions an entry rule
depends on, and are exploratory.

Usage: python3 -I epl_strategy_diagnostics.py <repo_dir> <commit>

The "price" used throughout is the publisher's average closing odds, normalised to sum to one.
It is not a Polymarket price, it is later than the model's cut-off (60 minutes before kick-off),
and it carries no spread or fee. It is the reference the replay itself uses.
"""
import gzip
import json
import math
import random
import subprocess
import sys
from collections import defaultdict
from datetime import datetime, timedelta

repo, commit = sys.argv[1], sys.argv[2]
PATH = "docs/paper-sim/research/epl-history-20261201/predictions.json.gz"
raw = subprocess.run(["git", "-C", repo, "show", f"{commit}:{PATH}"], capture_output=True, check=True).stdout
cases = sorted(json.loads(gzip.decompress(raw)), key=lambda g: (g["kickoff"], g["home"], g["away"]))
SEASONS = ("2324", "2425", "2526")
FEE_RATE, HALF_SPREAD = 0.05, 0.005     # sports taker fee rate in the repository's gates module; half a one-cent spread


def outcome(game, market):
    h, a = game["score"]
    if market == "over_2_5":
        return 0 if h + a >= 3 else 1
    return 0 if h > a else 1 if h == a else 2


def week(game):
    return datetime.fromisoformat(game["kickoff"]).isocalendar()[:2]


def brier(p, k):
    if len(p) == 2:
        return (p[0] - (1.0 if k == 0 else 0.0)) ** 2
    return sum((v - (1.0 if i == k else 0.0)) ** 2 for i, v in enumerate(p))


def quantile(values, fraction):
    index = fraction * (len(values) - 1)
    lo = math.floor(index)
    return values[lo] + (values[math.ceil(index)] - values[lo]) * (index - lo)


RNG = random.Random(13)
WEEKS = sorted({week(g) for g in cases})
RESAMPLES = [RNG.choices(range(len(WEEKS)), k=len(WEEKS)) for _ in range(4000)]
WEEK_INDEX = {w: i for i, w in enumerate(WEEKS)}


def ratio_interval(items):
    """Mean of numerator over denominator with a UTC-week block bootstrap (4,000 draws, own seed)."""
    num, den = [0.0] * len(WEEKS), [0.0] * len(WEEKS)
    for w, a, b in items:
        num[WEEK_INDEX[w]] += a
        den[WEEK_INDEX[w]] += b
    if not sum(den):
        return None, (None, None)
    draws = []
    for sample in RESAMPLES:
        d = sum(den[i] for i in sample)
        if d:
            draws.append(sum(num[i] for i in sample) / d)
    draws.sort()
    return sum(num) / sum(den), (quantile(draws, 0.025), quantile(draws, 0.975))


def logit(p):
    p = min(max(p, 1e-9), 1 - 1e-9)
    return math.log(p / (1 - p))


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


def conditional_logit(rows, weights=None):
    """P(k) proportional to exp(sum_j beta_j * x[k][j]); rows are (features per outcome, observed index)."""
    width = len(rows[0][0][0])
    beta = [1.0] + [0.0] * (width - 1)
    weights = weights or [1.0] * len(rows)
    for _ in range(40):
        grad = [0.0] * width
        hess = [[0.0] * width for _ in range(width)]
        for (features, k), wt in zip(rows, weights):
            if not wt:
                continue
            scores = [sum(b * x for b, x in zip(beta, f)) for f in features]
            top = max(scores)
            expo = [math.exp(s - top) for s in scores]
            z = sum(expo)
            p = [e / z for e in expo]
            mean = [sum(p[i] * features[i][j] for i in range(len(features))) for j in range(width)]
            for j in range(width):
                grad[j] += wt * (features[k][j] - mean[j])
                for l in range(width):
                    hess[j][l] += wt * (sum(p[i] * features[i][j] * features[i][l] for i in range(len(features)))
                                        - mean[j] * mean[l])
        step = solve(hess, grad)
        beta = [b + s for b, s in zip(beta, step)]
        if max(abs(s) for s in step) < 1e-10:
            break
    return beta


def clustered(rows_by_week, fitter, draws=400):
    order = sorted(rows_by_week)
    point = fitter([r for w in order for r in rows_by_week[w]])
    rng = random.Random(17)
    samples = []
    for _ in range(draws):
        pick = rng.choices(order, k=len(order))
        samples.append(fitter([r for w in pick for r in rows_by_week[w]]))
    out = []
    for j, value in enumerate(point):
        column = sorted(s[j] for s in samples)
        out.append((value, quantile(column, 0.025), quantile(column, 0.975)))
    return out


def fmt(triple):
    return f"{triple[0]:+.3f} [{triple[1]:+.3f}, {triple[2]:+.3f}]"


print(f"fixtures: {len(cases)}; UTC kick-off weeks: {len(WEEKS)}")

print("\n== 1. average probability against observed frequency, by direction")
for market, names in (("over_2_5", ("over", "under")), ("winner", ("home", "draw", "away"))):
    for i, name in enumerate(names):
        obs = sum(outcome(g, market) == i for g in cases) / len(cases)
        print(f"  {market} {name}: observed {obs:.4f}; team model {sum(g['team'][market][i] for g in cases) / len(cases):.4f};"
              f" league baseline {sum(g['league'][market][i] for g in cases) / len(cases):.4f};"
              f" closing {sum(g['close'][market][i] for g in cases) / len(cases):.4f}")
print("  over 2.5 by season (observed; team model; closing):")
for season in SEASONS:
    games = [g for g in cases if g["season"] == season]
    print(f"    {season}: {sum(outcome(g, 'over_2_5') == 0 for g in games) / len(games):.4f};"
          f" {sum(g['team']['over_2_5'][0] for g in games) / len(games):.4f};"
          f" {sum(g['close']['over_2_5'][0] for g in games) / len(games):.4f}")

print("\n== 2. calibration slope: outcome regressed on the log-probabilities of one source (1 means neither over- nor under-confident)")
for market in ("over_2_5", "winner"):
    for name in ("team", "close"):
        grouped = defaultdict(list)
        for g in cases:
            grouped[week(g)].append(([[math.log(p)] for p in g[name][market]], outcome(g, market)))
        print(f"  {market}, {name}: slope {fmt(clustered(grouped, conditional_logit)[0])}")

print("\n== 3. joint test: outcome on closing and team model together (coefficient of the model given the closing price)")
for market in ("over_2_5", "winner"):
    grouped = defaultdict(list)
    for g in cases:
        grouped[week(g)].append(([[math.log(c), math.log(t)] for c, t in zip(g["close"][market], g["team"][market])],
                                 outcome(g, market)))
    close_c, team_c = clustered(grouped, conditional_logit)
    print(f"  {market}: closing {fmt(close_c)}; team model {fmt(team_c)}")

print("\n== 4. model against closing by size of disagreement (largest absolute difference among the directions)")
for market in ("over_2_5", "winner"):
    for lo, hi in ((0, 0.02), (0.02, 0.05), (0.05, 0.10), (0.10, 1.0)):
        rows = [g for g in cases if lo <= max(abs(a - b) for a, b in zip(g["team"][market], g["close"][market])) < hi]
        if not rows:
            continue
        mean, ci = ratio_interval([(week(g), brier(g["team"][market], outcome(g, market))
                                    - brier(g["close"][market], outcome(g, market)), 1.0) for g in rows])
        print(f"  {market}, disagreement {100 * lo:.0f} to {100 * hi:.0f} points: {len(rows)} fixtures ({100 * len(rows) / len(cases):.1f}%);"
              f" Brier team minus closing {mean:+.5f} [{ci[0]:+.5f}, {ci[1]:+.5f}]")

print("\n== 5. what the entry rule would have bought: every direction where the model exceeds the price by a threshold")
print("   (per share: claimed edge = model minus price; realised = outcome minus price; price = normalised closing probability)")
for market in ("over_2_5", "winner"):
    for threshold in (0.03, 0.05, 0.08):
        bets = []
        for g in cases:
            k = outcome(g, market)
            for i, (m, c) in enumerate(zip(g["team"][market], g["close"][market])):
                if m - c >= threshold and 0.10 <= c <= 0.92:
                    bets.append((week(g), m - c, (1.0 if i == k else 0.0) - c, c))
        claimed = sum(b[1] for b in bets) / len(bets)
        realised, ci = ratio_interval([(w, r, 1.0) for w, _, r, _ in bets])
        stake_return, ci2 = ratio_interval([(w, r, c) for w, _, r, c in bets])
        print(f"  {market}, threshold {100 * threshold:.0f} points: {len(bets)} bets; claimed {100 * claimed:+.2f} cents;"
              f" realised {100 * realised:+.2f} cents [{100 * ci[0]:+.2f}, {100 * ci[1]:+.2f}];"
              f" return on stake {100 * stake_return:+.2f}% [{100 * ci2[0]:+.2f}%, {100 * ci2[1]:+.2f}%]")
print("   the frozen gate, transcribed: net edge = model - entry - fee >= 5 cents, entry = price + half a cent, fee = 0.05 * entry * (1 - entry), entry within 0.10..0.92")
for market in ("over_2_5", "winner"):
    bets = []
    for g in cases:
        k = outcome(g, market)
        for i, (m, c) in enumerate(zip(g["team"][market], g["close"][market])):
            entry = c + HALF_SPREAD
            fee = FEE_RATE * entry * (1 - entry)
            if 0.10 <= entry <= 0.92 and m - entry - fee >= 0.05:
                bets.append((week(g), m - entry - fee, (1.0 if i == k else 0.0) - entry - fee, entry))
    claimed = sum(b[1] for b in bets) / len(bets)
    realised, ci = ratio_interval([(w, r, 1.0) for w, _, r, _ in bets])
    stake_return, ci2 = ratio_interval([(w, r, c) for w, _, r, c in bets])
    by_season = {s: sum(1 for g in cases if g["season"] == s for i, (m, c) in enumerate(zip(g["team"][market], g["close"][market]))
                        if 0.10 <= c + HALF_SPREAD <= 0.92 and m - (c + HALF_SPREAD) - FEE_RATE * (c + HALF_SPREAD) * (1 - c - HALF_SPREAD) >= 0.05)
                 for s in SEASONS}
    print(f"  {market}: {len(bets)} bets {by_season}; claimed net {100 * claimed:+.2f} cents; realised net {100 * realised:+.2f} cents"
          f" [{100 * ci[0]:+.2f}, {100 * ci[1]:+.2f}]; return on stake {100 * stake_return:+.2f}% [{100 * ci2[0]:+.2f}%, {100 * ci2[1]:+.2f}%]")

print("\n== 6. linear blend of model and closing: weight chosen on 2023/24 and 2024/25, applied to 2025/26")
for market in ("over_2_5", "winner"):
    train = [g for g in cases if g["season"] != "2526"]
    test = [g for g in cases if g["season"] == "2526"]

    def loss(games, w):
        return -sum(math.log(w * g["team"][market][outcome(g, market)] + (1 - w) * g["close"][market][outcome(g, market)])
                    for g in games) / len(games)

    best = min((loss(train, w / 100), w / 100) for w in range(0, 101))[1]

    def mean_brier(games, w):
        return sum(brier([w * t + (1 - w) * c for t, c in zip(g["team"][market], g["close"][market])], outcome(g, market))
                   for g in games) / len(games)

    print(f"  {market}: weight on the model minimising log loss in the first two seasons: {best:.2f};"
          f" 2025/26 Brier closing {mean_brier(test, 0):.5f}, blend {mean_brier(test, best):.5f}, model {mean_brier(test, 1):.5f}")

print("\n== 7. where the distance to the closing price sits (Brier team minus closing)")
previous = {}
for prior, season in (("2324", "2425"), ("2425", "2526")):
    teams_before = {g["home"] for g in cases if g["season"] == prior}
    previous[season] = {g["home"] for g in cases if g["season"] == season} - teams_before
print(f"  clubs absent from the previous season in the file: {dict((s, sorted(t)) for s, t in previous.items())}")
for market in ("over_2_5", "winner"):
    for label, test in (("involves a club new to the division", lambda g: g["home"] in previous[g["season"]] or g["away"] in previous[g["season"]]),
                        ("no new club", lambda g: not (g["home"] in previous[g["season"]] or g["away"] in previous[g["season"]]))):
        rows = [g for g in cases if g["season"] in previous and test(g)]
        mean, ci = ratio_interval([(week(g), brier(g["team"][market], outcome(g, market))
                                    - brier(g["close"][market], outcome(g, market)), 1.0) for g in rows])
        print(f"  {market}, 2024/25 and 2025/26, {label}: {len(rows)} fixtures; {mean:+.5f} [{ci[0]:+.5f}, {ci[1]:+.5f}]")
    for label, lo, hi in (("first 100 fixtures of a season", 0, 100), ("fixtures 101 to 380", 100, 380)):
        rows = []
        for season in SEASONS:
            rows += [g for g in cases if g["season"] == season][lo:hi]
        mean, ci = ratio_interval([(week(g), brier(g["team"][market], outcome(g, market))
                                    - brier(g["close"][market], outcome(g, market)), 1.0) for g in rows])
        print(f"  {market}, {label}: {len(rows)} fixtures; {mean:+.5f} [{ci[0]:+.5f}, {ci[1]:+.5f}]")

print("\n== 8. totals: a causal league-level correction (shift the model's over probability by the recent gap between")
print("   observed overs and the model's own average, using only fixtures that kicked off at least 49 hours earlier)")
for window in (50, 100, 200):
    total_plain = total_shift = 0.0
    used = 0
    for index, g in enumerate(cases):
        limit = (datetime.fromisoformat(g["kickoff"]) - timedelta(hours=49)).isoformat()
        past = [h for h in cases[:index] if h["kickoff"] <= limit][-window:]
        if len(past) < window:
            continue
        gap = sum((1.0 if outcome(h, "over_2_5") == 0 else 0.0) - h["team"]["over_2_5"][0] for h in past) / len(past)
        p = g["team"]["over_2_5"][0]
        shifted = min(max(p + gap, 0.02), 0.98)
        k = outcome(g, "over_2_5")
        total_plain += brier([p, 1 - p], k)
        total_shift += brier([shifted, 1 - shifted], k)
        used += 1
    close = sum(brier(g["close"]["over_2_5"], outcome(g, "over_2_5")) for g in cases[-used:]) / used
    print(f"  window {window} fixtures: scored {used}; Brier team {total_plain / used:.5f}, with the shift {total_shift / used:.5f};"
          f" closing on the last {used} fixtures {close:.5f}")

print("\n== 9. log-loss difference, team model minus closing (the registered promotion rule D asks for an upper end of at most +0.010")
print("   against Polymarket's own prices on scanned markets; closing bookmaker odds are used here because that is what the file has)")
for market in ("over_2_5", "winner"):
    for label, games in (("all three seasons", cases),) + tuple((s, [g for g in cases if g["season"] == s]) for s in SEASONS):
        mean, ci = ratio_interval([(week(g), -math.log(g["team"][market][outcome(g, market)])
                                    + math.log(g["close"][market][outcome(g, market)]), 1.0) for g in games])
        print(f"  {market}, {label}: {len(games)} fixtures; {mean:+.5f} [{ci[0]:+.5f}, {ci[1]:+.5f}]")

print("\n== 10. how much data resolves a difference of this kind (half-width of a 95% interval shrinks with the square root of the count)")
for market in ("over_2_5", "winner"):
    for metric, fn in (("Brier", lambda g, m: brier(g["team"][m], outcome(g, m)) - brier(g["close"][m], outcome(g, m))),
                       ("log loss", lambda g, m: -math.log(g["team"][m][outcome(g, m)]) + math.log(g["close"][m][outcome(g, m)]))):
        mean, ci = ratio_interval([(week(g), fn(g, market), 1.0) for g in cases])
        half = (ci[1] - ci[0]) / 2
        print(f"  {market}, {metric}: half-width on {len(cases)} fixtures {half:.5f};"
              f" on 59 fixtures about {half * math.sqrt(len(cases) / 59):.4f}; on 380 about {half * math.sqrt(len(cases) / 380):.4f};"
              f" fixtures needed for a half-width of 0.005: about {round(len(cases) * (half / 0.005) ** 2)}")

print("\n== 11. the entry rule's bets by the price of the direction bought (frozen gate transcription, both markets together)")
rows = []
for market in ("over_2_5", "winner"):
    for g in cases:
        k = outcome(g, market)
        for i, (m, c) in enumerate(zip(g["team"][market], g["close"][market])):
            entry = c + HALF_SPREAD
            fee = FEE_RATE * entry * (1 - entry)
            if 0.10 <= entry <= 0.92 and m - entry - fee >= 0.05:
                rows.append((week(g), entry, (1.0 if i == k else 0.0) - entry - fee, m - entry - fee))
for lo, hi in ((0.10, 0.30), (0.30, 0.45), (0.45, 0.55), (0.55, 0.92)):
    part = [r for r in rows if lo <= r[1] < hi]
    if part:
        realised, ci = ratio_interval([(w, r, 1.0) for w, _, r, _ in part])
        print(f"  entry {lo:.2f} to {hi:.2f}: {len(part)} bets; claimed net {100 * sum(r[3] for r in part) / len(part):+.2f} cents;"
              f" realised net {100 * realised:+.2f} cents [{100 * ci[0]:+.2f}, {100 * ci[1]:+.2f}]")

print("\n== 12. the same transcription with the gate's coin-flip haircut (net edge halved when the model's probability for the")
print("   direction bought lies within 0.45..0.55, applied after the fee and before the 5-cent bar)")
for market in ("over_2_5", "winner"):
    bets = []
    for g in cases:
        k = outcome(g, market)
        for i, (m, c) in enumerate(zip(g["team"][market], g["close"][market])):
            entry = c + HALF_SPREAD
            fee = FEE_RATE * entry * (1 - entry)
            net = m - entry - fee
            barred = net * (0.5 if 0.45 <= m <= 0.55 else 1.0)
            if 0.10 <= entry <= 0.92 and barred >= 0.05:
                bets.append((week(g), net, (1.0 if i == k else 0.0) - entry - fee, entry))
    realised, ci = ratio_interval([(w, r, 1.0) for w, _, r, _ in bets])
    stake_return, ci2 = ratio_interval([(w, r, c) for w, _, r, c in bets])
    print(f"  {market}: {len(bets)} bets; claimed net {100 * sum(b[1] for b in bets) / len(bets):+.2f} cents;"
          f" realised net {100 * realised:+.2f} cents [{100 * ci[0]:+.2f}, {100 * ci[1]:+.2f}];"
          f" return on stake {100 * stake_return:+.2f}% [{100 * ci2[0]:+.2f}%, {100 * ci2[1]:+.2f}%]")

print("\n== 13. the mirror image: buying the direction the model likes LEAST by the same margin (price minus model at least 5 cents")
print("   after the same half-cent and fee). Not a strategy proposal: it shows whether the disagreement carries information either way.")
for market in ("over_2_5", "winner"):
    bets = []
    for g in cases:
        k = outcome(g, market)
        for i, (m, c) in enumerate(zip(g["team"][market], g["close"][market])):
            entry = c + HALF_SPREAD
            fee = FEE_RATE * entry * (1 - entry)
            if 0.10 <= entry <= 0.92 and c - m >= 0.05:
                bets.append((week(g), (1.0 if i == k else 0.0) - entry - fee, entry))
    realised, ci = ratio_interval([(w, r, 1.0) for w, r, _ in bets])
    print(f"  {market}: {len(bets)} bets; realised net {100 * realised:+.2f} cents [{100 * ci[0]:+.2f}, {100 * ci[1]:+.2f}]")
