"""Read the first natural paper position and verify its original public response."""

import argparse
from datetime import datetime, UTC
from decimal import Decimal
import hashlib
import json
import sys
from pathlib import Path


def snapshot(conn, since, account, archive, feed):
    summary = conn.execute("""
        SELECT count(*) AS count, min(first_received_at) AS first_at
        FROM football_notify.paper_book_response WHERE first_received_at >= %s
    """, (since,)).fetchone()
    raw_sample = None
    if summary["count"]:
        row = conn.execute("""
            SELECT raw_body, response_sha256, first_received_at FROM football_notify.paper_book_response
            WHERE first_received_at >= %s ORDER BY first_received_at, response_sha256 LIMIT 1
        """, (since,)).fetchone()
        raw = bytes(row["raw_body"])
        computed = hashlib.sha256(raw).hexdigest()
        if computed != row["response_sha256"]:
            raise ValueError("raw_response_digest_mismatch")
        payload = feed.pm._decode_json(raw)
        raw_sample = {"kind": "first_public_response", "received_at_utc": row["first_received_at"].isoformat(),
                      "raw_bytes": len(raw), "response_sha256": computed, "matches_stored_digest": True,
                      "returned_books": len(payload) if isinstance(payload, list) else 1}
    result = {"deployment_completed_at_utc": since.isoformat(),
              "observed_at_utc": conn.execute("SELECT transaction_timestamp() AS t").fetchone()["t"].isoformat(),
              "distinct_raw_responses_received": summary["count"], "raw_response_sample": raw_sample}
    row = conn.execute("""
        SELECT count(*) OVER () AS entry_count, sport, opened_at, observed_at, kickoff, price, stake_fen,
               fee_rate, settlement_evidence AS evidence
          FROM football_notify.sports_portfolio_position WHERE restart_key=%s AND opened_at >= %s
          ORDER BY opened_at, round_key, round_order LIMIT 1
    """, (account, since)).fetchone()
    if row is None:
        return result | {"formal_positions_since_deployment": 0, "first_natural_position": None,
                         "status": "waiting_for_first_natural_position"}
    signal = row["evidence"]["signal"]
    book, wire_size = archive.readback(conn, signal, feed.pm._decode_json)
    direct = feed.paper_pricing.book_evidence(book, token_id=signal["book_token_id"],
                                             condition_id=signal["book_condition_id"], observed_at=row["observed_at"])
    if (signal.get("price_basis") != "best_ask" or direct["book_snapshot_sha256"] != signal["book_snapshot_sha256"]
            or Decimal(direct["best_ask_price"]) != row["price"]
            or Decimal(direct["best_ask_size"]) != Decimal(signal["best_ask_size"])):
        raise ValueError("position_best_ask_evidence_mismatch")
    coverage = row["evidence"]["best_ask_coverage"]
    price = row["price"]
    verified_coverage = feed.paper_pricing.best_ask_coverage(
        signal, price=price, fee_per_share=row["fee_rate"] * price * (1 - price), stake_fen=row["stake_fen"],
        token_id=signal["book_token_id"], condition_id=signal["book_condition_id"], observed_at=row["observed_at"])
    if coverage["status"] not in {"sufficient", "insufficient"} or coverage["status"] != verified_coverage["status"]:
        raise ValueError("position_best_ask_coverage_mismatch")
    first = {
        "sport": row["sport"], "league": row["evidence"]["fixture"]["league"],
        "opened_at_utc": row["opened_at"].isoformat(), "book_observed_at_utc": row["observed_at"].isoformat(),
        "kickoff_utc": row["kickoff"].isoformat(), "amount_cny": str(Decimal(row["stake_fen"]).scaleb(-2)),
        "price_basis": signal["price_basis"], "entry_price": str(price), "best_ask_price": signal["best_ask_price"],
        "best_ask_size": signal["best_ask_size"], "capacity_group": coverage["status"],
        "book_snapshot_sha256": signal["book_snapshot_sha256"], "book_response_sha256": signal["book_response_sha256"],
        "batch_index": signal["book_response_index"], "wire_bytes": wire_size, "both_digests_recomputed": True,
        "best_ask_price_size_and_capacity_recomputed": True,
    }
    return result | {"formal_positions_since_deployment": row["entry_count"], "first_natural_position": first,
                     "status": "first_natural_position_verified"}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--runtime-scripts", type=Path, required=True)
    parser.add_argument("--since", required=True, type=datetime.fromisoformat)
    args = parser.parse_args()
    if args.since.utcoffset() is None:
        parser.error("--since requires a UTC offset")
    sys.path.insert(0, str(args.runtime_scripts.resolve(strict=True)))
    import football_feed as feed
    import football_store
    import paper_book_archive as archive
    import sports_portfolio

    with football_store.connect(read_only=True) as db:
        db.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
        if db.execute("SHOW transaction_read_only").fetchone()["transaction_read_only"] != "on":
            raise ValueError("read_only_transaction_required")
        result = snapshot(db, args.since.astimezone(UTC), sports_portfolio.RESTART_KEY, archive, feed)
    print(json.dumps(result, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
