"""Replay the December 1 FX-44 registration, tag discovery, and individual CLOB books."""

import argparse
from collections import Counter, defaultdict
from contextlib import closing
from datetime import datetime, timedelta
from hashlib import sha256
import json
from pathlib import Path
from statistics import median

from polymarket_alpha_lab.papersim import prepare, prepare_inputs, prepared_scan, store_psycopg as pg
from polymarket_alpha_lab.papersim.adapters import polymarket as pm
from polymarket_alpha_lab.papersim.d1compare import acquire, close_registration, frozenexec, journal, operations


START = datetime.fromisoformat("2026-12-01T04:42:00+00:00")
END = datetime.fromisoformat("2026-12-01T04:47:00+00:00")
TEAM = "fx44-clob-research"
CONFIG = "c307b9c3addd5ad45689f5420583867224481f2ab9daff0ed9d39b05a4849335"
BASIS = "e84d1f4b3e1beab9996704c7590e29df59194ab970bd29ef52bc2ad93b9ef95d"
LIMITS = {"max_source_age_seconds": 300, "max_receipt_age_seconds": 60}


def check(ok, message):
    if not ok:
        raise ValueError(message)


def load(study):
    scope = acquire.discovery_scope(START, END, ["epl"], gamma_page_size=1)
    with closing(pg.connect_managed(study)) as conn:
        instance = pg.d1_managed_identity(conn, study)["instance_id"]
        with pg.d1_read_view(conn):
            key = prepare_inputs.input_set_operation_key(CONFIG, scope)
            receipt = pg.read_command_run_event(conn, key, 1, "SUCCEEDED")
            check(receipt and receipt["config_digest"] == CONFIG, "missing prepared-input receipt")
            digest = receipt["output_evidence"][0].removeprefix("snapshot_sha256:")
            doc = json.loads(acquire._snapshot(conn, digest)["content"])
            config = prepare_inputs._read_reference(conn, doc["config"], kind=prepare_inputs.CONFIG_KIND,
                                                    source=prepare_inputs.CONFIG_SOURCE)["content"]
            interval = doc["interval"]["sha256"]
            reg_key = "d1:interval-binding:v1:" + interval
            reg_receipt = pg.read_command_run_event(conn, reg_key, 1, "SUCCEEDED")
            check(reg_receipt, "missing interval receipt")
            basis = {"version": 1, "instance_id": instance, "team": TEAM, "starts_at": START, "ends_at": END,
                     "book_source": pm.SOURCE_KIND_CLOB, "book_age_policy": LIMITS}
            original = operations.document_bytes(basis)
            close_registration._verify_basis(conn, BASIS, original, reg_receipt["occurred_at"])
            expected = dict(basis, basis_sha256=BASIS, basis_byte_length=len(original))
            registration = close_registration._verify_registration(conn, expected, interval, reg_key, reg_receipt)
            registration["basis_fetched_at"] = acquire._snapshot(conn, BASIS)["fetched_at"].isoformat()
        inputs = prepare_inputs.resolve_preparation_inputs(conn, repo_root=study, config_bytes=config,
                                                          input_set_sha256=digest)
    check(inputs.config.team == TEAM and inputs.policy_interval_sha256 == interval and
          inputs.manifest["scope"] == scope and inputs.book_age_policy == prepare.BookAgePolicy(**LIMITS),
          "input set does not bind this research decision")
    return inputs, registration, doc


def evaluate(view, binding):
    token, condition, seq = (binding[k] for k in ("token_id", "condition_id", "request_sequence"))
    result = {"token_id": token, "condition_id": condition, "sequence": seq, "gaps": []}
    response = view.responses.get(seq)
    if not response:
        result["gaps"].append("no_original")
        return result
    row, entry = response.row, response.entry
    check(row["source_kind"] == pm.SOURCE_KIND_CLOB and row["request_meta"]["query"] == {"token_id": token},
          "CLOB request identity mismatch")
    market = view.markets[condition]
    check(token in market["book_tokens"] and market["observations"], "missing Gamma binding")
    for ref in market["observations"]:
        gamma, _ = view.page(ref["sequence"])[ref["path"]]
        check(gamma["condition_id"] == condition and token in (gamma["token_ids"] or []),
              "Gamma original disagrees with book binding")
    gaps = result["gaps"]
    result["original_sha256"] = entry.content_sha256
    received = entry.utc_fetched_at
    result["receipt_age_seconds"] = (view.cutoff - received).total_seconds()
    if row["status"] != "received" or row["window_status"] != "in_window" or binding["reason_code"]:
        gaps.append("unusable_response")
    if not view.start <= prepare_inputs._utc(row["started_at"]) <= received <= view.cutoff:
        gaps.append("receipt_clock_order")
    if view.cutoff - received > timedelta(seconds=LIMITS["max_receipt_age_seconds"]):
        gaps.append("receipt_too_old")
    try:
        body = journal.decode_public_json(entry.content)
        book = pm._parse_order_book(token, body)
    except (ValueError, OverflowError, OSError, pm._MarketRejected):
        gaps.append("invalid_book")
        return result
    if body.get("market") != condition or body.get("asset_id") != token:
        gaps.append("book_identity_mismatch")
    source = book.book_observed_at
    if source is None:
        gaps.append("missing_source_clock")
    else:
        check(row["source_observed_at"] and prepare_inputs._utc(row["source_observed_at"]) == source,
              "source clock differs from original")
        result["source_age_seconds"] = (view.cutoff - source).total_seconds()
        if source > received:
            gaps.append("source_clock_order")
        if view.cutoff - source > timedelta(seconds=LIMITS["max_source_age_seconds"]):
            gaps.append("source_too_old")
    bid = next((level.price for level in book.bids if level.size > 0), None)
    ask = next((level.price for level in book.asks if level.size > 0), None)
    result.update(bid=bid, ask=ask)
    if bid is None or ask is None:
        gaps.append("missing_edge")
    elif bid >= ask:
        gaps.append("locked_or_crossed")
    return result


def distribution(rows, field):
    values = sorted(r[field] for r in rows if r.get(field) is not None)
    if not values:
        return {"n": 0, "min": None, "median": None, "max": None}
    return {"n": len(values), "min": values[0], "median": median(values), "max": values[-1]}


def path_checks(study, inputs):
    run_key = "fx44-research-epl-20261201T0442-b1"
    receipt_hash = "7c1ccabe687574d771206067759b32b39b2be9edc7cfeec774eb3f8697fc81d1"
    with closing(pg.connect_managed(study)) as conn, pg.d1_read_view(conn):
        receipt = frozenexec._read_snapshot(conn, receipt_hash, "receipt")
        _, _, preflight = frozenexec._existing(conn, receipt["operation_key"], receipt["binding"])
        check(preflight and preflight["receipt_sha256"] == receipt_hash and preflight["leg"] == "soccer"
              and preflight["batch_sha256"] == inputs.batch_sha256, "unbound frozen preflight")
        started, prepared, success = pg.d1_operation_receipts(conn, run_key)
        check([r["phase"] for r in (started, prepared, success)] == ["STARTED", "PREPARED", "SUCCEEDED"],
              "unexpected B1 receipt history")
        binding, _ = prepared_scan._read_bound(conn, prepared)
        scan_id = success["scan_id"]
        check(binding["input_set_sha256"] == inputs.input_set_sha256 and binding["batch_sha256"] == inputs.batch_sha256
              and list(success["input_evidence"]) == started["input_evidence"] == prepared["input_evidence"]
              and success["output_evidence"][1:] == prepared["output_evidence"],
              "scan did not use the sealed prepared input")
        business = binding["business"]
        saved = conn.execute("SELECT team, operation_key, scan_key, scan_payload_sha256 FROM papersim.scan_runs "
                             "WHERE scan_id=%s", (scan_id,)).fetchone()
        check(saved == (TEAM, run_key, business["scan_key"], business["scan_payload_sha256"])
              and saved[2] == success["output_evidence"][0], "scan row does not bind the success receipt")
        counts = conn.execute(
            "SELECT (SELECT count(*) FROM papersim.candidates WHERE scan_id=%s), "
            "(SELECT count(*) FROM papersim.entries JOIN papersim.candidates USING (candidate_id) WHERE scan_id=%s), "
            "(SELECT count(*) FROM papersim.bankroll_events WHERE scan_id=%s)", (scan_id, scan_id, scan_id)).fetchone()
    return {"b1": {"scan_id": scan_id, "scan_key": saved[2], "scan_payload_sha256": saved[3],
                   "occurred_at": success["occurred_at"].isoformat(), "coverage": binding["coverage"],
                   "candidate_rows": counts[0], "entry_rows": counts[1], "cash_rows": counts[2]},
            "frozen_preflight": {k: preflight[k] for k in (
                "manifest_sha256", "receipt_sha256", "denominator_sha256", "occurred_at", "readback", "status",
                "denominator_revalidated", "coverage", "missing", "child_started", "day_credit", "error_code")}}


def report(study, show_books=False):
    inputs, registration, document = load(study)
    manifest = inputs.manifest
    view = prepare._capture_view(inputs.batch_sha256, manifest, inputs.entries)
    rows = [evaluate(view, binding) for binding in manifest["books"]]
    if show_books:
        return rows
    requests = [r for r in manifest["requests"] if r["source_kind"] == pm.SOURCE_KIND_CLOB]
    events = {}
    titles = defaultdict(set)
    sports_types = Counter()
    game_clocks = 0
    for response in view.responses.values():
        if response.row["page"] is None:
            continue
        for event in journal.decode_public_json(response.entry.content):
            titles[event["id"]].add(event["title"])
            tags = {t["slug"].casefold() for t in event.get("tags") or []
                    if isinstance(t, dict) and isinstance(t.get("slug"), str)}
            events.setdefault(event["id"], set()).update(tags)
            sports_types.update(m.get("sportsMarketType") or "missing" for m in event.get("markets") or [])
            game_clocks += sum(bool(m.get("gameStartTime")) for m in event.get("markets") or [])
    passed = [r for r in rows if not r["gaps"]]
    both = Counter(r["condition_id"] for r in passed)
    gaps = Counter(reason for row in rows for reason in row["gaps"])
    for reason in ("no_original", "unusable_response", "invalid_book", "book_identity_mismatch", "missing_source_clock",
                   "receipt_clock_order", "source_clock_order", "receipt_too_old", "source_too_old",
                   "missing_edge", "locked_or_crossed"):
        gaps.setdefault(reason, 0)
    pack = inputs.prepare_market_pack()
    return {
        "registration": registration, "config_sha256": inputs.config_sha256,
        "batch_sha256": inputs.batch_sha256, "input_set_sha256": inputs.input_set_sha256,
        "started_at": manifest["started_at"], "decision_as_of": manifest["decision_as_of"],
        "sealed_at": manifest["sealed_at"], "requests": len(manifest["requests"]),
        "original_responses": len(inputs.entries), "gamma_coverage": manifest["coverage"]["tags"],
        "unique_returned_events": len(events),
        "returned_event_titles": {key: sorted(values) for key, values in titles.items()},
        "events_with_returned_epl_or_premier_league_tag": sum(bool(tags & {"epl", "premier-league"})
                                                            for tags in events.values()),
        "events_without_returned_tags": sum(not tags for tags in events.values()),
        "sports_market_type_by_gamma_occurrence": dict(sports_types),
        "gamma_market_occurrences_with_game_start_time": game_clocks,
        "unique_market_conditions": len(view.markets), "clob_requests_sent": sum(r["sent"] for r in requests),
        "clob_requests_with_original": sum(r["content_sha256"] is not None for r in requests),
        "clob_targets": len(rows), "qualified_token_books": len(passed),
        "conditions_with_two_qualified_tokens": sum(n == 2 for n in both.values()),
        "rejected_token_books": len(rows) - len(passed), "overlapping_exclusions": dict(gaps),
        "source_age_seconds": distribution(rows, "source_age_seconds"),
        "receipt_age_seconds": distribution(rows, "receipt_age_seconds"),
        "per_book_rows_sha256": sha256(operations.document_bytes(rows)).hexdigest(),
        "prepared_targets": len(document["targets"]), "prepared_model_responses": len(document["model_responses"]),
        "unbound_market_reasons": dict(Counter(r["reason_code"] for r in document["coverage"]["unbound"])),
        "prepared_records": len(json.loads(pack.content)),
        "pack_exclusions": dict(Counter(r.reason_code for r in pack.excluded)),
        **path_checks(study, inputs),
        "formal_comparison_days_added": 0,
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--study-root", required=True, type=Path)
    parser.add_argument("--books", action="store_true", help="print individual token decisions")
    args = parser.parse_args()
    print(json.dumps(report(args.study_root.resolve(), args.books), indent=2, sort_keys=True, allow_nan=False))
