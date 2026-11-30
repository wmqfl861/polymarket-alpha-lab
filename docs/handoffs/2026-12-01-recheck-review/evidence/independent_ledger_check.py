#!/usr/bin/env python3
"""Independent check of the replay candidate ledger and development corpus published in main.

Reads git objects only; executes nothing from the repository.

Usage: python3 -I independent_ledger_check.py <repo_dir> <commit>

A. Compares every number in the two ledger lines with the published 1,098-fixture comparison
   file they cite, number by number, and prints how many numbers were compared and the largest
   absolute difference. Also checks the cited file digest at the cited commit.
B. Recounts the development corpus (fixtures per league and per closing-quote status) and
   compares the counts with the published coverage table.
C. Descriptive: which clubs account for the fixtures whose date or team name did not match.
"""
import collections
import gzip
import hashlib
import json
import subprocess
import sys

repo, commit = sys.argv[1], sys.argv[2]
BASE = "docs/paper-sim/research/phase-zero-20261128"


def show(ref, path):
    return subprocess.run(["git", "-C", repo, "show", f"{ref}:{path}"], capture_output=True, check=True).stdout


ledger = [json.loads(line) for line in show(commit, f"{BASE}/opt15/holdout-ledger.jsonl").splitlines()]
comparison_bytes = show(commit, f"{BASE}/opt5/comparison.json")
comparison = json.loads(comparison_bytes)["all_leagues"]

print("== A. ledger against the published comparison")
print(f"ledger lines: {len(ledger)}; candidates: {[row['candidate'] for row in ledger]}")
pairs = []
for row, track in zip(ledger, ("old", "candidate")):
    cited = hashlib.sha256(show(row["paired_result_commit"], f"{BASE}/opt5/comparison.json")).hexdigest()
    print(f"  line {row['sequence']}: cited digest equals the file at the cited commit: {cited == row['paired_result_sha256']};"
          f" equals the file at {commit[:8]}: {hashlib.sha256(comparison_bytes).hexdigest() == row['paired_result_sha256']}")
    scores = comparison["scores"][track]
    slopes = [side["slope"] for side in scores["calibration_by_home_draw_away"]]
    gap = comparison["old_brier_gap"] if track == "old" else comparison["candidate_brier_gap"]
    reduction = 0.0 if track == "old" else comparison["relative_gap_reduction"]
    pairs += [(row["holdout_fixtures"], comparison["common_fixtures"]),
              (row["brier"], scores["brier"]), (row["bet365_brier"], comparison["scores"]["bet365"]["brier"]),
              (row["gap"], gap), (row["relative_gap_reduction"], reduction),
              (row["home_away_calibration"][0], slopes[0]), (row["home_away_calibration"][1], slopes[2])]
    pairs += list(zip(row["joint_model_coefficients_home_draw_away"],
                      scores["model_coefficient_given_bet365_by_home_draw_away"]))
    # the three targets, recomputed from the numbers rather than read from the recorded flags
    targets = [all(0.9 <= s <= 1.1 for s in (slopes[0], slopes[2])),
               comparison["old_brier_gap"] > 0 and gap <= comparison["old_brier_gap"] / 2,
               all(c >= 0 for c in scores["model_coefficient_given_bet365_by_home_draw_away"])]
    print(f"  line {row['sequence']}: targets recomputed from the numbers {targets}; recorded {row['targets_met']};"
          f" same: {targets == row['targets_met']}")
    # the gap is the difference of two published Brier scores
    pairs.append((row["gap"], scores["brier"] - comparison["scores"]["bet365"]["brier"]))
largest = max(abs(a - b) for a, b in pairs)
print(f"compared with the published comparison file: {len(pairs)} numbers, largest absolute difference {largest:.3g}")

print("== B. development corpus recount")
corpus_bytes = show(commit, f"{BASE}/opt15/development.json.gz")
coverage = json.loads(show(commit, f"{BASE}/opt15/coverage.json"))
print(f"corpus digest equals the published coverage table's: {hashlib.sha256(corpus_bytes).hexdigest() == coverage['corpus_sha256']}")
corpus = json.loads(gzip.decompress(corpus_bytes))
compared = differences = 0
totals = collections.Counter()
for league, seasons in corpus["leagues"].items():
    published = coverage["leagues"][league]
    games = seasons["development"]["games"]
    counts = collections.Counter(game["closing_quote_status"] for game in games)
    mine = {"prior_90min_fixtures": len(seasons["warmup"]["games"]), "development_90min_fixtures": len(games)}
    for name, value in mine.items():
        compared += 1
        differences += value != published[name]
    for name, value in published["outcomes"].items():
        compared += 1
        differences += counts.get(name, 0) != value
    priced = sum(game["bet365_decimal"] is not None for game in games)
    compared += 1
    differences += priced != published["outcomes"]["matched"]
    bad = sum(1 for game in games if game["bet365_decimal"] is not None
              and not (len(game["bet365_decimal"]) == 3 and all(x > 1 for x in game["bet365_decimal"])))
    totals.update(prior=mine["prior_90min_fixtures"], development=len(games), **counts)
    print(f"  {league}: prior {mine['prior_90min_fixtures']}, development {len(games)}, {dict(sorted(counts.items()))},"
          f" priced rows with an invalid triple: {bad}")
print(f"totals: {dict(sorted(totals.items()))}")
print(f"compared with the published coverage table: {compared} counts, differing: {differences}")

print("== C. descriptive: clubs behind the unmatched fixtures (provider team identifiers)")
for league, seasons in corpus["leagues"].items():
    games = seasons["development"]["games"]
    unmatched = [g for g in games if g["closing_quote_status"] == "date_or_team_unmatched"]
    if not unmatched:
        continue
    appearances = collections.Counter(team for g in unmatched for team in (g["home"], g["away"]))
    season = collections.Counter(team for g in games for team in (g["home"], g["away"]))
    full = [team for team, n in appearances.items() if n == season[team]]
    covered = sum(1 for g in unmatched if g["home"] in full or g["away"] in full)
    print(f"  {league}: {len(unmatched)} unmatched; clubs with every one of their fixtures unmatched: {len(full)}"
          f" (season fixtures {[season[t] for t in full]}); unmatched fixtures involving them: {covered}")
