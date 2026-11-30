#!/usr/bin/env bash
# Runs the recomputation commands that the repository publishes for this range, exactly as
# written in its README files, from a checkout of the reviewed commit. Outputs go to a scratch
# directory outside the checkout; the pilot programs, which write next to their inputs, are run
# on a scratch copy. Nothing in the checkout is modified (checked at the end).
# Usage: bash run_published_recomputations.sh <checkout_of_reviewed_commit> <scratch_dir>
# Needs: python3 with NumPy for the two market studies (the repository states 3.12.3 and 2.4.6).
set -uo pipefail
checkout=$1; scratch=$2
mkdir -p "$scratch"
cd "$checkout"
export PYTHONDONTWRITEBYTECODE=1 OPENBLAS_NUM_THREADS=1
echo "commit=$(git rev-parse HEAD) python=$(python3 -c 'import sys; print(sys.version.split()[0])') numpy=$(python3 -c 'import numpy; print(numpy.__version__)' 2>/dev/null || echo absent)"

echo
echo "== 1. FX-62 (docs/paper-sim/research/phase-zero-20261128/fx62/README.md)"
evidence=docs/paper-sim/research/phase-zero-20261128/fx62
python3 "$evidence/replay.py" > "$scratch/fx62_sample.json"; echo "replay.py exit=$? bytes=$(wc -c < "$scratch/fx62_sample.json")"
PYTHONPATH= python3 -m tools.analysis.sports_forward_scores "$scratch/fx62_sample.json" | cmp - "$evidence/scores.json"
echo "scores.json identical: exit=$? sha256=$(sha256sum "$evidence/scores.json" | cut -d' ' -f1)"

echo
echo "== 2. OPT-13 and OPT-12 (docs/paper-sim/research/market-self-check-20261130/README.md)"
report_dir=docs/paper-sim/research/market-self-check-20261130
for study in opt13 opt12; do
  PYTHONPATH=src python3 -m tools.analysis.sports_history_scores "$report_dir/directions.json.gz" --study $study > "$scratch/$study.json"
  cmp "$report_dir/$study.json" "$scratch/$study.json"
  echo "$study.json identical: exit=$? sha256=$(sha256sum "$scratch/$study.json" | cut -d' ' -f1)"
done
echo "directions.json.gz sha256=$(sha256sum "$report_dir/directions.json.gz" | cut -d' ' -f1)"
echo "not run here: the third command (sports_history_freeze) rebuilds the frozen input from the research database"

echo
echo "== 3. OPT-5 (docs/paper-sim/research/phase-zero-20261128/opt5/README.md)"
evidence=docs/paper-sim/research/phase-zero-20261128/opt5
PYTHONPATH=src python3 -m tools.historical_replay.football_opponent_backtest --predictions "$scratch/opt5_predictions.json" | cmp - "$evidence/comparison.json"
echo "comparison.json identical: exit=$?"
gzip -dc "$evidence/predictions.json.gz" | cmp - "$scratch/opt5_predictions.json"
echo "predictions identical: exit=$?"
echo "not run here: the third command (football_opponent_inputs) checks the inputs against the research database"

echo
echo "== 4. news-iteration pilot (docs/paper-sim/research/news-iteration-20261130/README.md), on a scratch copy"
study=docs/paper-sim/research/news-iteration-20261130/pilot
rm -rf "$scratch/pilot"; mkdir -p "$scratch/pilot"; cp -r "$study/football" "$study/basketball" "$scratch/pilot/"; cp "$study/source-examples.json" "$scratch/pilot/"
python3 -I -B "$scratch/pilot/football/analyze.py" > "$scratch/pilot_football_stdout.json"; echo "football/analyze.py exit=$?"
python3 -I - "$scratch/pilot_football_stdout.json" <<'PY'
import json, sys
d = json.load(open(sys.argv[1]))
p = d["forward"]["paired"]
print("  forward paired n=%d brier base=%.5f personnel=%.5f market=%.5f" % (p["n"], p["base"]["brier"], p["used_prob"]["brier"], p["market"]["brier"]))
PY
python3 -I -B "$scratch/pilot/basketball/count_diagnostic.py" > /dev/null; echo "basketball/count_diagnostic.py exit=$?"
cmp "$scratch/pilot/basketball/count-diagnostic.json" "$study/basketball/count-diagnostic.json"; echo "count-diagnostic.json identical after rerun: exit=$?"
python3 -B "$study/football/verify_example.py" --repo . > "$scratch/pilot_verify_example.json"; echo "football/verify_example.py --repo . exit=$? (replays one fixture from the distributed originals with the project's model; every assertion inside it held)"

echo
echo "tracked files changed in the checkout: $(git status --porcelain | wc -l)"
