#!/usr/bin/env bash
# Read-only. Recomputes, from git objects only, the local (non-API) facts this review relies on.
# Nothing is checked out, nothing in the repository is executed, nothing is written outside <out_dir>.
#
#   bash collect_local.sh <repo_dir> <out_dir>
set -euo pipefail
repo="$1"; out="$2"; mkdir -p "$out"
g() { git -C "$repo" "$@"; }

BASE=3412f874680910964edcab761467aa879254c69d      # main reviewed in the previous round (2026-11-30, phase-zero review)
MAIN=3c078d5ae6adba246f0f8c445f1b9025dac039e2      # main reviewed in this round
FULL=94a046f45a1a13b8934146c9736f137a49f9cf14      # last commit with published full-suite receipts
NEWS0=0ffe1c2c                                     # last commit before the four news-iteration commits
PIN=eaf6e8149f83a708d09158529ec774f4fbed8b9d       # release the five-league model files are pinned to
P=src/polymarket_alpha_lab/papersim
Z=docs/paper-sim/research/phase-zero-20261128
N=docs/paper-sim/research/news-iteration-20261130
js() {  # js <path in MAIN> <python expression over d>
  g show "$MAIN:$1" | python3 -I -c 'import json,sys; d=json.load(sys.stdin); print(eval(sys.argv[1]))' "$2"
}
same() { [ "$(g rev-parse "$1")" = "$(g rev-parse "$2")" ] && echo yes || echo no; }

{
echo "== A. range $BASE..$MAIN"
echo "commits: $(g rev-list --count $BASE..$MAIN); on the first-parent line: $(g rev-list --count --first-parent $BASE..$MAIN); merges on it: $(g rev-list --count --first-parent --merges $BASE..$MAIN)"
echo "first and last committer time on the first-parent line: $(g log --first-parent --reverse --format=%cI $BASE..$MAIN | head -1) .. $(g log -1 --format=%cI $MAIN)"
g diff --no-renames --shortstat $BASE $MAIN
for area in src tests tools deploy DELIVERY_PLAN.md pyproject.toml docs/paper-sim/research/market-self-check-20261130 $Z $N docs/paper-sim/research/fx63-20261130 docs/paper-sim/research/market-windows-20261128 docs/paper-sim/design/fx-48 docs/paper-sim/design/fx-64 docs/handoffs/2026-11-30-phase-zero-review; do
  printf '  %-62s %s\n' "$area" "$(g diff --no-renames --shortstat $BASE $MAIN -- "$area" | sed 's/^ *//')"
done
echo "source files: added $(g diff --name-only --diff-filter=A $BASE $MAIN -- src | wc -l), modified $(g diff --name-only --diff-filter=M $BASE $MAIN -- src | wc -l) ($(g diff --name-only --diff-filter=M $BASE $MAIN -- src | sed 's#.*/##' | tr '\n' ' '))"
echo "previous delivery 86fd6a34 is an ancestor of main: $(g merge-base --is-ancestor 86fd6a34ce702922037901c8bbcdee921c628980 $MAIN && echo yes || echo no); merge commit: $(g log --merges --first-parent --format='%H %cI' $BASE..$MAIN | tail -1)"
echo "previous package directory in main equals the retained branch tip 13138e35: $(same $MAIN:docs/handoffs/2026-11-30-phase-zero-review 13138e356a70b3da7cde5c61ad143712eae17d80:docs/handoffs/2026-11-30-phase-zero-review); paths under docs/handoffs that were modified or deleted in the range: $(g diff --name-status $BASE $MAIN -- docs/handoffs | grep -vc '^A' || true)"
echo "AGENTS.md blob: $(g rev-parse $MAIN:AGENTS.md) (unchanged since the baseline: $(same $BASE:AGENTS.md $MAIN:AGENTS.md))"
echo "unchanged in the range (number of changed paths, 0 means unchanged): gates.py+sports_paper_pricing.py+fees.py+optimize/ $(g diff --name-only $BASE $MAIN -- $P/gates.py $P/sports_paper_pricing.py $P/fees.py $P/optimize | wc -l); uv.lock+scripts/ $(g diff --name-only $BASE $MAIN -- uv.lock scripts | wc -l); tests/test_database_persistence_iron_rule.py $(g diff --name-only $BASE $MAIN -- tests/test_database_persistence_iron_rule.py | wc -l); .github/ files at main $(g ls-tree -r --name-only $MAIN -- .github | wc -l)"
echo "pyproject.toml change: $(g diff $BASE $MAIN -- pyproject.toml | grep '^[+-][^+-]' | tr '\n' ' ')"
echo "five-league model files compared with the pinned release ${PIN:0:8}:"
for f in euro_soccer_model.py euro_soccer_sources.py euro_soccer_team_news.py soccer_model.py fotmob.py optimize/metrics.py euro_soccer_report.py euro_soccer_outcomes.py euro_soccer_markets.py; do
  echo "  $f identical: $(same $PIN:$P/$f $MAIN:$P/$f)"
done
echo "business packages, peer connection, yuan ledger and pricing changed in the range: $(g diff --name-only $BASE $MAIN -- $P/football_scan $P/football_study $P/football_admission $P/football_evidence $P/basketball_scan $P/basketball_study $P/sports_settlement $P/sports_paper_peer.py $P/sports_paper_portfolio.py $P/sports_paper_portfolio_store.py $P/sports_paper_pricing.py $P/store_psycopg.py | tr '\n' ' ')"
echo "  the one change: $(g diff $BASE $MAIN -- $P/sports_settlement/models.py | grep '^[+-][^+-]' | tr '\n' ' ')"
echo "  basketball_scan/nba.py at main has $(g show $MAIN:$P/basketball_scan/nba.py | wc -l) lines; it re-exports: $(g show $MAIN:$P/basketball_scan/nba.py | grep -m1 'nba_ratings import')"
echo "deploy/ files added: $(g diff --name-only --diff-filter=A $BASE $MAIN -- deploy | tr '\n' ' ')"

echo
echo "== B. the owner's replies recorded in section 92 of DELIVERY_PLAN.md (quoted lines, in order, with the line before each)"
g show $MAIN:DELIVERY_PLAN.md | python3 -I -c '
import sys
lines = sys.stdin.read().split("\n")
start = next(i for i, l in enumerate(lines) if l.startswith("## 92."))
for number in range(start, len(lines)):
    line = lines[number]
    if line.startswith("> ") and len(line) < 60:
        before = next(lines[j] for j in range(number - 1, start, -1) if lines[j].strip())
        print("  line %d: %s\n      preceded by: %s" % (number + 1, line, before[:110]))
'
echo "lines of DELIVERY_PLAN.md at main that mention the news iteration (news-iteration, news_iteration or 新闻与模型迭代): $(g show $MAIN:DELIVERY_PLAN.md | python3 -I -c 'import sys; print(sum(any(w in l for w in ("news-iteration", "news_iteration", "新闻与模型迭代")) for l in sys.stdin))')"
echo "files at main that contain the owner's sentence about Codex: $(g grep -l -F 'codex会帮助项目自动迭代模型' $MAIN -- . | sed "s/^$MAIN://" | tr '\n' ' ')"
echo "  that sentence in context: $(g show $MAIN:$N/README.md | python3 -I -c 'import sys; print(" ".join(x.strip() + "。" for x in sys.stdin.read().replace("\n", " ").split("。") if "机主要求" in x))')"
echo "AGENTS.md lines on model calls and credential use:"
g show $MAIN:AGENTS.md | python3 -I -c 'import sys
for n, l in enumerate(sys.stdin, 1):
    if "真实模型调用" in l or "credential use" in l or "authorize real funds" in l:
        print("  %d: %s" % (n, l.strip()[:230]))'

echo
echo "== C. the two findings about the test suite, from git objects"
echo "declared dependencies: $(g show $MAIN:pyproject.toml | grep -m1 '^dependencies'); optional extras: $(g show $MAIN:pyproject.toml | sed -n '/optional-dependencies/,/^\[project.scripts\]/p' | grep -o '^[a-z]* = \[\|"[^"]*"' | tr '\n' ' ')"
echo "driver imports at module level under $P (path:line):"
g grep -n '^import psycopg\|^from psycopg' $MAIN -- $P | sed "s/^$MAIN://; s/^/  /"
echo "the only use of the driver in that module: $(g show $MAIN:$P/news_iteration_nba.py | grep -n 'psycopg\.' | tr '\n' ' ')"
echo "that module is in the frozen connector allowlist of tests/test_database_persistence_iron_rule.py: $(g show $MAIN:tests/test_database_persistence_iron_rule.py | grep -c 'papersim/news_iteration_nba.py' || true) occurrence(s); entries under papersim/ in the allowlist: $(g show $MAIN:tests/test_database_persistence_iron_rule.py | grep -o '"src/polymarket_alpha_lab/papersim/[^"]*"' | sort -u | tr '\n' ' ')"
echo "the adapter's own statement of the convention (store_psycopg.py, lines 13-17):"
g show $MAIN:$P/store_psycopg.py | sed -n 13,17p | sed 's/^/  /'
echo "new test modules that import the driver, directly or through the package, at module level:"
for t in tests/test_papersim_news_iteration_cycle.py tests/test_papersim_news_iteration_nba.py tests/test_papersim_news_iteration_sources.py; do
  echo "  $t: $(g show $MAIN:$t | grep -n '^import psycopg\|news_iteration import\|import news_iteration as\|news_iteration_nba' | head -2 | tr '\n' ' ')"
done
echo "the local offline profile runs without the driver (full-tests-94a046f4/full-r10-offline-94a046f45a1a.json): psycopg_provided=$(js $Z/full-tests-94a046f4/full-r10-offline-94a046f45a1a.json 'd["offline_fixture_software"]["psycopg_provided"]')"
echo "published full-suite receipts at ${FULL:0:8}: offline $(js $Z/full-tests-94a046f4/summary.json '(d["profiles"]["offline"]["counts"], d["profiles"]["offline"]["collected"])'); native $(js $Z/full-tests-94a046f4/summary.json '(d["profiles"]["native"]["counts"], d["profiles"]["native"]["collected"])')"
echo "full-suite receipt files added after ${FULL:0:8}, up to main: $(g diff --name-only --diff-filter=A $FULL $MAIN | grep -c 'full-tests\|full-r10' || true) (the seven files of the ${FULL:0:8} run itself came with commit 8704abf8); added by the four news-iteration commits: $(g diff --name-only --diff-filter=A $NEWS0 $MAIN | grep -c 'full-tests\|full-r10' || true)"
echo "the test command published with the news iteration ($N/README.md):"
g show $MAIN:$N/README.md | sed -n '/PAL_TEST_SPORTS_CODEX_CLI=1/,/euro_soccer_markets.py/p' | sed 's/^/  /'
echo "status-board figure 44,601 is now traceable: $(js docs/paper-sim/design/fx-48/full-tests-63ceddf8-offline-original.json '(d["source_commit"][:8], d["counts"], d["collected"])')"

echo
echo "== D. the scheduled news iteration, as committed"
C=$P/news_iteration_codex.py
echo "four commits: $(g log --format='%h %cI' $NEWS0..$MAIN | tr '\n' ';')"
echo "footprint: $(g diff --shortstat $NEWS0 $MAIN | sed 's/^ *//'); src files $(g diff --name-only $NEWS0 $MAIN -- src | wc -l), tests $(g diff --name-only $NEWS0 $MAIN -- tests | wc -l), tools $(g diff --name-only $NEWS0 $MAIN -- tools | wc -l), deploy $(g diff --name-only $NEWS0 $MAIN -- deploy | wc -l)"
echo "adapter constants: $(g show $MAIN:$C | grep -n '^MODEL\|^MODEL_REASONING_EFFORT\|^OUTPUT_SCHEMA_VERSION\|^CANDIDATES\|^MAX_PACKET_BYTES\|^MAX_REFERENCES\|^MAX_REASON\|^MAX_EVENT_BYTES' | sed 's/^[0-9]*://' | tr '\n' ';')"
echo "adapter settings present (count of each literal in the file): approval_policy never $(g show $MAIN:$C | grep -c 'approval_policy' || true); read-only sandbox $(g show $MAIN:$C | grep -c 'read-only' || true); web_search disabled $(g show $MAIN:$C | grep -c 'web_search' || true); mcp_servers $(g show $MAIN:$C | grep -c 'mcp_servers' || true); --ephemeral $(g show $MAIN:$C | grep -c -- '--ephemeral' || true)"
echo "client version named in the file: $(g show $MAIN:$C | grep -o 'codex-cli [0-9.]*' | sort -u | tr '\n' ' '); lines that read or compare the installed client version: $(g show $MAIN:$C | grep -c -- '--version' || true)"
echo "timeout and retries: $(g show $MAIN:$C | grep -n 'def review_packet\|performs no retries' | sed 's/^[0-9]*://' | tr '\n' ';')"
echo "one attempt slot per schema version and clock hour ($P/news_iteration.py): $(g show $MAIN:$P/news_iteration.py | grep -n 'attempts/' | head -2 | cut -c1-170 | tr '\n' ';')"
echo "dispatcher: $(g show $MAIN:tools/sports_market_windows/dispatch_news_iteration.py | grep -n 'INTERVAL_NS =\|--unit=\|RuntimeMaxSec\|EnvironmentFile' | cut -c1-140 | tr '\n' ';')"
echo "drop-in added to the existing research service: $(g show $MAIN:deploy/systemd/user/pal-euro-soccer-study.service.d/news-iteration.conf | tr '\n' ' ' | cut -c1-200)"
echo "club feeds registered: $(g show $MAIN:$P/news_iteration_sources.py | grep -o '"[a-z-]*-fc"' | tr '\n' ' '); personnel filter words: $(g show $MAIN:$P/news_iteration_sources.py | sed -n '/^PERSONNEL/,/^)/p' | tr -d '\n' | cut -c1-230)"
echo "first cycle ($N/first-cycle.json): $(js $N/first-cycle.json '{"first_started": d["registration"]["first_started_utc"][:19], "failed_attempt": [(a["at_utc"][:19], a["status"]) for a in d["prior_unsuccessful_attempts"]], "decision_at": d["decision"]["available_at_utc"][:19], "candidate": d["decision"]["review"]["candidate"], "model": d["decision"]["analyst_model"], "code": d["running_code_commit"][:8], "forward_sealed": d["actual_prospective"]["sealed"], "amount_cny": d["amount_cny"], "evidence_by_scope": d["evidence_by_scope"]}')"
echo "  replay scores on the same fixtures: $(js $N/first-cycle.json '{k: round(v["brier"], 5) for k, v in d["historical_scores"]["paired_market"]["scores"].items()}') n=$(js $N/first-cycle.json 'd["historical_scores"]["paired_market"]["n"]')"
echo "  weights: $(js $N/first-cycle.json '{k: round(v, 4) for k, v in d["expert_weights"].items()}')"
echo "  the reason text returned by the model: $(js $N/first-cycle.json 'd["decision"]["review"]["reason"]')"
echo "registered rule for judging improvement ($N/README.md), every sentence containing 改善 or 评价: $(g show $MAIN:$N/README.md | python3 -I -c 'import sys; print(" ".join(x.strip() + "。" for x in sys.stdin.read().replace("\n", " ").split("。") if "改善" in x or "评价" in x))')"
echo "numbers in that file that state a sample size or threshold for the forward comparison (lines containing 至少, 门槛 or 阈值): $(g show $MAIN:$N/README.md | python3 -I -c 'import sys; print(sum(any(w in l for w in ("至少", "门槛", "阈值")) for l in sys.stdin))')"
echo "account statement in that file: $(g show $MAIN:$N/README.md | python3 -I -c 'import sys; print(" ".join(x.strip() + "。" for x in sys.stdin.read().replace("\n", " ").split("。") if "Codex 客户端管理" in x))')"
echo "public packet ($N/first-packet-public.json.gz): $(g show $MAIN:$N/first-packet-public.json.gz | python3 -I -c 'import gzip,json,sys,collections; raw=gzip.decompress(sys.stdin.buffer.read()); d=json.loads(raw)["document"]; print(len(raw), "bytes;", dict(collections.Counter(e["scope"] for e in d["evidence"])), "; club excerpts whose title is about tickets:", sum("icket" in (e.get("title") or "") for e in d["evidence"] if e["scope"]=="club_background"), "; task:", d["task"][:90])')"

echo
echo "== E. round-10 items, from the local records"
echo "FX-63 switch ($(dirname $N)/fx63-20261130/production-readback.json): $(js docs/paper-sim/research/fx63-20261130/production-readback.json '{"main": d["main_commit"][:8], "switch": d["switch_finished_utc"][:19], "runs": [(r["minute_utc"][-5:], r["scans"]["operating_market_windows"]["exit_code"], r["scans"]["european_research"]["exit_code"]) for r in d["first_five_natural_runs"]], "flat_refs": len(d["source_checked_on_deployed_checkout"]["flat_runtime_imports_or_paths"]), "modules_from_src": len(d["source_checked_on_deployed_checkout"]["loaded_module_paths"])}')"
echo "focus leagues registered ($P/fx63_admission_scopes.json): $(js $P/fx63_admission_scopes.json '(len(d["focus_leagues"]), sorted(d["focus_leagues"]), d["football_status_counts"], d["observed_utc"][:19])')"
echo "per-league pass rule in code ($P/sports_focus_coverage.py): $(g show $MAIN:$P/sports_focus_coverage.py | grep -n '4 \* counts' | cut -c1-120)"
echo "FX-48 regression mapping (docs/paper-sim/design/fx-48/2026-11-30-source-runtime-regressions.json): $(js docs/paper-sim/design/fx-48/2026-11-30-source-runtime-regressions.json '{"historical_cases": d["historical_case_counts"], "native": {k: d["profiles"]["native"][k] for k in ("collected", "passed", "skipped", "failed", "errors")}, "offline": {k: d["profiles"]["offline"][k] for k in ("collected", "passed", "skipped", "failed", "errors")}, "flat_refs": len(d["source_imports"]["flat_runtime_imports_or_paths"])}')"
echo "tests/sports_runtime at main: $(g ls-tree -r --name-only $MAIN -- tests/sports_runtime | wc -l) files"
echo "FX-64 (docs/paper-sim/design/fx-64/retention-after-offline-cleanup-20261130.json): $(js docs/paper-sim/design/fx-64/retention-after-offline-cleanup-20261130.json '{k: d[k] for k in ("measured_at_utc", "research_volume_available_percent", "registered_expansion_threshold_percent", "offline_tests_share_research_volume")}')"
echo "OPT-5 targets ($Z/opt5/comparison.json): $(js $Z/opt5/comparison.json '(d["all_leagues"]["common_fixtures"], d["all_leagues"]["targets"])')"
echo "OPT-12 / OPT-13 decisions: $(js docs/paper-sim/research/market-self-check-20261130/opt12.json '(d["strict_intersection_fixtures"], d["opt8_decision_on_observed_data"], len(d["supported_market_windows"]))') / $(js docs/paper-sim/research/market-self-check-20261130/opt13.json '(d["discovery_cells_fixed"], d["decision_on_observed_data"], len(d["prospective_checks"]))')"
echo "registration file first committed: $(g log --diff-filter=A --format='%h %cI' $MAIN -- $Z/market-self-check-registration-20261130.md | tail -1); last amended: $(g log --format='%h %cI' $BASE..$MAIN -- $Z/market-self-check-registration-20261130.md | head -1); results first committed: $(g log --diff-filter=A --format='%h %cI' $MAIN -- docs/paper-sim/research/market-self-check-20261130/opt12.json | tail -1)"
echo "commit identities in the range (domains only): $(g log --format='%ae' $BASE..$MAIN | sed 's/.*@//' | sort | uniq -c | tr '\n' ' ')"
} > "$out/local_facts.txt"
echo "wrote $out/local_facts.txt ($(wc -l < "$out/local_facts.txt") lines)"
