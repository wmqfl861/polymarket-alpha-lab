"""Replay the pinned public notice and settlement figures without external services.

Run with the project interpreter and pass the pinned checkout and PostgreSQL 18 binary
directory as its two arguments. The JSON receipt is written to standard output.
"""
import ast
import importlib.util
import json
import os
import subprocess
import sys
import tempfile
from datetime import datetime, timedelta
from decimal import Decimal
from pathlib import Path

sys.dont_write_bytecode = True
REV = "3b9ead10e95fd0f08084bbff0bbec4f92f8e184e"
if len(sys.argv) != 3:
    raise SystemExit("Usage: notice-proof.py <pinned-checkout> <postgresql-18-bin>")
root = Path(sys.argv[1]).resolve()
receipt_path = "docs/paper-sim/design/fx-48/2026-12-03-scheduled-sports-repairs.json"
views_path = "database/papersim/migrations/20261116000010_papersim_reporting_views.sql"
test_path = "tests/test_papersim_split_settlement.py"


def git(*args):
    return subprocess.check_output(["git", "-C", str(root), *args], text=True)


def blob(path):
    return git("show", f"{REV}:{path}")


def seconds(end, start):
    micros = (end - start) // timedelta(microseconds=1)
    return format(Decimal(micros) / Decimal(1000000), ".6f")


def timestamp(value):
    return datetime.fromisoformat(value)


assert git("rev-parse", "HEAD").strip() == REV
assert not git("diff", "--name-only", REV, "--", "src", "database", "docs/paper-sim/design/shared-history", "tests")
os.environ["GIT_OPTIONAL_LOCKS"] = "0"
sys.path.insert(0, str(root))
sys.path.insert(0, str(root / "src"))
from polymarket_alpha_lab.papersim import evaluation, report
from polymarket_alpha_lab.project_postgres.sql import APPLICATION
from psycopg import sql
from psycopg.rows import dict_row
from tests.test_papersim_settle_store_native import test_fx74_split_terminal_snapshot_books_one_cash_leg_per_held_token

document = json.loads(blob(receipt_path))
focus = document["ncaa_zero_stake_focus"]
combined = focus["combined_delivery"]
quotes = focus["historical_quotes"]["zero_stake_directions"]
submitted = timestamp(combined["submitted_at_utc"])
reply = timestamp(combined["remote_response_at_utc"])
expiries = [timestamp(q["quote_valid_until_utc"]) for q in quotes]
minutes = focus["natural_round"]
final = combined["final_scheduled_attempt_check"]
assert all(timestamp(q["quote_valid_until_utc"]) - timestamp(q["quote_observed_utc"]) == timedelta(seconds=120)
           and q["stake_cny"] == 0 for q in quotes)
assert submitted < min(expiries) < reply
assert seconds(min(expiries), submitted) == combined["least_remaining_quote_validity_seconds"]
assert combined["items"] == minutes["combined_queue_items"] == len(quotes) == 4
assert final["same_existing_attempt"] and final["has_platform_receipt"] is False
assert combined["platform_confirmed_at_utc"] is None and final["platform_confirmed_at_utc"] is None
assert sum(timestamp(q["quote_valid_until_utc"]) <= reply for q in quotes) == 1

plan = blob("DELIVERY_PLAN.md").splitlines()[5432]
for text in ("02:05:51 UTC", "30dc1b21", "02:06:05 UTC", "02:06:15", "02:06:59", "284", "14"):
    assert text in plan

notice = {
    "scheduled_queue_time_utc": minutes["combined_queued_at_utc"],
    "items": len(quotes),
    "ordinary_submission_attempts": combined["normal_submission_attempts"],
    "submitted_at_utc": combined["submitted_at_utc"],
    "earliest_quote_expiry_utc": min(q["quote_valid_until_utc"] for q in quotes),
    "seconds_to_earliest_expiry_at_submission": seconds(min(expiries), submitted),
    "seconds_per_quote_left_at_submission_in_public_order": [seconds(t, submitted) for t in expiries],
    "remote_response_utc": combined["remote_response_at_utc"],
    "seconds_submission_to_remote_response": seconds(reply, submitted),
    "seconds_remote_response_after_earliest_expiry": seconds(reply, min(expiries)),
    "quotes_expired_by_remote_response": sum(t <= reply for t in expiries),
    "platform_receipt_deadline_utc": combined["platform_receipt_deadline_utc"],
    "remote_diagnostic": combined["remote_status"],
    "resends": combined["resends"],
    "second_round_new_jobs": focus["second_natural_round"]["new_delivery_jobs"],
    "last_same_attempt_check_utc": final["checked_utc"],
    "last_same_attempt_readback_utc": final["readback_observed_utc"],
    "last_attempt_state": final["attempt_state"],
    "platform_receipt_observed": final["has_platform_receipt"],
    "handset_receipt": "unknown",
    "installed_later": {
        "record": "DELIVERY_PLAN.md:5433",
        "code_version": "30dc1b21",
        "installation_time_utc": "2026-12-03T02:05:51Z",
        "natural_reconciliation_utc": "2026-12-03T02:06:05Z",
        "installed_regressions_passed": 284,
        "remote_synthetic_cases_passed": 14,
        "limits": "The installation summary reports reconciliation and synthetic regression results. No post-install per-file digests, effective service-to-entry binding or accepted natural notice are supplied there. The earlier structured receipt predates this installation."
    },
    "evidence": [receipt_path + ":309", receipt_path + ":339", receipt_path + ":520",
                 receipt_path + ":536", receipt_path + ":549", receipt_path + ":561",
                 "tools/sports_paper_handoff/focus_quote_expiry/quote-expiry.patch:75",
                 "tools/sports_paper_handoff/focus_quote_expiry/tests/test_focus_quote_expiry.py:110",
                 "tools/sports_paper_handoff/fixture_predictions/README.md:50",
                 "docs/paper-sim/runtime/notification/entry.py:148",
                 "docs/paper-sim/runtime/weixin-delivery.md:64",
                 "tools/sports_paper_handoff/delivery_diagnostics/caller-remote.patch:1",
                 "tools/sports_paper_handoff/delivery_diagnostics/sender-remote.patch:1",
                 "tools/sports_paper_handoff/delivery_diagnostics/receipt-remote.patch:1"]
}

unit_test = next(node for node in ast.parse(blob(test_path)).body
                 if isinstance(node, ast.FunctionDef) and node.name == "test_fx74_registered_split_pays_half_the_held_shares")
parameter_names, parameter_rows = map(ast.literal_eval, unit_test.decorator_list[0].args)
fee_assignment = next(node for node in unit_test.body if isinstance(node, ast.Assign)
                      and isinstance(node.targets[0], ast.Name) and node.targets[0].id == "fee")
fee = Decimal(ast.literal_eval(fee_assignment.value.args[0]))
fixtures = [dict(zip(parameter_names, row, strict=True)) for row in parameter_rows]
candidates = []
for idx, row in enumerate(fixtures, 1):
    candidates.append(evaluation.EvaluationCandidate(
        str(idx), "soccer", "totals", "g", "match", accepted=True, side=row["side"],
        stake=float(row["stake"]), fill_price=float(row["price"]), fee_category="sports",
        outcome="SPLIT", recorded_pnl=float(row["gross"]), recorded_fee=float(fee)))

sql_lines = blob(views_path).splitlines()
native_fixture_path = "docs/paper-sim/design/shared-history/test_native.py"
spec = importlib.util.spec_from_file_location("split_fixture_cluster", root / native_fixture_path)
native_fixture = importlib.util.module_from_spec(spec)
spec.loader.exec_module(native_fixture)
migration_dir = "database/papersim/migrations"
migrations = git("ls-tree", "-r", "--name-only", REV, "--", migration_dir).splitlines()
assert len(migrations) == 7 and views_path in migrations

# Use the repository-managed throwaway-only cluster fixture, with its own private Unix socket.
# TemporaryDirectory derives its base from the audit's sandbox tmp directory.
tempfile.tempdir = str(Path(__file__).resolve().parent.parent)
with native_fixture.cluster(Path(sys.argv[2]).resolve()) as (connect, _):
    with connect("postgres") as db:
        version, local_only, local_transport = db.execute("""
            SELECT current_setting('server_version_num')::integer, current_setting('listen_addresses')='',
                   inet_server_addr() IS NULL AND inet_client_addr() IS NULL
        """).fetchone()
        assert version // 10000 == 18 and local_only and local_transport
        db.execute(sql.SQL("CREATE ROLE {} NOLOGIN").format(sql.Identifier(APPLICATION)))
        for migration in migrations:
            db.execute(blob(migration))
        # This pinned native test books both synthetic positions and checks their two cash legs and idempotent rerun.
        test_fx74_split_terminal_snapshot_books_one_cash_leg_per_held_token(db, (root, REV), "direct_body")
        with db.cursor(row_factory=dict_row) as cur:
            cur.execute("SELECT * FROM papersim.natural_settlement_summary WHERE settlements_total > 0")
            full_market, = cur.fetchall()
            cur.execute("SELECT * FROM papersim.queue_summary_view")
            full_queue, = cur.fetchall()
            assert full_market["effective_outcome"] == "SPLIT"
            assert not any("split" in name.lower() for name in {*full_market, *full_queue})
            assert full_queue["entered"] == 2 and full_queue["entries_unsettled"] == 0

            def aggregate(first, last):
                projection = "\n".join(sql_lines[first - 1:last]).strip().removesuffix(",")
                cur.execute(f"SELECT {projection} FROM papersim.settlements sb")
                return cur.fetchone()

            market_summary = aggregate(96, 122)
            queue_summary = aggregate(403, 413)
            assert all(full_market[key] == value for key, value in market_summary.items())
            assert all(full_queue[key] == value for key, value in queue_summary.items())

assert market_summary["settlements_total"] == 2
assert market_summary["natural_settled"] == market_summary["exit_settled"] == market_summary["voided_settled"] == 0
assert market_summary["natural_hit_rate"] is None
assert queue_summary["settled_natural"] == queue_summary["settled_exit"] == queue_summary["settled_voided"] == 0
assert not any("split" in name.lower() for name in {*market_summary, *queue_summary})
assert [queue_summary[name] for name in ("gross_pnl_sum", "fee_total_sum", "net_pnl_sum")] == list(map(Decimal, (".500", ".220", ".280")))
for name in ("gross_pnl_sum", "fee_total_sum", "net_pnl_sum"):
    queue_summary[name] = format(queue_summary[name], ".3f")

weekly = {}
for basis in (evaluation.PNL_BASIS_RECORDED, evaluation.PNL_BASIS_RECOMPUTED):
    queue, = evaluation.evaluate_queues(candidates, pnl_basis=basis).queues
    published = report.report_json_value(queue)
    assert published["counts"]["split"] == published["counts"]["settled"] == 2
    assert published["fills"]["hit_rate"] is None
    assert round(published["roi"]["net_pnl"], 3) == 0.280
    weekly[basis] = {"settled": published["counts"]["settled"], "split": published["counts"]["split"],
                     "net_pnl": format(published["roi"]["net_pnl"], ".3f"), "hit_rate": published["fills"]["hit_rate"]}

split = {
    "input": "Two synthetic SPLIT settlements from the pinned test. Amounts below are in the test ledger's original units.",
    "method": "Fresh local Unix-socket-only PostgreSQL. Applied every pinned papersim migration, executed the repository's synthetic booking and cash-leg test, then queried both complete views. Separately executed the two unchanged PostgreSQL aggregate column lists against the synthetic settlements and matched every returned column to its view. Replayed the two Python evaluation bases and JSON serializer.",
    "postgresql": {"version": f"{version // 10000}.{version % 10000}",
                   "network_listening_disabled": local_only, "local_socket_transport_verified": local_transport,
                   "project_migrations_applied": len(migrations), "synthetic_settlement_fixture_passed": True,
                   "same_fixture_second_booking_settled": 0, "split_cash_legs": 2,
                   "full_market_view_effective_outcome": full_market["effective_outcome"],
                   "full_queue_view_entered": full_queue["entered"], "full_queue_view_unsettled": full_queue["entries_unsettled"],
                   "full_views_match_both_exact_aggregate_projections": True},
    "market_aggregate_columns": market_summary,
    "queue_aggregate_columns": queue_summary,
    "weekly_evaluation_json": weekly,
    "scope": "The market view still exposes the effective market outcome. The queue view includes both settlements in monetary totals. Neither SQL view has an explicit SPLIT count. The weekly JSON counts it.",
    "evidence": [views_path + ":92", views_path + ":96", views_path + ":403", views_path + ":509",
                 "database/papersim/migrations/20261201133000_papersim_split_settlement.sql:13",
                 test_path + ":38", "tests/test_papersim_settle_store_native.py:1886",
                 "tests/test_papersim_settle_store_native.py:1935", native_fixture_path + ":66",
                 "src/polymarket_alpha_lab/papersim/evaluation.py:1425",
                 "src/polymarket_alpha_lab/papersim/report.py:1567"]
}
print(json.dumps({"revision": REV, "natural_notice": notice, "split_reporting": split}, ensure_ascii=False, indent=2))
