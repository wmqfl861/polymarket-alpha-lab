#!/usr/bin/env bash
# Read-only. Recomputes, from git objects only, the local (non-API) facts this review relies on.
# Nothing is checked out, nothing in the repository is executed, nothing is written outside <out_dir>.
#
#   bash collect_local.sh <repo_dir> <out_dir>
set -euo pipefail
repo="$1"; out="$2"; mkdir -p "$out"
g() { git -C "$repo" "$@"; }

BASE=2fc69b0560b073e05718ea335c05388872756e66      # main reviewed on 2026-11-28 (second review)
MAIN=3412f874680910964edcab761467aa879254c69d      # main reviewed in this round
PIN=eaf6e8149f83a708d09158529ec774f4fbed8b9d       # release the five-league model files are pinned to
P=src/polymarket_alpha_lab/papersim
D=docs/paper-sim/design
Z=docs/paper-sim/research/phase-zero-20261128
W=docs/paper-sim/research/market-windows-20261128
js() {  # js <path in MAIN> <python expression over d>
  g show "$MAIN:$1" | python3 -I -c 'import json,sys; d=json.load(sys.stdin); print(eval(sys.argv[1]))' "$2"
}
same() { [ "$(g rev-parse "$1")" = "$(g rev-parse "$2")" ] && echo yes || echo no; }

{
echo "== A. range $BASE..$MAIN"
echo "commits: $(g rev-list --count $BASE..$MAIN); on the first-parent line: $(g rev-list --count --first-parent $BASE..$MAIN); merges on it: $(g rev-list --count --first-parent --merges $BASE..$MAIN)"
echo "first and last committer time on the first-parent line: $(g log --first-parent --reverse --format=%cI $BASE..$MAIN | head -1) .. $(g log -1 --format=%cI $MAIN)"
g diff --no-renames --shortstat $BASE $MAIN
for area in $Z $W docs/paper-sim/research/historical-replay-fx60 $D/fx-48 $D/fx-50 $D/fx-57 $D/fx-44 tools/sports_paper_handoff tools/historical_replay tools/analysis tools/sports_market_windows src tests docs/handoffs/2026-11-28-validation-review DELIVERY_PLAN.md deploy; do
  printf '  %-58s %s\n' "$area" "$(g diff --no-renames --shortstat $BASE $MAIN -- "$area" | sed 's/^ *//')"
done
echo "source files: added $(g diff --name-only --diff-filter=A $BASE $MAIN -- src | wc -l), modified $(g diff --name-only --diff-filter=M $BASE $MAIN -- src | wc -l) ($(g diff --name-only --diff-filter=M $BASE $MAIN -- src | sed 's#.*/##' | tr '\n' ' '))"
echo "the seven business packages, the peer connection and the yuan ledger (added lines): $(g diff --shortstat $BASE $MAIN -- $P/football_scan $P/football_study $P/football_admission $P/football_evidence $P/basketball_scan $P/basketball_study $P/sports_settlement $P/sports_paper_peer.py $P/sports_paper_portfolio.py $P/sports_paper_portfolio_store.py | sed 's/^ *//')"
echo "fixed-window capture, calendars and assessment (added lines): $(g diff --shortstat $BASE $MAIN -- $P/basketball_league_calendars.py $P/bbl_calendar.py $P/euro_soccer_capture.py $P/euro_soccer_coverage.py $P/french_elite2_calendar.py $P/french_elite_calendar.py $P/operating_sports_calendars.py $P/operating_sports_capture.py $P/soccer_team_directory.py $P/sports_capture_windows.py $P/sports_market_coverage_assessment.py | sed 's/^ *//')"
echo "previous delivery b4496ac2 is an ancestor of main: $(g merge-base --is-ancestor b4496ac23802e25c1812c4af8573fda70f372b6c $MAIN && echo yes || echo no)"
echo "AGENTS.md blob: $(g rev-parse $MAIN:AGENTS.md) (unchanged since the baseline: $(same $BASE:AGENTS.md $MAIN:AGENTS.md))"
echo "unchanged in the range (number of changed paths, 0 means unchanged): gates.py+sports_paper_pricing.py+fees.py+optimize/ $(g diff --name-only $BASE $MAIN -- $P/gates.py $P/sports_paper_pricing.py $P/fees.py $P/optimize | wc -l); pyproject.toml+uv.lock+scripts/ $(g diff --name-only $BASE $MAIN -- pyproject.toml uv.lock scripts | wc -l); .github/ files at main $(g ls-tree -r --name-only $MAIN -- .github | wc -l)"
echo "five-league model files compared with the pinned release ${PIN:0:8}:"
for f in euro_soccer_model.py euro_soccer_sources.py euro_soccer_team_news.py soccer_model.py fotmob.py optimize/metrics.py euro_soccer_report.py euro_soccer_outcomes.py euro_soccer_markets.py; do
  echo "  $f identical: $(same $PIN:$P/$f $MAIN:$P/$f)"
done
echo "business packages changed between the deployed business commit 63ceddf8 and the reviewed main: $(g diff --name-only 63ceddf8a56f0424a33c615e8e979e04fa2ec7cf $MAIN -- $P/football_scan $P/football_study $P/football_admission $P/football_evidence $P/basketball_scan $P/basketball_study $P/sports_settlement $P/sports_paper_peer.py $P/sports_paper_portfolio.py $P/sports_paper_portfolio_store.py $P/sports_paper_pricing.py $P/store_psycopg.py | wc -l) files"
echo "src changed between the research checkout ca81ed19 and the reviewed main: $(g diff --name-only ca81ed198ef3724d69651733b77321408c2c8701 $MAIN -- src | wc -l) files"

echo
echo "== B. the owner's replies recorded in section 91 of DELIVERY_PLAN.md (quoted lines, in order)"
g show $MAIN:DELIVERY_PLAN.md | python3 -I -c '
import sys
lines = sys.stdin.read().split("\n")
start = next(i for i, l in enumerate(lines) if l.startswith("## 91."))
for number, line in enumerate(lines[start:], start + 1):
    if line.startswith("> ") and len(line) < 60:
        print("  line %d: %s" % (number, line))
'

echo
echo "== C. the registered scoring rule (OPT-4) as implemented"
T=tools/analysis/sports_forward_scores.py
echo "minimum fixtures per cohort: $(g show $MAIN:$T | grep -m1 '^MIN_FIXTURES')"
echo "price move: $(g show $MAIN:$T | grep -m1 'return close - entry')"
echo "cohort key: $(g show $MAIN:$T | grep -m1 'key = tuple')"
echo "first report, per cohort (league, market, model, fixtures, price pairs, net move per share, joint coefficient):"
js $Z/forward-scores.json '"\n".join("  %s, %s, %s, %s, %s, %s, %s" % (c["league"], c["market"], c["model"], c["fixtures"], c["price_pairs"], None if c["net_price_move_per_share"] is None else round(c["net_price_move_per_share"], 5), None if c["joint_model_coefficient"] is None else round(c["joint_model_coefficient"], 3)) for c in d["cohorts"])'
I=$Z/forward-20261129/increment-1517.json
echo "European increment as of $(js $I 'd["as_of_utc"]'): previews $(js $I 'd["coverage"]["preview"]'), forward $(js $I 'd["coverage"]["forward"]'), closing $(js $I 'd["coverage"]["closing"]'), results $(js $I 'd["coverage"]["result"]'); fully paired fixtures $(js $I 'd["fully_paired_fixtures"]'); price pairs $(js $I 'd["current_price_pairs"]'); new formal admissions $(js $I 'd["additional_formal_admissions"]'); score groups $(js $I 'd["total_score_groups"]')"
F=$W/fee-originals-20261129.json
echo "fee facts: $(js $F 'd["fee_metadata_source"]') contracts checked across windows: $(js $F 'd["contracts_across_windows"]'); rates seen: $(js $F 'sorted({k for w in d["windows"] for k in w["rate_to_contract_count"]})')"

echo
echo "== D. fixed-window capture (OPT-2)"
A=$P/sports_market_coverage_assessment.py
echo "target: $(g show $MAIN:$A | grep -m1 '^TARGET'); registered leagues: $(g show $MAIN:$A | python3 -I -c 'import re,sys; s=sys.stdin.read(); print(len(re.search(r"REGISTERED_LEAGUES = frozenset\(\"\"\"(.*?)\"\"\"", s, re.S).group(1).split()))')"
echo "windows: $(g show $MAIN:$P/sports_capture_windows.py | grep -m1 '^LEAD_MINUTES')"
C=$W/coverage-2026-W48-20261129T1612Z.json
echo "partial-week table as of $(js $C 'd["operating_as_of_utc"]') (collection began mid-week):"
js $C '"\n".join("  %s: scheduled %s; books received lineup/forward/closing %s/%s/%s; complete %s/%s/%s; all three complete %s" % (k, v["scheduled"], v["books_received"]["lineup"], v["books_received"]["forward"], v["books_received"]["closing"], v["same_batch_complete"]["lineup"], v["same_batch_complete"]["forward"], v["same_batch_complete"]["closing"], v["all_three_complete"]) for k, v in sorted(d["totals_for_research_sources"].items()))'
echo "  leagues with at least one fixture complete in all three windows: $(js $C '", ".join("%s %s" % (k, v["all_three_complete"]) for k, v in sorted(d["leagues"].items()) if v["all_three_complete"])')"
echo "  selected leagues (scheduled; received l/f/c; complete l/f/c):"
js $C '"\n".join("    %s: %s; %s/%s/%s; %s/%s/%s" % (k, d["leagues"][k]["scheduled"], *(d["leagues"][k]["books_received"][s] for s in ("lineup", "forward", "closing")), *(d["leagues"][k]["same_batch_complete"][s] for s in ("lineup", "forward", "closing"))) for k in ("epl", "elc", "lal", "bun", "sea", "fl1", "ere", "nba", "cbb", "cwbb", "scop"))'
O=$W/diagnostics/operating-windows.json
echo "diagnosis of the 26 operating leagues as of $(js $O 'd["cutoff_utc"]'):"
echo "  sealed windows lineup/forward/closing: $(js $O '"%s/%s/%s" % tuple(d["windows"][s]["documents"] for s in ("lineup", "forward", "closing"))'); complete: $(js $O '"%s/%s/%s" % tuple(d["windows"][s]["complete"] for s in ("lineup", "forward", "closing"))')"
echo "  forward windows by cause: $(js $O 'd["forward_mutually_exclusive_groups"]')"
echo "  forward windows flagged for quote time: $(js $O 'd["quote_time_analysis"]["forward"]')"
echo "  football windows that are incomplete although the three-way winner and the 2.5 total are fully quoted (lineup/forward/closing): $(js $O '"%s/%s/%s" % tuple(d["book_origins"][s]["football_incomplete_with_three_way_winner_and_2_5_total_fully_quoted"] for s in ("lineup", "forward", "closing"))')"
echo "  women's college moneylines whose terms lack the normal-result clause (forward/closing windows): $(js $O '"%s/%s" % (d["cwbb_listed_moneyline_with_unverified_normal_winner_terms"]["forward"], d["cwbb_listed_moneyline_with_unverified_normal_winner_terms"]["closing"])')"
L=$W/diagnostics/basketball-lineups.json
echo "  basketball starters before tip-off: fixtures checked $(js $L 'd["all_three_leagues"]["matched_official_fixtures_with_pregame_summary"]'), request receipts $(js $L 'd["all_three_leagues"]["archived_request_receipts"]'), fixtures with five verified starters on each side $(js $L 'd["all_three_leagues"]["fixtures_with_five_verified_starters_each"]')"
S=$W/schedule-2026-W49-preweek.json
echo "first complete week (from $(js $S 'd["week_start_utc"]')): leagues $(js $S 'len(d["leagues"])'), with fixtures $(js $S 'sum(1 for v in d["leagues"].values() if v["scheduled"])'), fixtures $(js $S 'sum(v["scheduled"] for v in d["leagues"].values())'); men's and women's college basketball $(js $S 'd["leagues"]["cbb"]["scheduled"]') + $(js $S 'd["leagues"]["cwbb"]["scheduled"]'); leagues with fewer than ten fixtures among those with fixtures: $(js $S 'sum(1 for v in d["leagues"].values() if 0 < v["scheduled"] < 10)')"
echo "capture code: a lineup window without confirmed starters is not recorded: $(g show $MAIN:$P/operating_sports_capture.py | grep -c 'if slot == "lineup" and lineups is None')x 'if slot == \"lineup\" and lineups is None: return False'; one record per fixture and window: $(g show $MAIN:$P/operating_sports_capture.py | grep -c 'if store.latest(key) is not None')x 'store.latest(key) is not None'"

echo
echo "== E. replay programs (FX-60)"
H=docs/paper-sim/research/historical-replay-fx60/results.json
echo "exports compared: $(js $H 'len(d["exports"])'); byte-identical: $(js $H 'sum(1 for v in d["exports"].values() if v["bytes_equal"])'); different: $(js $H '", ".join("%s (%s)" % (k, "/".join(v["only_different_field"])) for k, v in d["exports"].items() if not v["bytes_equal"])')"
echo "archive components compared: $(js $H 'len(d["november_19_archive_components"])'); byte-identical: $(js $H 'sum(1 for v in d["november_19_archive_components"].values() if v["bytes_equal"])')"
echo "registered five-league sources: $(js $H 'd["new_five_registered_sources"]'); fixture rows: $(js $H 'd["new_five_fixture_scores"]["target_rows"]')"
echo "Norway price supplement: reproducible from original responses: $(js $H 'd["norway_price_supplement"]["full_export_reproducible_from_original_responses"]'); curve bodies registered $(js $H 'd["norway_price_supplement"]["original_curve_bodies_registered"]'), found in the archive $(js $H 'd["norway_price_supplement"]["original_curve_bodies_found_in_managed_research_archive"]')"
echo "the five-league program reads registered bodies from the research database: $(g show $MAIN:tools/historical_replay/new_five.py | grep -c 'snapshots.read_snapshot(conn')x snapshots.read_snapshot(conn, ...); it refuses to run if a model file differs from the pin: $(g show $MAIN:tools/historical_replay/new_five.py | grep -c 'model dependency differs from its pinned release')x check"

echo
echo "== F. small-stake pricing and retained books (FX-57)"
Q=$D/fx-57/2026-11-28-deployment-first-natural-position.json
echo "deployed at $(js $Q 'd["deployment_completed_at_utc"]'); observed at $(js $Q 'd["observed_at_utc"]'): distinct raw responses $(js $Q 'd["distinct_raw_responses_received"]'), formal positions since deployment $(js $Q 'd["formal_positions_since_deployment"]')"
echo "first natural position: $(js $Q '"%s, opened %s, %s yuan, entry %s on %s, best-ask size %s, capacity group %s, digests recomputed %s" % (d["first_natural_position"]["league"], d["first_natural_position"]["opened_at_utc"], d["first_natural_position"]["amount_cny"], d["first_natural_position"]["entry_price"], d["first_natural_position"]["price_basis"], d["first_natural_position"]["best_ask_size"], d["first_natural_position"]["capacity_group"], d["first_natural_position"]["both_digests_recomputed"])')"
echo "sample raw response size (bytes): $(js $Q 'd["raw_response_sample"]["raw_bytes"]'), first position batch $(js $Q 'd["first_natural_position"]["wire_bytes"]')"
N=$D/fx-57/2026-11-29-noon-retention.json
echo "bodies re-hashed through $(js $N 'd["fixed_cutoff_utc_inclusive"]'): $(js $N 'd["total_verified_raw_bodies"]'), mismatches $(js $N 'd["new_digest_mismatches"]'), missing $(js $N 'd["new_missing_body_or_digest"]')"
echo "files under $D/fx-57 and tools/sports_paper_handoff/fx57* that state a size budget or a retention period for the stored responses: $(g grep -l -i -E '保留期|留存期|容量预算|retention_days|prune' $MAIN -- $D/fx-57 tools/sports_paper_handoff/fx57_deployed tools/sports_paper_handoff/fx57_retained | wc -l)"

echo
echo "== G. runtime in main (FX-48) and the schema baseline (FX-50)"
V=$D/fx-50/2026-11-29-schema-inventory.json
echo "runtime schema inventory: $(js $V '"tables %s, views %s, sequences %s, indexes %s, constraints %s; two reads equal: %s" % (d["reads"][0]["catalog"]["tables"], d["reads"][0]["catalog"]["views"], d["reads"][0]["catalog"]["sequences"], d["reads"][0]["catalog"]["indexes"], d["reads"][0]["catalog"]["constraints"], d["equal"])')"
U=$D/fx-48/2026-11-29-retained-quote-runtime-suite.json
echo "runtime suite at the operating commit $(js $U 'd["operating_commit"][:8]'): archived test modules $(js $U 'd["archived_test_modules"]'), collected $(js $U 'd["corrected_release"]["collected"]'), passed $(js $U 'd["corrected_release"]["counts"]["passed"]'), skipped $(js $U 'd["corrected_release"]["counts"]["skipped"]'), failed $(js $U 'd["corrected_release"]["counts"]["failed"]')"
echo "what that suite exercises: $(js $D/fx-48/2026-11-29-common-runtime-suite.json 'd["exercise_scope"]')"
echo "where its test originals are kept (tools/sports_paper_handoff/fx48/README.md): $(g show $MAIN:tools/sports_paper_handoff/fx48/README.md | grep -o '历史测试原件及两种完整现场镜像由本机保管' | head -1)"
echo "new unit files created by the capture deployment: $(js $W/independent-scan-deployment.json 'd["new_units"]'); timer definition byte-identical: $(js $W/independent-scan-deployment.json 'd["timer_definition_byte_identical"]'); manual starts: $(js $W/independent-scan-deployment.json 'd["manual_timer_or_business_starts"]')"
echo "deploy/ diff in the range: $(g diff --numstat $BASE $MAIN -- deploy | tr '\t' ' ')"

echo
echo "== H. the project team's own full-suite records published in the range"
for f in $Z/full-tests-e4a50ca6.json $Z/full-tests-3df88da6.json $Z/full-tests-7fca81ca.json $Z/full-tests-62a3b770.json $Z/full-tests-ebc17a78.json $D/fx-48/full-tests-04bd76b7.json; do
  js $f '"  %s: offline %s passed, %s skipped, %s failed (exit %s); native %s passed, %s skipped, %s failed (exit %s)" % (d["tested_main_commit"][:8], d["profiles"]["offline"]["counts"]["passed"], d["profiles"]["offline"]["counts"]["skipped"], d["profiles"]["offline"]["counts"]["failed"], d["profiles"]["offline"]["exit_code"], d["profiles"]["native"]["counts"]["passed"], d["profiles"]["native"]["counts"]["skipped"], d["profiles"]["native"]["counts"]["failed"], d["profiles"]["native"]["exit_code"])'
done
echo "files in the repository that contain the status board's figure 44,601 or 44601: $(g grep -l -E '44,601|44601' $MAIN -- '*.md' '*.json' | sed "s/^$MAIN://" | tr '\n' ' ')"
echo "status board row: $(g show $MAIN:DELIVERY_PLAN.md | grep -o '运行提交的离线全量 44,601 项通过、546 项跳过' | head -1)"

echo
echo "== I. the source files added in the range: trading or credential wording, and hosts"
new_files=$(g diff --name-only --diff-filter=A $BASE $MAIN -- src)
count() { local n=0 f; for f in $new_files; do n=$((n + $(g show "$MAIN:$f" | grep -c -F -- "$1" || true))); done; echo "$n"; }
for word in private_key privateKey api_key apiKey wallet create_order post_order place_order /order Authorization Bearer POLY_ passfile; do
  printf '  lines containing %-14s %s\n' "$word:" "$(count "$word")"
done
echo "  lines containing signature: $(count signature) (all in football_evidence/lineups.py: $(g show $MAIN:$P/football_evidence/lineups.py | grep -c signature), the helper _has_signature for a lineup document)"
echo "  lines containing password: $(count password) (a check that refuses URLs carrying a password, and one comment)"
echo "  hosts named in those files:"
for f in $new_files; do g show "$MAIN:$f"; done | grep -ohE 'https?://[A-Za-z0-9._-]+\.[a-z]{2,}' | sort -u | sed 's/^/    /'
} | sed 's/[[:space:]]*$//' > "$out/local_facts.txt"
echo "wrote: $out/local_facts.txt ($(wc -l < "$out/local_facts.txt") lines)"
