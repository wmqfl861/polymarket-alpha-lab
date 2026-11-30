#!/usr/bin/env bash
# Same as run_offline_suite.sh, with extra pytest arguments and an optional
# extra import directory (kept outside the repository). Nothing in the
# repository is modified.
# Usage: bash run_offline_suite_args.sh <worktree> <label> <python> <out_dir> <extra_pythonpath_or_-> [pytest args...]
set -uo pipefail
worktree=$1; label=$2; python=$3; out=$4; extra=$5; shift 5
cd "$worktree"
start=$(date -u +%Y-%m-%dT%H:%M:%SZ)
pp=()
if [ "$extra" != "-" ]; then pp=(PYTHONPATH="$extra"); fi
env -i HOME=/home/claude/r7/run/home PATH=/usr/bin:/bin LANG=C.UTF-8 \
  PYTHONUTF8=1 PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 \
  PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 POLYMARKET_ALPHA_LAB_RUN_SUPABASE_SMOKE=0 \
  "${pp[@]}" \
  "$python" -m pytest -q -ra -p no:cacheprovider --junitxml="$out/junit_$label.xml" "$@" \
  > "$out/pytest_$label.log" 2>&1
code=$?
end=$(date -u +%Y-%m-%dT%H:%M:%SZ)
{
  echo "label=$label commit=$(git rev-parse HEAD) python=$("$python" -c 'import sys; print(sys.version.split()[0])') pytest=$("$python" -c 'import pytest; print(pytest.__version__)')"
  echo "extra import directory: $extra; extra pytest arguments: $*"
  echo "start=$start end=$end exit=$code"
  echo "tracked files changed by the run: $(git status --porcelain | wc -l)"
} > "$out/pytest_$label.meta"
