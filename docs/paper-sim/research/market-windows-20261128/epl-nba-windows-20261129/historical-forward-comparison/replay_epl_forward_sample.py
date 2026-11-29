"""Recompute three EPL forward samples from the bundled exports using the standard library."""
import gzip
from collections import Counter
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from hashlib import sha256
import json
from pathlib import Path
import sys


BUNDLE_NAME = "epl-forward-sample-20261128.json.gz"
BUNDLE_SHA256 = "afbbf5d63dcc44ed8b9ef82eb358547600508df496997b1a4d1dfce03d80baf8"
NAMESPACE = "papersim/euro-soccer-study/v1"


def require(condition, detail):
    if not condition:
        raise ValueError(detail)


def digest(raw):
    return sha256(raw).hexdigest()


def stamp(text):
    result = datetime.fromisoformat(text.replace("Z", "+00:00"))
    require(result.utcoffset() == timedelta(0), "UTC timestamp required")
    return result


def receipt(blobs, receipt_hash, method, endpoint):
    row = blobs[receipt_hash]
    request = row["request"]
    encoded = json.dumps(request, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()
    require((row["namespace"], row["request_key"]) ==
            (NAMESPACE, NAMESPACE+"/requests/"+digest(encoded)), "request digest")
    require((request["method"], request["url"]) == (method, endpoint), "request binding")
    require(stamp(row["requested_at"]) <= stamp(row["received_at"]), "receipt chronology")
    return row


def checked_levels(raw):
    prices = []
    for level in raw:
        price = Decimal(level["price"])
        size = Decimal(level["size"])
        require(price.is_finite() and 0 < price < 1 and size.is_finite() and size >= 0, "invalid level")
        if size > 0:
            prices.append(price)
    return prices


def check_books(contracts, books, received, kickoff):
    expected = {(c["condition"], token) for c in contracts for token in c["tokens"].values()}
    count = sum(len(c["tokens"]) for c in contracts)
    require(count > 0 and count == len({t for _, t in expected}), "ambiguous token")
    require(isinstance(books, list) and len(books) == len(expected) and
            {(b["market"], b["asset_id"]) for b in books} == expected, "single-batch contract binding")
    begin = kickoff - timedelta(minutes=30)
    require(begin <= received < kickoff-timedelta(minutes=20), "receipt outside forward window")
    counts = Counter()
    for book in books:
        when = datetime(1970, 1, 1, tzinfo=UTC)+timedelta(milliseconds=int(book["timestamp"]))
        bids = checked_levels(book["bids"])
        asks = checked_levels(book["asks"])
        counts["before_window"] += when < begin
        counts["older_than_5m"] += when < received-timedelta(minutes=5)
        counts["after_reception"] += when > received
        counts["missing_bid"] += not bids
        counts["missing_ask"] += not asks
        counts["crossed_or_locked"] += bool(bids and asks and max(bids) >= min(asks))
    gaps = []
    if any(counts[k] for k in ("before_window", "older_than_5m", "after_reception")):
        gaps.append("book_outside_window_or_stale")
    if any(counts[k] for k in ("missing_bid", "missing_ask", "crossed_or_locked")):
        gaps.append("executable_levels_missing")
    return {"complete": not gaps, "gaps": gaps, "affected_directions": dict(counts)}


def as_sequence(value):
    return json.loads(value) if isinstance(value, str) else value


def check_terms(fixture, doc, blobs, kickoff):
    indexed = {c["market_id"]: c for c in doc["contracts"]}
    seen = set()
    references = {ref["receipt_sha256"]: ref for ref in doc["references"]}
    for event in fixture["gamma_event_projections"]:
        rhash = event["receipt_sha256"]
        recv = receipt(blobs, rhash, "GET", "https://gamma-api.polymarket.com/events/"+str(event["event_id"]))
        require(recv["body_sha256"] == event["body_sha256"] == references[rhash]["sha256"], "Gamma body binding")
        require(recv["received_at"] == references[rhash]["received_at"], "Gamma received time")
        require(kickoff-timedelta(minutes=30) <= stamp(recv["received_at"]) <= stamp(doc["received_at"]),
                "Gamma terms outside window")
        require(stamp(event["event_start_time"]) == kickoff, "event kickoff")
        for market in event["markets"]:
            mid = str(market["id"])
            require(mid not in seen, "duplicate market")
            seen.add(mid)
            c = indexed[mid]
            require(c["condition"] == market["conditionId"] and c["gamma_sha256"] == event["body_sha256"],
                    "market identity")
            require(stamp(market["gameStartTime"]) == kickoff, "market kickoff")
            require(c["terms_sha256"] == digest(market["description"].encode()) and
                    "first 90 minutes of regular play plus stoppage time" in " ".join(market["description"].casefold().split()),
                    "regulation terms")
            fee = market["feeSchedule"]
            require(market["feesEnabled"] is True and fee["takerOnly"] is True and fee["exponent"] == 1 and
                    Decimal(str(fee["rate"])) == Decimal(str(c["fee_rate"])), "fee terms")
            outcomes, tokens = as_sequence(market["outcomes"]), as_sequence(market["clobTokenIds"])
            require(len(set(outcomes)) == len(set(tokens)) == len(outcomes) == len(tokens) == 2 and
                    c["tokens"] == dict(zip(outcomes, tokens, strict=True)), "outcome/token binding")
            require(market["active"] is True and market["closed"] is False and market.get("archived") is not True and
                    market["acceptingOrders"] is True and market["enableOrderBook"] is True, "market availability")
    require(seen == set(indexed), "unverified contract terms")


def check_sample(fixture, blobs):
    envelope = blobs[fixture["study_envelope_sha256"]]
    doc = envelope["document"]
    fields = [doc[key] for key in ("league", "fixture_id", "home_id", "away_id", "kickoff", "slot")]
    require(envelope["key"] == "operating-market-windows-v1/"+"/".join(fields) and
            (doc["league"], doc["fixture_id"], doc["slot"], doc["kickoff"]) ==
            ("epl", fixture["fixture_id"], "forward", fixture["kickoff"]), "official fixture binding")
    kickoff = stamp(doc["kickoff"])
    mid = kickoff-timedelta(minutes=25)
    check_terms(fixture, doc, blobs, kickoff)
    early = receipt(blobs, fixture["book_receipt_sha256"], "POST", "https://clob.polymarket.com/books")
    early_time = stamp(early["received_at"])
    req_tokens = [t["token_id"] for t in early["request"]["body"]]
    doc_tokens = [t for c in doc["contracts"] for t in c["tokens"].values()]
    require(sorted(req_tokens) == sorted(doc_tokens) and len(set(req_tokens)) == len(req_tokens),
            "official request token set")
    require(early["body_sha256"] == doc["book_sha256"] and early["received_at"] == doc["received_at"] and
            early_time < mid and any(r["receipt_sha256"] == fixture["book_receipt_sha256"] and
            r["sha256"] == doc["book_sha256"] and r["received_at"] == doc["received_at"] for r in doc["references"]),
            "official response binding")
    official = check_books(doc["contracts"], blobs[early["body_sha256"]], early_time, kickoff)
    require((official["complete"], official["gaps"]) == (doc["complete"], doc["gaps"]), "official result")
    official.update(first_received_utc=early["received_at"], body_sha256=early["body_sha256"])

    later = []
    for row in sorted(fixture["later_responses"], key=lambda r: (stamp(r["first_received_utc"]), r["body_sha256"])):
        when = stamp(row["first_received_utc"])
        require(when >= mid, "post-midpoint comparison")
        later.append(row | check_books(doc["contracts"], blobs[row["body_sha256"]], when, kickoff))
    require(len({r["body_sha256"] for r in later}) == len(later), "duplicate operating response")
    first = next(r for r in later if stamp(r["first_received_utc"]) >= mid)
    after_eight = next(r for r in later if stamp(r["first_received_utc"]) >= mid+timedelta(seconds=8))
    return {"fixture_id": fixture["fixture_id"], "home": fixture["home"], "away": fixture["away"],
            "contracts": len(doc["contracts"]), "directions": len(doc_tokens), "early": official,
            "first_after_midpoint": first, "first_after_timer_second_08": after_eight,
            "eligible_batches": len(later), "eligible_batches_complete": sum(r["complete"] for r in later)}


def main(path):
    raw = path.read_bytes()
    require(digest(raw) == BUNDLE_SHA256, "published archive digest")
    table = json.loads(gzip.decompress(raw))
    blobs = {}
    for key, value in table["raw_utf8_by_sha256"].items():
        require(digest(value.encode()) == key, "original byte digest")
        blobs[key] = json.loads(value)
    results = [check_sample(f, blobs) for f in table["fixtures"]]
    print(json.dumps({"archive_sha256": digest(raw), "fixtures": results,
                      "early_complete": sum(f["early"]["complete"] for f in results),
                      "midpoint_first_complete": sum(f["first_after_midpoint"]["complete"] for f in results),
                      "second_08_first_complete": sum(f["first_after_timer_second_08"]["complete"] for f in results),
                      "all_later_complete": sum(f["eligible_batches_complete"] for f in results),
                      "all_later": sum(f["eligible_batches"] for f in results)}, indent=2))


if __name__ == "__main__":
    main(Path(sys.argv[1]) if len(sys.argv) > 1 else Path(__file__).with_name(BUNDLE_NAME))
