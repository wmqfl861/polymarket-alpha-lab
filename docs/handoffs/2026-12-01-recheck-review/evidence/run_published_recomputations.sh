#!/usr/bin/env bash
# Runs, as written in the READMEs published in main, the recomputation commands of this round's
# work that need nothing but repository files, and compares their output byte for byte with the
# published files. Output goes to stdout; scratch files go to a directory outside the checkout.
#
#   bash run_published_recomputations.sh <worktree at the reviewed commit> <python3> <scratch_dir>
#
# Not run here because they need the research database: the forward-comparison listing and report
# (tools.analysis.news_forward_fx67), the club-news inventory (tools.analysis.scottish_news_facts),
# and the development-set source register and rebuild (tools.historical_replay.football_development_set).
set -uo pipefail
tree="$1"; py="$2"; scratch="$3"
mkdir -p "$scratch"
cd "$tree"
export PYTHONDONTWRITEBYTECODE=1
echo "commit $(git rev-parse HEAD); $($py --version 2>&1)"

report=docs/paper-sim/research/handicap-markets-20261130
echo "== handicap study, command 1 (quotes)"
PYTHONPATH=src "$py" -B -m tools.analysis.sports_handicap_quotes "$report" > "$scratch/quotes.json"; echo "exit $?"
cmp "$scratch/quotes.json" "$report/quotes.json" && echo "byte-identical to $report/quotes.json ($(wc -c < "$scratch/quotes.json") bytes)"
echo "== handicap study, command 2 (weekend inventory)"
PYTHONPATH=src:. "$py" -B "$report/verify_epl_inventory.py" --repo . > "$scratch/epl-inventory.json"; echo "exit $?"
cmp "$scratch/epl-inventory.json" "$report/epl-inventory.json" && echo "byte-identical to $report/epl-inventory.json ($(wc -c < "$scratch/epl-inventory.json") bytes)"

evidence=docs/paper-sim/research/phase-zero-20261128/opt15
echo "== candidate ledger check (third command of the development-set README)"
git show "1adc014ecab6391ad14a50e6520d2cfa8ca1ec0e:$evidence/holdout-ledger.jsonl" > "$scratch/original.jsonl"
PYTHONPATH=src "$py" -B -m tools.historical_replay.football_holdout_ledger --previous "$scratch/original.jsonl"; echo "exit $?"
cmp "$scratch/original.jsonl" "$evidence/holdout-ledger.jsonl" && echo "ledger at the reviewed commit is byte-identical to the one at its registration commit"

echo "== digests the READMEs state"
echo "development corpus: $(sha256sum < "$evidence/development.json.gz" | cut -d' ' -f1) (README states 3526e03abc4c59d89d2ee841ca30d524f2a0e827767ce5df84c6895565e49485)"
echo "forward-comparison registration text: $(sha256sum < docs/paper-sim/research/news-forward-fx67-20261130/registration.md | cut -d' ' -f1) (publication receipt states $($py -I -c 'import json,sys; print(json.load(open(sys.argv[1]))["registration_sha256"])' docs/paper-sim/research/news-forward-fx67-20261130/publication.json))"
echo "tracked files changed by this run: $(git status --porcelain | wc -l)"
