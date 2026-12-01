#!/usr/bin/env python3
"""Independent check of the English Premier League historical replay published in main.

Reads git objects only; executes nothing from the repository; standard library only.

Usage: python3 -I independent_epl_replay_check.py <repo_dir> <commit>

A. Recomputes every score in the published results file from the published per-fixture
   predictions (Brier, log loss, paired differences, over rates) and compares number by number.
B. Recomputes the UTC-week block-bootstrap intervals with the registered scheme (ISO week of
   kick-off, ratio of resampled sums, 10,000 draws, seed 20261130), written here from the
   description, and compares them.
C. Rebuilds the 2025/26 forecasts from nothing but the scores in the predictions file (the two
   preceding seasons are in it as scored targets): time-weighted league rates, opponent-adjusted
   attack and defence with an 8-goal prior, independent Poisson grid 0..10 per side. Compares
   the 380 fixtures' probabilities with the published ones. The first two target seasons cannot
   be rebuilt this way because their warm-up seasons are not in the repository.
"""
import gzip
import hashlib
import json
import math
import random
import subprocess
import sys
from collections import defaultdict
from datetime import datetime, timedelta

repo, commit = sys.argv[1], sys.argv[2]
BASE = "docs/paper-sim/research/epl-history-20261201"


def show(path):
    return subprocess.run(["git", "-C", repo, "show", f"{commit}:{path}"], capture_output=True, check=True).stdout


raw = gzip.decompress(show(f"{BASE}/predictions.json.gz"))
published = json.loads(show(f"{BASE}/results.json"))
cases = json.loads(raw)
print(f"fixtures in the predictions file: {len(cases)}; uncompressed digest equals the one in the results file:"
      f" {hashlib.sha256(raw).hexdigest() == published['predictions_uncompressed_sha256']}")

MARKETS = {"over_2_5": 2, "winner": 3}


def outcome(game, market):
    h, a = game["score"]
    if market == "over_2_5":
        return 0 if h + a >= 3 else 1          # index 0 is "over"
    return 0 if h > a else 1 if h == a else 2


def brier(p, k):
    if len(p) == 2:
        return (p[0] - (1.0 if k == 0 else 0.0)) ** 2
    return sum((v - (1.0 if i == k else 0.0)) ** 2 for i, v in enumerate(p))


def week_of(game):
    return datetime.fromisoformat(game["kickoff"]).isocalendar()[:2]


def quantile(values, fraction):
    index = fraction * (len(values) - 1)
    lo = math.floor(index)
    return values[lo] + (values[math.ceil(index)] - values[lo]) * (index - lo)


_DRAWS = {}


def interval(items, draws=10000, seed=20261130):
    grouped = defaultdict(list)
    for week, value in items:
        grouped[week].append(value)
    totals = [(math.fsum(grouped[w]), len(grouped[w])) for w in sorted(grouped)]
    n = len(totals)
    if n not in _DRAWS:
        rng = random.Random(seed)
        _DRAWS[n] = [rng.choices(range(n), k=n) for _ in range(draws)]
    means = sorted(sum(totals[w][0] for w in sample) / sum(totals[w][1] for w in sample) for sample in _DRAWS[n])
    mean = math.fsum(s for s, _ in totals) / sum(c for _, c in totals)
    return mean, [quantile(means, 0.025), quantile(means, 0.975)], n


scopes = {season: [g for g in cases if g["season"] == season] for season in ("2324", "2425", "2526")}
scopes["all"] = cases

print("== A and B. published results recomputed from the per-fixture file")
pairs, interval_pairs = [], []
for scope, games in scopes.items():
    for market in MARKETS:
        pub = published["results"][scope][market]
        rows = []
        for g in games:
            k = outcome(g, market)
            rows.append((week_of(g), {name: (brier(g[name][market], k), -math.log(g[name][market][k]))
                                      for name in ("team", "league", "close") if g[name][market] is not None}))
        common = [(w, r) for w, r in rows if "close" in r]
        pairs += [(len(rows), pub["fixtures"]), (len(common), pub["market_paired"])]
        for name in ("team", "league"):
            pairs.append((math.fsum(r[name][0] for _, r in rows) / len(rows), pub["all"][name]["brier"]))
            pairs.append((math.fsum(r[name][1] for _, r in rows) / len(rows), pub["all"][name]["log_loss"]))
        for name in ("team", "league", "close"):
            pairs.append((math.fsum(r[name][0] for _, r in common) / len(common), pub["paired"][name]["brier"]))
            pairs.append((math.fsum(r[name][1] for _, r in common) / len(common), pub["paired"][name]["log_loss"]))
        for key, other, sample in (("team_minus_league", "league", rows), ("team_minus_close", "close", common)):
            mean, ci, weeks = interval([(w, r["team"][0] - r[other][0]) for w, r in sample])
            pairs += [(mean, pub[key]["mean"]), (weeks, pub[key]["weeks"])]
            interval_pairs += [(ci[0], pub[key]["interval_95"][0]), (ci[1], pub[key]["interval_95"][1])]
        if market == "over_2_5":
            for name in ("team", "league"):
                pairs.append((math.fsum(g[name][market][0] for g in games) / len(games), pub["all_over_rate"][name]))
            pairs.append((sum(sum(g["score"]) > 2.5 for g in games) / len(games), pub["all_over_rate"]["observed"]))
print(f"scores, counts and means compared with the published results: {len(pairs)} numbers,"
      f" largest absolute difference {max(abs(a - b) for a, b in pairs):.3g}")
print(f"bootstrap interval ends compared with the published results: {len(interval_pairs)} numbers,"
      f" largest absolute difference {max(abs(a - b) for a, b in interval_pairs):.3g}")
for market in MARKETS:
    pub = published["results"]["all"][market]
    print(f"  all seasons, {market}: Brier league {pub['paired']['league']['brier']:.5f}, team {pub['paired']['team']['brier']:.5f},"
          f" closing {pub['paired']['close']['brier']:.5f}; team minus closing {pub['team_minus_close']['mean']:+.5f}"
          f" [{pub['team_minus_close']['interval_95'][0]:+.5f}, {pub['team_minus_close']['interval_95'][1]:+.5f}]")

print("== C. the 2025/26 forecasts rebuilt from published scores only")
HALF_LIFE_DAYS, PRIOR, LAG = 365.0, 8.0, timedelta(hours=48)


def poisson(rate, k):
    return math.exp(-rate) * rate ** k / math.factorial(k)


def grid_probabilities(lh, la, top=10):
    cells = [[poisson(lh, i) * poisson(la, j) for j in range(top + 1)] for i in range(top + 1)]
    mass = sum(map(sum, cells))
    home = sum(cells[i][j] for i in range(top + 1) for j in range(top + 1) if i > j) / mass
    draw = sum(cells[i][i] for i in range(top + 1)) / mass
    over = sum(cells[i][j] for i in range(top + 1) for j in range(top + 1) if i + j >= 3) / mass
    return [over, 1 - over], [home, draw, 1 - home - draw]


def fit(history, cutoff):
    used, hg, ag, total = [], 0.0, 0.0, 0.0
    for game in history:
        age = (cutoff - datetime.fromisoformat(game["kickoff"])).total_seconds()
        if age < LAG.total_seconds():
            continue
        w = 2.0 ** (-age / (86400.0 * HALF_LIFE_DAYS))
        used.append((game["home"], game["away"], game["score"][0], game["score"][1], w))
        hg += w * game["score"][0]
        ag += w * game["score"][1]
        total += w
    home_rate, away_rate = hg / total, ag / total
    scored, conceded, faced = defaultdict(float), defaultdict(float), defaultdict(float)
    for home, away, hs, as_, w in used:
        scored[home] += w * hs
        scored[away] += w * as_
        conceded[away] += w * hs
        conceded[home] += w * as_
        faced[home, away] += w * home_rate       # expected goals for `home` against a neutral `away`
        faced[away, home] += w * away_rate
    teams = sorted(scored)
    attack = {t: 1.0 for t in teams}
    defence = {t: 1.0 for t in teams}
    for _ in range(500):
        denominator = {t: PRIOR for t in teams}
        for (team, opponent), expected in faced.items():
            denominator[team] += expected * defence[opponent]
        new_attack = {t: (scored[t] + PRIOR) / denominator[t] for t in teams}
        denominator = {t: PRIOR for t in teams}
        for (team, opponent), expected in faced.items():
            denominator[opponent] += expected * new_attack[team]
        new_defence = {t: (conceded[t] + PRIOR) / denominator[t] for t in teams}
        step = max(max(abs(new_attack[t] - attack[t]), abs(new_defence[t] - defence[t])) for t in teams)
        attack, defence = new_attack, new_defence
        if step < 1e-9:
            break
    return home_rate, away_rate, attack, defence, len(used)


target = sorted(scopes["2526"], key=lambda g: (g["kickoff"], g["home"], g["away"]))
history = sorted(scopes["2324"] + scopes["2425"] + scopes["2526"], key=lambda g: g["kickoff"])
differences, counts_equal, fits = [], 0, {}
for game in target:
    kickoff = game["kickoff"]
    if kickoff not in fits:
        fits[kickoff] = fit(history, datetime.fromisoformat(kickoff) - timedelta(hours=1))
    home_rate, away_rate, attack, defence, count = fits[kickoff]
    counts_equal += count == game["training_count"]
    league = grid_probabilities(home_rate, away_rate)
    team = grid_probabilities(home_rate * attack.get(game["home"], 1.0) * defence.get(game["away"], 1.0),
                              away_rate * attack.get(game["away"], 1.0) * defence.get(game["home"], 1.0))
    for mine, name in ((league, "league"), (team, "team")):
        differences += [abs(a - b) for a, b in zip(mine[0], game[name]["over_2_5"])]
        differences += [abs(a - b) for a, b in zip(mine[1], game[name]["winner"])]
print(f"fixtures rebuilt: {len(target)} at {len(fits)} distinct kick-off times; training counts equal to the published"
      f" ones: {counts_equal} of {len(target)}")
print(f"probabilities compared with the published per-fixture file: {len(differences)} numbers,"
      f" largest absolute difference {max(differences):.3g}")
