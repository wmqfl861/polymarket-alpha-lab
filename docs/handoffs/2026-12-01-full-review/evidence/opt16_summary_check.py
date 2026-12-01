#!/usr/bin/env python3
"""Recompute the summaries of the published early-window price table from its own per-fixture rows.

Usage: python3 -I opt16_summary_check.py <repo_dir> <commit>
Reads one git object. It checks internal consistency only: the per-fixture rows themselves come from
order books kept in the research database, which this check does not have.
"""
import json
import subprocess
import sys
from collections import Counter, defaultdict

repo, commit = sys.argv[1], sys.argv[2]
path = "docs/paper-sim/research/recheck-20261201/preview-prices.json"
doc = json.loads(subprocess.run(["git", "-C", repo, "show", f"{commit}:{path}"], capture_output=True, check=True).stdout)
rows = doc["fixtures"]
compared, worst = 0, 0.0


def check(label, mine, published):
    global compared, worst
    compared += 1
    worst = max(worst, abs(mine - published))
    if abs(mine - published) > 5e-7:
        print(f"  DIFFERENT {label}: recomputed {mine}, published {published}")


def summarise(group, published, label):
    n = len(group)
    check(label + " fixtures", n, published["fixtures"])
    check(label + " perfect direction", sum(r["perfect_direction_net_cents"] for r in group) / n, published["mean_perfect_direction_net_cents"])
    check(label + " with abstention", sum(r["with_abstention_upper_cents"] for r in group) / n, published["mean_with_abstention_upper_cents"])
    for side in ("home", "draw", "away"):
        check(label + " mid change " + side, sum(r["midpoint_change_cents"][side] for r in group) / n, published["mean_mid_change_cents"][side])
    counts = Counter(r["home_direction"] for r in group if r["home_direction"] is not None)
    for key, value in published["home_direction_counts"].items():
        check(label + " direction " + key, counts.get(key, 0), value)


summarise(rows, doc["overall"], "overall")
for field, table in (("league", "by_league"), ("lead_band", "by_preview_hours")):
    groups = defaultdict(list)
    for r in rows:
        groups[r[field]].append(r)
    for key, published in doc[table].items():
        summarise(groups[key], published, f"{table}/{key}")
print(f"fixtures in the table: {len(rows)}; with both windows {doc['fixtures_with_both_windows']}; data cut-off {doc['as_of_utc']}")
print(f"summary numbers recomputed from the per-fixture rows: {compared}, largest absolute difference {worst:.2g}")
print(f"overall: always trading {doc['overall']['mean_perfect_direction_net_cents']:.4f} cents per share; with abstention {doc['overall']['mean_with_abstention_upper_cents']:.4f} cents per share")
print(f"fixtures whose best direction still loses after the entry fee: {sum(r['perfect_direction_net_cents'] < 0 for r in rows)} of {len(rows)}")
