#!/usr/bin/env bash
# Read-only. Recomputes, from git objects only, the local (non-API) facts this review relies on.
# Nothing is checked out, nothing in the repository is executed, nothing is written outside <out_dir>.
#
#   bash collect_local.sh <repo_dir> <out_dir>
set -euo pipefail
repo="$1"; out="$2"; mkdir -p "$out"
g() { git -C "$repo" "$@"; }

BASE=3c078d5ae6adba246f0f8c445f1b9025dac039e2      # main reviewed in the previous round (2026-11-30, follow-up review)
MAIN=2f9bcedd539e28aa3a461ed4c2fe37acdedb35e0      # main reviewed in this round
FIX=144357b5b897be64aaedffe60d3e235f72290a32       # the repair of the failing guard test
RUN=4f8e1367cfd6aaddd4de95d5b48d6f6b069f2e81       # the checkout the research site runs at the last readback
PKG=aa329601001b47a7fe40d3ab2597e724c07b2fc2       # tip of the previous retained handoff branch
PIN=eaf6e8149f83a708d09158529ec774f4fbed8b9d       # release the five-league model files are pinned to
P=src/polymarket_alpha_lab/papersim
R=docs/paper-sim/research
js() {  # js <path in MAIN> <python expression over d>
  g show "$MAIN:$1" | python3 -I -c 'import json,sys; d=json.load(sys.stdin); print(eval(sys.argv[1]))' "$2"
}
same() { [ "$(g rev-parse "$1")" = "$(g rev-parse "$2")" ] && echo yes || echo no; }
ctime() { g log -1 --format=%cI "$1"; }

{
echo "== A. range $BASE..$MAIN"
echo "commits: $(g rev-list --count $BASE..$MAIN); on the first-parent line: $(g rev-list --count --first-parent $BASE..$MAIN); merges on it: $(g rev-list --count --first-parent --merges $BASE..$MAIN)"
echo "first and last committer time on the first-parent line: $(g log --first-parent --reverse --format=%cI $BASE..$MAIN | head -1) .. $(ctime $MAIN)"
g diff --no-renames --shortstat $BASE $MAIN
for area in src tests tools deploy DELIVERY_PLAN.md AGENTS.md pyproject.toml docs/paper-sim/design $R/fx64-followup-20261130 $R/fx65-20261130 $R/handicap-markets-20261130 $R/news-forward-fx67-20261130 $R/opt14-20261130 $R/phase-zero-20261128/opt15 docs/handoffs/2026-11-30-followup-review; do
  printf '  %-62s %s\n' "$area" "$(g diff --no-renames --shortstat $BASE $MAIN -- "$area" | sed 's/^ *//')"
done
echo "source files: added $(g diff --name-only --diff-filter=A $BASE $MAIN -- src | wc -l) ($(g diff --name-only --diff-filter=A $BASE $MAIN -- src | sed 's#.*/##' | tr '\n' ' ')), modified $(g diff --name-only --diff-filter=M $BASE $MAIN -- src | wc -l) ($(g diff --name-only --diff-filter=M $BASE $MAIN -- src | sed 's#.*/##' | tr '\n' ' '))"
echo "tool files added: $(g diff --name-only --diff-filter=A $BASE $MAIN -- tools | tr '\n' ' ')"
echo "previous package tip ${PKG:0:8} is an ancestor of main: $(g merge-base --is-ancestor $PKG $MAIN && echo yes || echo no); merge commit: $(g log --merges --first-parent --format='%H %cI' $BASE..$MAIN | tail -1)"
echo "previous package directory in main equals the retained branch tip: $(same $MAIN:docs/handoffs/2026-11-30-followup-review $PKG:docs/handoffs/2026-11-30-followup-review); paths under docs/ that were modified or deleted in the range: $(g diff --name-status $BASE $MAIN -- docs | grep -v '^A' | tr '\t' ' ' | tr '\n' ';')"
echo "unchanged in the range (number of changed paths, 0 means unchanged): gates.py+sports_paper_pricing.py+fees.py+optimize/ $(g diff --name-only $BASE $MAIN -- $P/gates.py $P/sports_paper_pricing.py $P/fees.py $P/optimize | wc -l); uv.lock+scripts/+pyproject.toml+deploy/ $(g diff --name-only $BASE $MAIN -- uv.lock scripts pyproject.toml deploy | wc -l); .github/ files at main $(g ls-tree -r --name-only $MAIN -- .github | wc -l)"
echo "five-league model files compared with the pinned release ${PIN:0:8}:"
for f in euro_soccer_model.py euro_soccer_sources.py euro_soccer_team_news.py soccer_model.py fotmob.py optimize/metrics.py euro_soccer_report.py euro_soccer_outcomes.py euro_soccer_markets.py; do
  echo "  $f identical: $(same $PIN:$P/$f $MAIN:$P/$f)"
done
echo "business packages, peer connection, yuan ledger and pricing changed in the range (empty means none): $(g diff --name-only $BASE $MAIN -- $P/football_scan $P/football_study $P/football_admission $P/football_evidence $P/basketball_scan $P/basketball_study $P/sports_settlement $P/sports_paper_peer.py $P/sports_paper_portfolio.py $P/sports_paper_portfolio_store.py $P/sports_paper_pricing.py | tr '\n' ' ')"
echo "collector modules of the five-league study changed in the range (empty means none): $(g diff --name-only $BASE $MAIN -- $P/euro_soccer_study.py $P/euro_soccer_store.py $P/euro_soccer_capture.py $P/euro_soccer_sources.py $P/fotmob.py tools/sports_market_windows | tr '\n' ' ')"

echo
echo "== B. root rules"
echo "AGENTS.md blob at baseline $(g rev-parse $BASE:AGENTS.md), at main $(g rev-parse $MAIN:AGENTS.md)"
echo "added lines: $(g diff $BASE $MAIN -- AGENTS.md | grep -c '^+[^+]' || true); removed lines: $(g diff $BASE $MAIN -- AGENTS.md | grep -c '^-[^-]' || true)"
echo "the added sentence: $(g diff $BASE $MAIN -- AGENTS.md | grep '^+[^+]' | sed 's/^+//')"
echo "commit that changed it: $(g log --format='%H %cI' $BASE..$MAIN -- AGENTS.md)"
echo "that sentence present in any file of main before that commit's parent (count of files at dbdb787a^): $(g grep -l -F '提取公开新闻中的结构化事实' dbdb787a^ -- . | wc -l)"

echo
echo "== C. the owner's replies recorded in section 93 of DELIVERY_PLAN.md (quoted lines, in order, with the line before each)"
g show $MAIN:DELIVERY_PLAN.md | python3 -I -c '
import sys
lines = sys.stdin.read().split("\n")
start = next(i for i, l in enumerate(lines) if l.startswith("## 93."))
for number in range(start, len(lines)):
    line = lines[number]
    if line.startswith("> "):
        before = next(lines[j] for j in range(number - 1, start, -1) if lines[j].strip())
        print("  line %d: %s\n      preceded by: %s" % (number + 1, line[:120], before[:120]))
'
echo "status-board row added in the range: $(g diff $BASE $MAIN -- DELIVERY_PLAN.md | grep -c '^+| 新闻迭代与前向判定' || true)"
echo "lines of DELIVERY_PLAN.md at main that mention the handicap study or the injury modelling plan (handicap-markets, 让球, ai-injury, 伤停影响): $(g show $MAIN:DELIVERY_PLAN.md | python3 -I -c 'import sys; print(sum(any(w in l for w in ("handicap-markets", "让球与", "ai-injury", "伤停影响")) for l in sys.stdin))')"
echo "lines of DELIVERY_PLAN.md added in the range that mention a next step for the calendar source gap (恢复, 退避, HTTP 状态): $(g diff $BASE $MAIN -- DELIVERY_PLAN.md | grep '^+[^+]' | python3 -I -c 'import sys; print(sum(any(w in l for w in ("恢复", "退避", "HTTP 状态")) for l in sys.stdin))')"

echo
echo "== D. the failing guard test (previous finding R11-1)"
echo "tests/test_database_persistence_iron_rule.py blob at baseline and at main: $(g rev-parse $BASE:tests/test_database_persistence_iron_rule.py) $(g rev-parse $MAIN:tests/test_database_persistence_iron_rule.py)"
echo "repair commit $(ctime $FIX): files $(g show --stat --format= $FIX | sed '$d' | sed 's/ *|.*//' | sed 's#.*/##' | tr '\n' ' ')"
echo "module-level 'import psycopg' lines in the news modules at main: $(for f in news_iteration.py news_iteration_codex.py news_iteration_facts.py news_iteration_nba.py news_iteration_scoring.py news_iteration_sources.py news_injury_features.py; do g show $MAIN:$P/$f | grep -c '^import psycopg\|^from psycopg' || true; done | tr '\n' ' ')"
echo "module-level 'import psycopg' lines in the three test modules at main: $(for f in cycle nba sources; do g show $MAIN:tests/test_papersim_news_iteration_$f.py | grep -c '^import psycopg\|^from psycopg' || true; done | tr '\n' ' ')"
for c in 144357b5 4f8e1367; do
  f=$R/fx65-20261130/full-tests-$c/summary.json
  echo "full-suite receipts at $(js $f 'd["tested_main_commit"]'):"
  for p in offline native; do
    echo "  $p: $(js $f "'{pytest_started_utc} .. {pytest_finished_utc}; collected {collected}; counts {counts}; exit {exit_code}/{harness_exit}; PostgreSQL software provided {postgres_software_directory_provided}'.format(**d['profiles']['$p'])")"
  done
  s=$R/fx65-20261130/deployment/$c/switch.json
  echo "  site switch to $(js $s 'd["deployed_main_commit"][:8]') from $(js $s 'd["previous_research_checkout"][:8]'): $(js $s 'd["started_utc"]') .. $(js $s 'd["finished_utc"]'); unit files changed $(js $s 'd["unit_files_changed"]'); units manually started or reloaded $(js $s 'd["units_manually_started_or_reloaded"]')"
done
t=$R/fx65-20261130/targeted
echo "targeted receipts: guard without the driver '$(js $t/guard-offline.json 'd["pytest_summary"]')' (driver installed $(js $t/guard-offline.json 'd["driver_installed"]')); three modules without the driver '$(js $t/three-offline.json 'd["pytest_summary"]')'; with the driver '$(js $t/three-native.json 'd["pytest_summary"]')'"

echo
echo "== E. forward comparison registration (previous fix item FX-67)"
d=$R/news-forward-fx67-20261130
echo "registration commit $(js $d/publication.json 'd["registration_commit"]') committed $(ctime 91835a54de838ea7bb69ebeadffb018dcea7cdcb); remote readback recorded by the local team $(js $d/publication.json 'd["remote_main_verified_at_utc"]')"
echo "registration text digest: recorded $(js $d/publication.json 'd["registration_sha256"]'); file at the registration commit $(g show 91835a54:$d/registration.md | sha256sum | cut -d' ' -f1); file at main $(g show $MAIN:$d/registration.md | sha256sum | cut -d' ' -f1)"
echo "previously scored fixtures listed: $(js $d/prior-scored-fixtures.json 'len(d["fixtures"])'); with all three scores $(js $d/prior-scored-fixtures.json 'd["paired_with_market"]'); with a forecast sealed by the iteration program before kickoff $(js $d/prior-scored-fixtures.json 'd["with_prospective_iteration_seal"]'); kickoffs $(js $d/prior-scored-fixtures.json 'min(x["kickoff"] for x in d["fixtures"])') .. $(js $d/prior-scored-fixtures.json 'max(x["kickoff"] for x in d["fixtures"])')"
echo "report at registration: decision $(js $d/at-registration.json 'd["decision"]'); eligible $(js $d/at-registration.json 'd["eligible_at_cutoff"]')"
echo "numbers stated in the registration text: $(g show $MAIN:$d/registration.md | python3 -I -c 'import re,sys; t=sys.stdin.read(); print(sorted(set(re.findall(r"300 场|400 次|20261128|2027-03-15|95%", t))))')"

echo
echo "== F. club news measurement (previous optimisation item OPT-14)"
d=$R/opt14-20261130
echo "registration commit $(js $d/first-inventory.json 'd["registration_commit"]') committed $(ctime c0684f14191b267bccebcbd17e8ccc13223481ee); remote readback recorded $(js $d/first-inventory.json 'd["remote_main_verified_at_utc"]')"
echo "formal window: $(js $d/first-inventory.json 'd["four_week_start"]') .. $(js $d/first-inventory.json 'd["four_week_end_exclusive"]'); status $(js $d/first-inventory.json 'd["four_week_status"]')"
echo "first inventory: archived versions $(js $d/first-inventory.json 'd["archived_article_versions"]'), before registration $(js $d/first-inventory.json 'd["pre_registration_versions"]'), extracted $(js $d/first-inventory.json 'd["extracted_article_versions"]'), team sheets with originals $(js $d/first-inventory.json 'len(d["confirmed_sheets_with_real_originals"])')"
echo "keys of the first inventory that could hold article text (excerpt, quote, title, text, body): $(js $d/first-inventory.json 'sorted(k for k in __import__("re").findall(r"\"([a-z_]+)\":", __import__("json").dumps(d)) if k in ("excerpt","quote","title","text","body"))')"
echo "constants in the measurement module at main: $(g show $MAIN:$P/news_iteration_facts.py | grep -E '^(WEEK_START|WEEK_END|SCHEMA_VERSION|STATES|CLUB_NAMES) ' | tr '\n' ';')"
echo "limits in the cycle and client modules at main: $(g show $MAIN:$P/news_iteration.py | grep -E '^(MAX_DAILY_RETRIES|STOP_FOR_DAY) ' | tr '\n' ';') $(g show $MAIN:$P/news_iteration_codex.py | grep -E '^(REGISTERED_CLI_VERSION|MAX_PACKET_BYTES|MODEL|MODEL_REASONING_EFFORT) ' | tr '\n' ';')"
echo "feed collection cadence stated in the source module: $(g show $MAIN:$P/news_iteration_sources.py | grep -m1 'One fetch per club' | sed 's/^ *//')"
echo "excerpt window in the source module: $(g show $MAIN:$P/news_iteration_sources.py | grep -E 'start = max\(0, match.start\(\) - 100\)|excerpt = text\[start : start \+ 360\]' | sed 's/^ *//' | tr '\n' ';')"
echo "club items in the first analysis packet published last round: $(g show $MAIN:$R/news-iteration-20261130/first-packet-public.json.gz | python3 -I -c 'import gzip,json,sys; e=[x for x in json.loads(gzip.decompress(sys.stdin.buffer.read()))["document"]["evidence"] if str(x.get("id","")).startswith("club/")]; print("%d items; quote lengths %s; at the 360-character cap: %d" % (len(e), sorted(len(x.get("quote") or "") for x in e), sum(len(x.get("quote") or "")==360 for x in e)))')"
echo "modules at main that import the measurement module: $(g grep -l 'news_iteration_facts' $MAIN -- src tools | sed "s/^$MAIN://" | grep -v news_iteration_facts.py | tr '\n' ' '); that import the injury feature module: $(g grep -l 'news_injury_features' $MAIN -- src tools deploy | sed "s/^$MAIN://" | grep -v news_injury_features.py | tr '\n' ' ')(empty means none)"
echo "scheduled entry point calls the cycle as: $(g show $MAIN:$P/news_iteration.py | grep -m1 'result = run_cycle' | sed 's/^ *//'); default analyst in the signature: $(g show $MAIN:$P/news_iteration.py | grep -m1 'analyst=None' | sed 's/^ *//')"

echo
echo "== G. replay development set and candidate ledger (previous optimisation item OPT-15)"
d=$R/phase-zero-20261128/opt15
echo "registration commit committed $(ctime 1adc014ecab6391ad14a50e6520d2cfa8ca1ec0e)"
echo "odds files received (from the published source list): $(js $d/sources.json 'sorted((k, v["received_at"], v.get("status")) for k, v in d.items() if k.startswith("csv-") and v["received_at"] > "2026-11-30")')"
echo "ledger: lines $(g show $MAIN:$d/holdout-ledger.jsonl | wc -l); digest $(g show $MAIN:$d/holdout-ledger.jsonl | sha256sum | cut -d' ' -f1); identical to the registration commit's: $(same 1adc014e:$d/holdout-ledger.jsonl $MAIN:$d/holdout-ledger.jsonl)"
echo "coverage by league (development fixtures, with three-way closing odds): $(js $d/coverage.json '{k: (v["development_90min_fixtures"], v["outcomes"]["matched"]) for k, v in d["leagues"].items()}')"

echo
echo "== H. research volume (previous fix item FX-64, continued)"
d=$R/fx64-followup-20261130
echo "first cleanup: available after $(js $d/volume-readback.json 'd["cleanup"]["just_after_removal"]["available_bytes"]') of $(js $d/volume-readback.json 'd["cleanup"]["just_after_removal"]["total_bytes"]') bytes = $(js $d/volume-readback.json 'round(100*d["cleanup"]["just_after_removal"]["available_bytes"]/d["cleanup"]["just_after_removal"]["total_bytes"], 4)')%"
g show $MAIN:$d/owner-cleanup-20261130T0958Z.json | python3 -I -c '
import json, math, sys
d = json.load(sys.stdin)
total, before, after = d["after"]["total_bytes"], d["before"]["available_bytes"], d["after"]["available_bytes"]
print("second cleanup (%s, authorisation recorded %s): available %.4f%% -> %.4f%% of %d bytes" % (d["after"]["utc"], d["authorization_utc"], 100 * before / total, 100 * after / total, total))
short = 0.15 * total - after
print("  recomputed: bytes short of 15%% on the current volume %d (published %d); net new capacity needed %d (published %d)" % (
    round(short), d["shortfall_to_15_percent_on_current_volume_bytes"], math.ceil(short / 0.85), d["minimum_net_new_capacity_for_15_percent_bytes"]))
print("  groups cleaned %d; evidence files re-hashed unchanged %d; bytes removed %d" % (len(d["groups"]), d["verified_evidence_files_preserved"], d["allocated_bytes_removed"]))
'
echo "inventory before cleanup, bytes by category: $(js $d/volume-readback.json 'dict(sorted(d["inventory"]["allocated_bytes_before_cleanup"].items(), key=lambda kv: -kv[1]))')"
echo "separate scratch file system for later offline suites: $(js $d/volume-readback.json 'd["inventory"]["separate_scratch"]')"

echo
echo "== I. site readbacks published by the local team (the auditor cannot reach the site)"
d=$R/fx65-20261130/deployment
echo "last successful five-league run before the gap: $(js $d/144357b5/source-gap-followup.json 'd["last_success_before"]["started_utc"]') .. $(js $d/144357b5/source-gap-followup.json 'd["last_success_before"]["finished_utc"]')"
echo "same gap seen before the first switch: $(js $d/144357b5/source-gap-followup.json 'd["same_gap_observed_before_switch"]') (run started $(js $d/144357b5/source-gap-followup.json 'd["before"]["started_utc"]'), switch started $(js $d/144357b5/switch.json 'd["started_utc"]'))"
echo "runs after the first switch up to $(js $d/144357b5/source-gap-followup.json 'd["observation_end_utc"]'): $(js $d/144357b5/source-gap-followup.json 'd["observed_post_switch_runs"]'), unit exit counts $(js $d/144357b5/source-gap-followup.json 'd["post_switch_unit_exit_counts"]'); first recovery recorded: $(js $d/144357b5/source-gap-followup.json 'd["first_recovered"]')"
echo "diagnosis: calendar cache seconds $(js $d/144357b5/source-diagnosis.json 'd["calendar_cache_seconds"]'); HTTP status kept by the collector on failure: $(js $d/144357b5/source-diagnosis.json 'd["existing_diagnostics"]["source_code_preserves_http_status_in_failed_scan"]'); last calendar receipts by league: $(js $d/144357b5/source-diagnosis.json '{k: v["last_receipt_by_first_run_utc"][11:19] for k, v in d["calendar_by_league"].items()}')"
echo "stated limit: $(js $d/144357b5/source-diagnosis.json 'd["limits"]')"
f=$d/4f8e1367/current-readback-20261130T133003Z.json
echo "last readback $(js $f 'd["observed_at_utc"]'): checkout $(js $f 'd["deployed_checkout"][:8]'); runs since the previous readback $(js $f 'd["natural_runs_after_previous_readback"]["count"]') with exit pairs $(js $f 'd["natural_runs_after_previous_readback"]["exit_code_pairs"]'); service state $(js $f 'd["service_current_state"]["active_state"]'); timer enabled $(js $f 'd["timer_current_state"]["enabled"]'); news dispatches $(js $f 'd["news_after_previous_readback"]["dispatcher_queue_messages"]')"
echo "client version at the site: $(js $d/4f8e1367/news.json 'd["client_version_readback"]')"
echo "model requests on that UTC day before the switch (reviews, failures): $(js $d/4f8e1367/measurement.json 'd["model_call_evidence"]["utc_day_through_first_scan"]')"
echo "files under the deployment directory committed after the last readback commit a3bccc9d: $(g diff --name-only a3bccc9d $MAIN -- $R/fx65-20261130 | wc -l)"
echo "how the scheduled unit chains the news dispatch: $(g show $MAIN:deploy/systemd/user/pal-euro-soccer-study.service.d/news-iteration.conf | grep -c '^ExecStartPost=') ExecStartPost line(s) in the drop-in; service type $(g show $MAIN:deploy/systemd/user/pal-euro-soccer-study.service | grep '^Type='); runner returns: $(g show $MAIN:tools/sports_market_windows/run_scans.py | grep -m1 'return european or operating' | sed 's/^ *//')"
echo "collector error handling: calendar fetch cache $(g show $MAIN:$P/euro_soccer_study.py | grep -m1 '^CALENDAR_TTL'); errors folded into one gap code by $(g show $MAIN:$P/euro_soccer_study.py | grep -m1 '^SOURCE_ERRORS'); HTTP rejection mapped to: $(g show $MAIN:$P/euro_soccer_store.py | grep -A2 'except HTTPError as exc' | tail -1 | sed 's/^ *//')"
echo "calendar fetches per league in one run (calls to the calendar URL with a 10-minute cache): capture $(g show $MAIN:$P/euro_soccer_capture.py | grep -c 'calendar_url(league, season), max_age=timedelta(minutes=10)'), study $(g show $MAIN:$P/euro_soccer_study.py | grep -c '_calendar(store, league, seasons\[1\], CALENDAR_TTL)')"
} | sed 's/[[:space:]]*$//' > "$out/local_facts.txt"
echo "wrote $out/local_facts.txt ($(wc -l < "$out/local_facts.txt") lines)"
