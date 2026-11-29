"""Replay the NCAA women's winner descriptions and single-batch quotes from retained raw bytes."""

import argparse
from collections import Counter
from contextlib import closing
from datetime import datetime
from hashlib import sha256
import json
from pathlib import Path
import re

from verify_partial_week import check_equal, original
from polymarket_alpha_lab.papersim import operating_sports_capture as capture
from polymarket_alpha_lab.papersim import sports_capture_windows as windows
from polymarket_alpha_lab.papersim.euro_soccer_store import ArchivedResponse
from polymarket_alpha_lab.papersim.store_psycopg import connect_managed


HERE = Path(__file__).resolve().parent
DATE_TEXT = r"[A-Z][a-z]+, [A-Z][a-z]+ [0-9]{1,2}, [0-9]{4}"
FALLBACK = (
    r"If this market's outcome was definitively determined under its rules by the listed resolution sources "
    r"before abandonment, that outcome will stand\. Otherwise, the following no-result provisions apply\. "
    r"If the game is canceled, does not start by " + DATE_TEXT +
    r", 11:59 PM ET, or is abandoned with no official result by that time, this market will resolve 50-50\."
)


def receipt(db, ref):
    value = json.loads(original(db, ref["receipt_sha256"]))
    check_equal((value["body_sha256"], value["received_at"]), (ref["sha256"], ref["received_at"]), "receipt binding")
    return value


def verify(contract, event, market):
    outcomes = json.loads(market["outcomes"])
    check_equal(dict(zip(outcomes, json.loads(market["clobTokenIds"]), strict=True)), contract["tokens"],
                "outcome labels and both tokens")
    check_equal(market["conditionId"], contract["condition"], "market identity")
    text = market["description"]
    check_equal(event["description"], text, "whole event and market descriptions")
    check_equal(sha256(text.encode()).hexdigest(), contract["terms_sha256"], "sealed terms")
    check_equal((market["sportsMarketType"], market["fallbackResolutionType"], market["resolutionMechanism"]),
                ("moneyline", "equal_split", "oracle"), "metadata")
    first = (r"In the upcoming CWBB game between " + re.escape(outcomes[0]) + " and " + re.escape(outcomes[1])
             + r", originally scheduled for " + DATE_TEXT + r" at [0-9]{1,2}:[0-9]{2} [AP]M ET "
             + r"\(as of creation of the first market related to the event\):")
    paragraphs = [line for line in text.splitlines() if line.strip()]
    if len(paragraphs) != 2 or not re.fullmatch(first, paragraphs[0]) or not re.fullmatch(FALLBACK, paragraphs[1]):
        raise ValueError("Original text differs from the two registered fixture and fallback paragraphs")


def inspect(db, doc):
    contract, = doc["contracts"]
    refs = {ref["sha256"]: ref for ref in doc["references"]}
    event_ref = refs[contract["gamma_sha256"]]
    event = json.loads(original(db, event_ref["sha256"]))
    event_receipt = receipt(db, event_ref)
    check_equal(event_receipt["request"], capture._request(capture.pm.GAMMA_EVENTS_URL + "/" + str(event["id"]), None),
                "original event request")
    market, = [row for row in event["markets"] if str(row["id"]) == contract["market_id"]]
    verify(contract, event, market)
    book_ref = refs[doc["book_sha256"]]
    book_request = receipt(db, book_ref)
    wanted = [{"token_id": token} for token in sorted(contract["tokens"].values())]
    check_equal(book_request["request"], capture._request(capture.pm.CLOB_BASE_URL + "/books", wanted), "book request")
    raw = original(db, book_ref["sha256"])
    received = datetime.fromisoformat(book_ref["received_at"])
    tip = datetime.fromisoformat(doc["kickoff"])
    check_equal(received, datetime.fromisoformat(doc["received_at"]), "window closed at batch receipt")
    for ref in (event_ref, book_ref):
        check_equal(windows.capture_window(tip, datetime.fromisoformat(ref["received_at"])), doc["slot"], "same window")
    if datetime.fromisoformat(event_ref["received_at"]) > received:
        raise ValueError("event metadata arrived after the batch")
    response = ArchivedResponse(json.loads(raw), received, doc["book_sha256"], raw, book_ref["receipt_sha256"])
    gaps = capture.validate_batch(doc["contracts"], response, tip, doc["slot"])
    check_equal(sorted(gaps | {"contract_identity_or_rules_unverified", "match_winner_missing"}), doc["gaps"],
                "separate price and terms checks")
    return market, frozenset(gaps)


def check_later(db, sample, market, kickoff, fixture):
    check_equal(fixture, sample["official_fixture"], "same official fixture")
    prior_raw = original(db, sample["prior_gamma_sha256"])
    prior_receipt = json.loads(original(db, sample["prior_gamma_receipt"]))
    check_equal(prior_receipt["body_sha256"], sample["prior_gamma_sha256"], "identified pregame Gamma receipt")
    previous, = [item for item in json.loads(prior_raw)["markets"] if str(item["id"]) == sample["public_market_id"]]
    check_equal((previous["description"], previous["conditionId"]), (market["description"], market["conditionId"]),
                "selected pregame comparison")
    check_equal(sha256(previous["description"].encode()).hexdigest(), sample["prior_description_sha256"], "pregame description")
    raw = original(db, sample["clob_sha256"])
    stamp = datetime.fromisoformat(sample["received_utc"])
    ref = {"sha256":sample["clob_sha256"], "receipt_sha256":sample["clob_receipt_sha256"],
           "received_at":sample["received_utc"]}
    stored = receipt(db, ref)
    check_equal(stored["request"], {"method":"GET","url":capture.pm.CLOB_BASE_URL + "/markets/" + market["conditionId"],
                                    "body":None}, "separate market metadata request")
    comparison = json.loads(raw)
    check_equal(comparison["condition_id"], market["conditionId"], "same condition")
    pairs = {row["outcome"]:row["token_id"] for row in comparison["tokens"]}
    check_equal(pairs, dict(zip(json.loads(market["outcomes"]), json.loads(market["clobTokenIds"]), strict=True)),
                "same directions and tokens")
    check_equal(comparison["description"].encode(), market["description"].encode(), "verbatim descriptions")
    if stamp <= datetime.fromisoformat(kickoff):
        raise ValueError("comparison expected to be received after game start")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--study-root", type=Path, required=True)
    args = parser.parse_args()
    report = json.loads((HERE / "coverage-2026-W48-intraday-20261129.json").read_bytes())
    evidence = json.loads((HERE / "cwbb-winner-terms-20261129.json").read_bytes())
    stats = Counter()
    market_ids = set()
    with closing(connect_managed(args.study_root)) as db:
        db.read_only = True
        cutoff = datetime.fromisoformat(report["operating_as_of_utc"])
        receipts = evidence["slot_record_sha256s"]
        digest = sha256("".join(k + "\n" for k in sorted(receipts)).encode()).hexdigest()
        check_equal(digest, report["leagues"]["cwbb"]["sorted_window_receipts_sha256"], "all published women's windows")
        by_market = {}
        for window_id in receipts:
            row = json.loads(original(db, window_id))["document"]
            if row["league"] != "cwbb" or datetime.fromisoformat(row["received_at"]) > cutoff:
                raise ValueError("window outside the published cohort")
            market, gaps = inspect(db, row)
            market_id = str(market["id"])
            market_ids.add(market_id)
            by_market[market_id] = market, row["kickoff"], row["fixture_id"]
            stats["windows_" + row["slot"]] += 1
            if gaps - {"book_outside_window_or_stale"}:
                raise ValueError("unexpected order-book validation outcome")
            stats["price_and_time_pass" if not gaps else "late_or_stale_price"] += 1
        stats["distinct_markets"] = len(market_ids)
        for sample in evidence["later_comparisons"]:
            check_later(db, sample, *by_market[sample["public_market_id"]])
        check_equal(dict(stats), evidence["counts"], "cohort totals")
    print(json.dumps(dict(stats), sort_keys=True))
    print("Two archived postgame comparisons matched the same condition, both outcome tokens and all description bytes.")


if __name__ == "__main__":
    main()
