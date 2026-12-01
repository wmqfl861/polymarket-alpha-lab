"""Recheck the two December 1 EPL engineering batches using read-only managed transactions."""

import argparse
from contextlib import closing
from dataclasses import asdict
import json
from pathlib import Path

from polymarket_alpha_lab.papersim import prepare, prepare_inputs, prepared_scan, store_psycopg as pg
from polymarket_alpha_lab.papersim.d1compare import acquire, frozenexec, frozenrun
from read_research_book_age import LIMITS, check, evaluate


def read(root, key, receipt_sha):
    with closing(pg.connect_managed(root)) as conn, pg.d1_read_view(conn):
        receipt = frozenexec._read_snapshot(conn, receipt_sha, "receipt")
        binding = receipt["binding"]
        _, _, cached = frozenexec._existing(conn, receipt["operation_key"], binding)
        check(cached and cached["receipt_sha256"] == receipt_sha and not cached["qualifying"], "receipt mismatch")
        sealed = frozenexec._read_denominator(conn, receipt["denominator_sha256"], binding)
        started, prepared, done = pg.d1_operation_receipts(conn, key)
        b1, config = prepared_scan._read_bound(conn, prepared)
        check([e["phase"] for e in (started, prepared, done)] == ["STARTED", "PREPARED", "SUCCEEDED"] and
              started["input_evidence"] == prepared["input_evidence"] == done["input_evidence"] and
              done["output_evidence"] == [b1["business"]["scan_key"], *prepared["output_evidence"]], "B1 receipt mismatch")
        team = prepare_inputs._scan_configuration(config).team
        batch = binding["batch_sha256"]
        check(b1["batch_sha256"] == batch and binding["leg"] == "soccer", "different batch or leg")
        bound = {**binding, "team": team, "input_set_sha256": b1["input_set_sha256"]}
        raw, entries = acquire.read_capture(repo_root=root, batch_sha256=batch, _connection=conn)
        scope = frozenexec._prepared_scope(conn, root, bound, raw, entries)
        check(scope.policy_interval_sha256 == b1["policy_interval_sha256"] and
              scope.config_sha256 == b1["config_sha256"] and asdict(scope.book_age_policy) == LIMITS, "policy mismatch")
        with frozenrun.plan_chain("soccer", repo_root=root, mirror_root=root / "docs/paper-sim/server-mirror",
                                  manifest_sha256=binding["manifest_sha256"], staging_root=root,
                                  _connection=conn) as chain:
            event = frozenexec._capture_event(conn, raw, batch)
            shared = frozenexec._denominator(bound, chain.as_mapping(), event, raw, entries, scope)
            stored_shared = "input_set_sha256" in binding
            original = shared if stored_shared else frozenexec._denominator(binding, chain.as_mapping(), event, raw, entries)
            check(original == sealed and frozenexec._digest(original) == receipt["denominator_sha256"],
                  "stored denominator differs from its originals")

        view = prepare._capture_view(batch, raw, entries)
        for target, book in zip(raw["books"], shared["book_targets"], strict=True):
            observed = evaluate(view, target)
            check(observed["original_sha256"] == book["content_sha256"] and book["readback_status"] == "verified",
                  "book original mismatch")
            fresh = not (set(observed["gaps"]) - {"missing_edge", "locked_or_crossed"})
            check(book["within_registered_age"] == fresh and book["usable_for_decision"] is None and
                  (book["ladder_status"] == "two_sided") == (observed["bid"] is not None and observed["ask"] is not None),
                  "per-book age or depth mismatch")
        recorded = conn.execute("SELECT team, operation_key, scan_key, scan_payload_sha256 FROM papersim.scan_runs "
                                "WHERE scan_id=%s", (done["scan_id"],)).fetchone()
        check(recorded == (team, key, b1["business"]["scan_key"], b1["business"]["scan_payload_sha256"]), "scan mismatch")
        counts = conn.execute("SELECT (SELECT count(*) FROM papersim.candidates WHERE scan_id=%s), "
                              "(SELECT count(*) FROM papersim.entries JOIN papersim.candidates USING(candidate_id) WHERE scan_id=%s), "
                              "(SELECT count(*) FROM papersim.bankroll_events WHERE scan_id=%s)", (done["scan_id"],) * 3).fetchone()
        slots, = conn.execute("SELECT count(*) FROM papersim.command_run_events WHERE command='d1-register-slot' "
                              "AND phase='SUCCEEDED' AND occurred_at <= greatest(%s::timestamptz,%s)",
                              (receipt["occurred_at"], done["occurred_at"])).fetchone()
        reg = pg.read_command_run_event(conn, "d1:interval-binding:v1:" + scope.policy_interval_sha256, 1, "SUCCEEDED")
        return {"scope": raw["scope"], "decision_as_of": shared["decision_as_of"], "batch_sha256": batch,
                "archive_manifest_sha256": binding["manifest_sha256"], "preparation": asdict(scope),
                "policy_registered_at": reg["occurred_at"].isoformat(), "b1_operation": key, "scan_id": done["scan_id"],
                "scan_commit": done["code_commit"], "scan_at": done["occurred_at"].isoformat(),
                "business_rows": dict(zip(("candidates", "entries", "cash_events"), counts, strict=True)),
                "stored_preflight_receipt_sha256": receipt_sha, "stored_denominator_sha256": receipt["denominator_sha256"],
                "stored_preflight_at": receipt["occurred_at"], "stored_preflight_status": receipt["status"],
                "stored_preflight_bound_preparation": stored_shared, "stored_readback": receipt["readback"],
                "coverage_with_preparation": shared["coverage"], "remaining_with_preparation": shared["missing"],
                "formal_slots_by_receipt_time": slots, "child_started": receipt["child_started"], "day_credit": receipt["day_credit"]}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--study-root", required=True, type=Path)
    parser.add_argument("--shadow-root", required=True, type=Path)
    args = parser.parse_args()
    study, shadow = args.study_root.resolve(), args.shadow_root.resolve()
    check(pg.read_instance(study)["instance_id"] != pg.read_instance(shadow)["instance_id"], "expected separate instances")
    report = {
        "earlier_research": read(study, "fx44-research-epl-20261201T0442-b1",
                                 "7c1ccabe687574d771206067759b32b39b2be9edc7cfeec774eb3f8697fc81d1"),
        "engineering_shadow": read(shadow, "m2-d1-engineering-epl-20261201T083916-b1",
                                   "64dbdc34e2a1575728bc08a4656a0c8ca8e8bcd4cde28280a7f2ce6b2d3c9079"),
    }
    print(json.dumps(report, indent=2, sort_keys=True, allow_nan=False))
