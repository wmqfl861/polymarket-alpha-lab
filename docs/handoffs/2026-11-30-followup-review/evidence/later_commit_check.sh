#!/usr/bin/env bash
# Supplementary, read-only checks on the commit that reached main while this review was being
# written. It is not part of the reviewed range; these checks only establish whether the six
# findings still stand on it and whether it keeps to the standing prohibitions.
# Usage: bash later_commit_check.sh <repo_dir> <checkout_of_later_commit> <python_of_test_env> <scratch_dir>
set -uo pipefail
repo=$1; checkout=$2; py=$3; scratch=$4
REVIEWED=3c078d5ae6adba246f0f8c445f1b9025dac039e2
LATER=131a0bd14454a51334541fa57396ed81fd6543e9
g() { git -C "$repo" "$@"; }
mkdir -p "$scratch"
run() { env -i HOME=/home/claude/r7/run/home PATH=/usr/bin:/bin LANG=C.UTF-8 PYTHONUTF8=1 PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 \
  PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 POLYMARKET_ALPHA_LAB_RUN_SUPABASE_SMOKE=0 "$@"; }

echo "== 1. what the later commit is"
echo "commits after the reviewed one: $(g rev-list --count $REVIEWED..$LATER); committer time: $(g log -1 --format=%cI $LATER)"
echo "subject: $(g log -1 --format=%s $LATER)"
g diff --shortstat $REVIEWED $LATER
echo "by area: src $(g diff --name-only $REVIEWED $LATER -- src | wc -l), tests $(g diff --name-only $REVIEWED $LATER -- tests | wc -l), tools $(g diff --name-only $REVIEWED $LATER -- tools | wc -l), deploy $(g diff --name-only $REVIEWED $LATER -- deploy | wc -l), docs $(g diff --name-only $REVIEWED $LATER -- docs | wc -l)"
echo "files modified rather than added: $(g diff --name-only --diff-filter=MDR $REVIEWED $LATER | tr '\n' ' ')"
echo "changed among the files the findings rest on (news iteration sources and tests, the guard test, pyproject.toml, DELIVERY_PLAN.md, AGENTS.md, gates.py, deploy/): $(g diff --name-only $REVIEWED $LATER -- src tests/test_database_persistence_iron_rule.py 'tests/test_papersim_news_iteration_*' pyproject.toml DELIVERY_PLAN.md AGENTS.md deploy | wc -l)"
echo "its README on admission and scheduled capture:"
g show $LATER:docs/paper-sim/research/handicap-markets-20261130/README.md | python3 -I -c 'import sys
for s in sys.stdin.read().replace("\n", " ").split("。"):
    if "新增正式模拟准入" in s or "扩充定时采集" in s or "FLAGGED_ONLY" in s:
        print("   " + s.strip()[:170] + "。")'

echo
echo "== 2. the test findings on the later commit"
cd "$checkout"
echo "checkout at $(git rev-parse HEAD)"
echo "collection only: $(run "$py" -m pytest --collect-only -q -p no:cacheprovider 2>&1 | tail -1)"
echo "guard file: $(run "$py" -m pytest -q -p no:cacheprovider tests/test_database_persistence_iron_rule.py 2>&1 | tail -1)"
echo "the commit's own new test file: $(run "$py" -m pytest -q -p no:cacheprovider tests/test_sports_handicap_quotes.py 2>&1 | tail -1)"

echo
echo "== 3. its two published recomputation commands (they read originals in the repository only)"
report=docs/paper-sim/research/handicap-markets-20261130
export PYTHONDONTWRITEBYTECODE=1
PYTHONPATH=src python3 -B -m tools.analysis.sports_handicap_quotes "$report" | cmp - "$report/quotes.json"; echo "quotes.json identical: exit=$?"
PYTHONPATH=src:. python3 -B "$report/verify_epl_inventory.py" --repo . | cmp - "$report/epl-inventory.json"; echo "epl-inventory.json identical: exit=$?"

echo
echo "== 4. scans of the later commit"
here=$(cd "$(dirname "$0")" && pwd)
python3 -I "$here/added_line_sensitive_scan.py" "$repo" $REVIEWED $LATER
python3 -I "$here/published_archives_scan.py" "$repo" $REVIEWED $LATER
python3 -I "$here/test_weakening_scan.py" "$repo" $REVIEWED $LATER | tail -3
echo
echo "tracked files changed in the checkout: $(git status --porcelain | wc -l)"
