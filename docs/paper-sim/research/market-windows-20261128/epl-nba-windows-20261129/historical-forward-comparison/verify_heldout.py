"""Replay each prespecified EPL fixture using the original receipts and the published rules."""
import argparse
from collections import Counter
from datetime import timedelta
import gzip
import importlib.util
import json
from pathlib import Path


HERE = Path(__file__).resolve().parent
WEEK = "coverage-2026-W48-20261129T1420Z.json"
WEEK_SHA = "59eaacb51e25e95d0fd46dbd62cd77e40feff9168a2bff421e7dae05bce2bdb5"
BUNDLE = "epl-forward-heldout-20261129.json.gz"
BUNDLE_SHA = "59199de4bd3fabef41378a58e993a883ec2fe1497c83261dd81840ddb4a4ca0b"
DEVELOPMENT = {"5795530", "5795531", "5795532"}
SELECTIONS = ("research", "midpoint", "timer_second_08")


def load_rules(path):
    spec = importlib.util.spec_from_file_location("epl_forward_rules", path)
    rules = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(rules)
    return rules


def read_week(path, cohort, rules):
    raw = path.read_bytes()
    rules.require(rules.digest(raw) == WEEK_SHA == cohort["coverage_sha256"], "published week digest")
    table = json.loads(raw)
    study = table["leagues"]["epl"]
    rows = {row["fixture_id"]: row for row in table["new_windows"]
            if row["league"] == "epl" and row["slot"] == "forward" and row["book_sha256"]}
    fixed = {row["fixture_id"]: row for row in cohort["sealed_forward"]}
    rules.require(rows == fixed and len(rows) + len(DEVELOPMENT) == study["books_received"]["forward"]
                  and study["same_batch_complete"]["forward"] == 0, "weekly held-out cohort")
    rules.require(set(rows) == set(cohort["remaining_fixtures"]) and set(rows).isdisjoint(DEVELOPMENT)
                  and set(cohort["previously_considered"]) == DEVELOPMENT and len(rows) == 5,
                  "held-out fixture IDs")
    return fixed


def replay_batch(rules, doc, blobs, row):
    books = blobs[row["body_sha256"]]
    when = rules.stamp(row["first_received_utc"])
    kickoff = rules.stamp(doc["kickoff"])
    result = rules.check_books(doc["contracts"], books, when, kickoff)
    # Per-direction calls to the published validator avoid counting one token twice.
    gaps = [rules.check_books([{"condition": book["market"], "tokens": {"one": book["asset_id"]}}],
                              [book], when, kickoff)["gaps"] for book in books]
    market = {c["condition"]: c for c in doc["contracts"]}
    missing = Counter()
    for book, reasons in zip(books, gaps, strict=True):
        if "executable_levels_missing" in reasons:
            contract = market[book["market"]]
            missing[f"{contract['kind']} {contract['line']}"] += 1
    return row | result | {
        "nonexecutable_directions_by_market_and_line": dict(sorted(missing.items())),
        "fresh_directions": sum("book_outside_window_or_stale" not in g for g in gaps),
        "executable_directions": sum("executable_levels_missing" not in g for g in gaps),
        "fresh_executable_directions": sum(not g for g in gaps),
    }


def replay_fixture(rules, fixture, fixed, blobs):
    rules.require(fixed["slot_record_sha256"] == fixture["study_envelope_sha256"], "weekly study seal")
    envelope = blobs[fixed["slot_record_sha256"]]
    doc = envelope["document"]
    fields = [doc[k] for k in ("league", "fixture_id", "home_id", "away_id", "kickoff", "slot")]
    rules.require(envelope["key"] == "operating-market-windows-v1/" + "/".join(fields)
                  and (doc["league"], doc["fixture_id"], doc["slot"], doc["kickoff"]) ==
                  ("epl", fixture["fixture_id"], "forward", fixture["kickoff"]), "study fixture")
    kickoff = rules.stamp(doc["kickoff"])
    middle = kickoff - timedelta(minutes=25)
    rules.require(sorted(event["receipt_sha256"] for event in fixture["gamma_event_projections"])
                  == sorted(fixed["terms_receipt_sha256s"]), "weekly Gamma receipts")
    rules.check_terms(fixture, doc, blobs, kickoff)
    rules.require(fixture["book_receipt_sha256"] == fixed["book_receipt_sha256"], "weekly book receipt")
    book = rules.receipt(blobs, fixture["book_receipt_sha256"], "POST", "https://clob.polymarket.com/books")
    tokens = sorted(t for c in doc["contracts"] for t in c["tokens"].values())
    rules.require(sorted(r["token_id"] for r in book["request"]["body"]) == tokens, "research request")
    rules.require(book["body_sha256"] == doc["book_sha256"] == fixed["book_sha256"]
                  and book["received_at"] == doc["received_at"] == fixed["received_at"]
                  and rules.stamp(book["received_at"]) < middle
                  and any(r["sha256"] == book["body_sha256"] and r["received_at"] == book["received_at"]
                          and r["receipt_sha256"] == fixed["book_receipt_sha256"] for r in doc["references"]),
                  "research receipt binding")
    original = replay_batch(rules, doc, blobs, {"body_sha256": book["body_sha256"],
                                                "first_received_utc": book["received_at"]})
    rules.require(original["gaps"] == doc["gaps"] == fixed["gaps"]
                  and original["complete"] == doc["complete"] == fixed["complete"], "weekly result")
    later = sorted(fixture["later_responses"], key=lambda r: (rules.stamp(r["first_received_utc"]), r["body_sha256"]))
    rules.require(len({r["body_sha256"] for r in later}) == len(later), "distinct responses")
    rules.require(all(rules.stamp(r["first_received_utc"]) >= middle for r in later), "post-midpoint sample")
    audited = [replay_batch(rules, doc, blobs, row) for row in later]
    def first(offset):
        start = middle + timedelta(seconds=offset)
        return next((r for r in audited if rules.stamp(r["first_received_utc"]) >= start), None)
    return {
        "fixture_id": fixture["fixture_id"], "home": fixture["home"], "away": fixture["away"],
        "kickoff_utc": fixture["kickoff"], "directions": len(tokens), "terms_verified": len(doc["contracts"]),
        "eligible_batches": len(audited), "eligible_complete": sum(r["complete"] for r in audited),
        "post_midpoint_nonexecutable_patterns": [
            {"batches": count, "directions_by_market_and_line": dict(pattern)}
            for pattern, count in sorted(Counter(
                tuple(r["nonexecutable_directions_by_market_and_line"].items()) for r in audited
            ).items())
        ],
        "research": original, "midpoint": first(0), "timer_second_08": first(8),
    }


def verify(bundle_path, week_path, rules):
    raw = bundle_path.read_bytes()
    rules.require(rules.digest(raw) == BUNDLE_SHA, "published held-out archive digest")
    bundle = json.loads(gzip.decompress(raw))
    rules.require(bundle["format"] == "epl-forward-heldout-v1", "archive format")
    fixed = read_week(week_path, bundle["cohort"], rules)
    blobs = {}
    for key, value in bundle["raw_utf8_by_sha256"].items():
        rules.require(rules.digest(value.encode()) == key, "wire byte digest")
        blobs[key] = json.loads(value)
    sample = bundle["fixtures"]
    rules.require(len(sample) == len(fixed) and {f["fixture_id"] for f in sample} == fixed.keys(), "fixture rows")
    rows = [replay_fixture(rules, f, fixed[f["fixture_id"]], blobs) for f in sample]
    return {"archive_sha256": BUNDLE_SHA, "fixtures": rows, "denominator": len(rows),
            "matched": {name: sum(r[name] is not None for r in rows) for name in SELECTIONS},
            "complete": {name: sum(bool(r[name] and r[name]["complete"]) for r in rows) for name in SELECTIONS},
            "all_eligible_batches": sum(r["eligible_batches"] for r in rows),
            "all_eligible_complete": sum(r["eligible_complete"] for r in rows)}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--bundle", type=Path, default=HERE / BUNDLE)
    parser.add_argument("--week", type=Path, default=HERE.parents[1] / WEEK)
    parser.add_argument("--rules", type=Path, default=HERE / "replay_epl_forward_sample.py")
    args = parser.parse_args()
    print(json.dumps(verify(args.bundle, args.week, load_rules(args.rules)), indent=2))
