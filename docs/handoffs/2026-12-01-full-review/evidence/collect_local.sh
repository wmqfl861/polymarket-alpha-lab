#!/usr/bin/env bash
# Read-only. Facts that can be re-derived from a full clone of the repository (no network).
# Usage: bash collect_local.sh <repo_dir> <base_commit> <head_commit> | sed 's/[[:space:]]*$//' > local_facts.txt
# Prints counts, paths and short code excerpts; it prints no address, credential or account name.
set -uo pipefail
repo=$1; base=$2; head=$3
g() { git -C "$repo" "$@"; }
show() { g show "$head:$1"; }
clip() { python3 -c 'import sys
for line in sys.stdin: print(line.rstrip("\n")[:int(sys.argv[1])])' "$1"; }

echo "== A. range $base..$head"
echo "commits: $(g rev-list --count "$base..$head"); on the first-parent line: $(g rev-list --count --first-parent "$base..$head"); merges: $(g rev-list --count --merges "$base..$head")"
echo "all files: $(g diff --shortstat "$base" "$head")"
echo "files outside docs/handoffs/: $(g diff --shortstat "$base" "$head" -- . ':(exclude)docs/handoffs')"
echo "by top-level area (files changed):"
g diff --name-only "$base" "$head" | awk -F/ '{k=$1; if ($1=="docs") k=$1"/"$2"/"$3; if ($1=="src") k="src/.../"$4; print k}' | sort | uniq -c | sort -rn | sed 's/^/  /'
echo "program files changed under src/ and tools/:"
g diff --numstat "$base" "$head" -- src tools | awk '{printf "  +%s -%s %s\n", $1, $2, $3}'
echo "test files changed:"
g diff --numstat "$base" "$head" -- tests | awk '{printf "  +%s -%s %s\n", $1, $2, $3}'

echo
echo "== B. root rules"
echo "AGENTS.md blob at base: $(g rev-parse "$base:AGENTS.md"); at head: $(g rev-parse "$head:AGENTS.md"); lines: $(show AGENTS.md | wc -l); sha256: $(show AGENTS.md | sha256sum | cut -d' ' -f1)"

echo
echo "== C. the calendar-source pause (finding R13-1)"
f=src/polymarket_alpha_lab/papersim/euro_soccer_store.py
echo "every line in program and test files that names the pause record:"
g grep -n "_CALENDAR_PAUSE\|calendar-source/fotmob/paused" "$head" -- src tools tests scripts | sed "s/^$head://; s/^/  /"
echo "the store's save method (first lines):"
show "$f" | awk '/    def save\(self, key: str, document: dict\)/{p=1} p{print "  " $0; n++} n>=13{exit}'
echo "the branch that writes the pause record:"
show "$f" | grep -n "http_refused\|html_instead_of_calendar\|record = self.save(_CALENDAR_PAUSE" | sed 's/^/  /'
echo "mentions of the pause in the usage guide: $(show docs/paper-sim/usage.md | grep -c -i "calendar-source\|paused\|暂停赛历\|赛历暂停")"
echo "mentions of the pause in the weekly table and scan runner: $(show tools/sports_market_windows/weekly_table.py | grep -c -i "pause\|calendar_failure"), $(show tools/sports_market_windows/run_scans.py | grep -c -i "pause\|calendar_failure")"

echo
echo "== D. what the in-repository scan can turn into a candidate (finding R13-3)"
f=src/polymarket_alpha_lab/papersim/prepare_capture.py
show "$f" | grep -n 'binding_status"\] != "explicit_yes_no"\|def _unbound_soccer_total\|without assigning tokens\|outcomes not in' | sed 's/^/  /'
echo "published counts for the real captures (delivery plan lines that state candidates and entries):"
show DELIVERY_PLAN.md | python3 -c 'import re, sys
for number, line in enumerate(sys.stdin, 1):
    found = re.findall("0 个候选、0 笔入场|候选、入场和现金事件均为零|单场候选为 0|合格并跑日为 0/7|正式并跑为 0/7|正式并跑仍为 0/7|D1 为 0/7|frozen_run_executor_not_wired|四个历史案例完整原件为 0/4", line)
    if found: print(f"  line {number}: " + "; ".join(found))'

echo
echo "== E. the three places that evaluate the same entry thresholds"
for f in src/polymarket_alpha_lab/papersim/gates.py src/polymarket_alpha_lab/papersim/sports_paper_pricing.py src/polymarket_alpha_lab/papersim/pipeline.py; do
  echo "  $f: lines $(show "$f" | wc -l); uses of exec_edge_min: $(show "$f" | grep -c 'exec_edge_min'); of worst_edge_min: $(show "$f" | grep -c 'worst_edge_min'); of variant_spread_max: $(show "$f" | grep -c 'variant_spread_max'); of liq_min: $(show "$f" | grep -c 'liq_min')"
done
show src/polymarket_alpha_lab/papersim/gates.py | grep -n '^GATES\|"variant_spread_max"\|"worst_edge_min"\|"exec_edge_min"\|"liq_min"\|^ENTRY_WINDOW\|^DEFAULT_NOTIONAL_USD\|^FEE_RATE_SPORTS\|^FEE_RATE_CRYPTO\|^UNDER_RISK_EXEC_EDGE_MIN\|^HAIRCUT_BAND\|^HAIRCUT_FACTOR' | sed 's/^/  /'

echo
echo "== F. the replay tool: what it scores"
f=tools/historical_replay/epl_scores.py
show "$f" | grep -n "^SEASONS\|^RESULT_LAG\|^FIELDS\|league_ratings\|soccer_model\.\|gates\.\|walk_book\|fee" | sed 's/^/  /'
echo "imports of the gate module in the replay tool: $(show "$f" | grep -c 'gates')"
f=tools/historical_replay/football_opponent_ratings.py
show "$f" | grep -n "^HALF_LIFE_DAYS\|^PRIOR_GOALS" | sed 's/^/  /'

echo
echo "== G. the records this round's findings quote"
show DELIVERY_PLAN.md | grep -n "机主决定空间够用就继续\|按机主清理后继续采集的决定\|我都同意，OD-M\|用户级临时 systemd" | clip 110 | sed 's/^/  /'
show docs/paper-sim/design/fx-44/2026-12-01-m2-shared-input.md | grep -n "用户级临时 systemd" | clip 110 | sed 's/^/  /'
echo "cleanup record keys: $(show docs/paper-sim/research/recheck-20261201/post-cleanup-20261201.json | python3 -c 'import json,sys; print(sorted(json.load(sys.stdin)["cleanup"]))')"
echo "delivery plan lines: $(show DELIVERY_PLAN.md | wc -l); status-board heading: $(show DELIVERY_PLAN.md | grep -n '^## 状态板' | head -1)"
