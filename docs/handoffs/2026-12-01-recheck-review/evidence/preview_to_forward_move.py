#!/usr/bin/env python3
"""Descriptive only: how far the market moved between the earlier (preview) capture and the
forward capture (20 to 30 minutes before kick-off), in the football pilot evidence that main
already publishes. Reads one git object; executes nothing from the repository.

Usage: python3 -I preview_to_forward_move.py <repo_dir> <commit>

For every fixture that has both a preview and a forward observation with three-way market
probabilities it prints the hours between the preview capture and kick-off and the largest
absolute change among the home, draw and away probabilities. It also counts how the line-up
was known at each capture, and whether the model's line-up adjustment at the forward capture
points the same way as the market's move. 18 fixtures from one weekend: a rough order of
magnitude, not a result.
"""
import collections
import gzip
import json
import statistics
import subprocess
import sys
from datetime import datetime

repo, commit = sys.argv[1], sys.argv[2]
PATH = "docs/paper-sim/research/news-iteration-20261130/pilot/football/evidence.json.gz"
raw = subprocess.run(["git", "-C", repo, "show", f"{commit}:{PATH}"], capture_output=True, check=True).stdout
observations = json.loads(gzip.decompress(raw))["observations"]
print(f"observations: {len(observations)} ({dict(collections.Counter(o['slot'] for o in observations))})")
for slot in ("preview", "forward"):
    modes = collections.Counter(o["news"].get("lineup_mode") for o in observations if o["slot"] == slot)
    print(f"line-up status at the {slot} capture: {dict(modes)}")

fixtures = collections.defaultdict(dict)
for o in observations:
    fixtures[(o["league"], o["id"])][o["slot"]] = o
both = {k: v for k, v in fixtures.items() if {"preview", "forward"} <= set(v)}
usable = {k: v for k, v in both.items() if v["preview"].get("market") and v["forward"].get("market")}
print(f"fixtures: {len(fixtures)}; with both captures: {len(both)}; of those with market probabilities at both: {len(usable)}")

rows = []
signed = []
for (league, fixture), pair in usable.items():
    early, late = pair["preview"], pair["forward"]
    kickoff = datetime.fromisoformat(early["kickoff"])
    lead = (kickoff - datetime.fromisoformat(early["sealed_observed_at"])).total_seconds() / 3600
    late_lead = (kickoff - datetime.fromisoformat(late["sealed_observed_at"])).total_seconds() / 60
    moves = [abs(early["market"][s] - late["market"][s]) for s in ("home", "draw", "away")]
    model = [abs(late["baseline"][s] - late["context"][s]) for s in ("home_win", "draw", "away_win")] \
        if late.get("context") and late.get("baseline") else None
    rows.append((league, fixture, lead, late_lead, max(moves), max(model) if model else None))
    if model:
        signed.append((late["market"]["home"] - early["market"]["home"], late["context"]["home_win"] - late["baseline"]["home_win"]))
for league, fixture, lead, late_lead, move, model in sorted(rows, key=lambda r: r[2]):
    shown = "n/a" if model is None else f"{100 * model:.2f}"
    print(f"  {league} {fixture}: preview {lead:5.1f} h before kick-off, forward {late_lead:4.1f} min before;"
          f" largest market move {100 * move:.2f} pp; largest line-up adjustment at forward {shown} pp")
moves = [r[4] for r in rows]
models = [r[5] for r in rows if r[5] is not None]
print(f"hours from preview capture to kick-off: median {statistics.median(r[2] for r in rows):.1f},"
      f" min {min(r[2] for r in rows):.1f}, max {max(r[2] for r in rows):.1f}")
print(f"largest three-way market move, preview to forward: mean {100 * statistics.fmean(moves):.2f} pp,"
      f" median {100 * statistics.median(moves):.2f} pp, max {100 * max(moves):.2f} pp (n={len(moves)})")
print(f"largest line-up adjustment to the model at forward: mean {100 * statistics.fmean(models):.2f} pp,"
      f" median {100 * statistics.median(models):.2f} pp (n={len(models)})")
agree = sum((a > 0) == (b > 0) for a, b in signed)
ma, mb = statistics.fmean(a for a, _ in signed), statistics.fmean(b for _, b in signed)
cov = sum((a - ma) * (b - mb) for a, b in signed) / len(signed)
corr = cov / (statistics.pstdev([a for a, _ in signed]) * statistics.pstdev([b for _, b in signed]))
print(f"home-win leg: the line-up adjustment at forward has the same sign as the market's move since preview in"
      f" {agree} of {len(signed)} fixtures; correlation {corr:.2f}; mean absolute market move"
      f" {100 * statistics.fmean(abs(a) for a, _ in signed):.2f} pp, mean absolute adjustment"
      f" {100 * statistics.fmean(abs(b) for _, b in signed):.2f} pp")
