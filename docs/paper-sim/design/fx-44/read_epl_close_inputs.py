"""Reproduce the FX-44 pregame input check with the retained research database.

Run from the checkout root with a Python environment containing the project dependencies.
    python -I -B docs/paper-sim/design/fx-44/read_epl_close_inputs.py --study-root STUDY_CHECKOUT

Only local, read-only transactions are used. The two closing and two lineup
documents below are fixed by SHA-256. No market collection or comparison runs.
"""

import argparse
from contextlib import closing
from datetime import datetime
from hashlib import sha256
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[4] / "src"))

from polymarket_alpha_lab.papersim import capture, euro_soccer_store, operating_sports_capture, prepare_capture
from polymarket_alpha_lab.papersim.adapters import polymarket
from polymarket_alpha_lab.papersim.d1compare import acquire
from polymarket_alpha_lab.papersim.store_psycopg import connect_managed


# The two complete English Premier League closing batches in the initial W48 verification.
DOCUMENTS = (
    ("8db87e7cdfa5bc7fcac7d141af9e6dd9826c0167dd51832bf97383bdf730d326",
     "5ab13ce537beeb7c045fb9594f6775387a872843b081c22fab757afa042061fd"),
    ("2f6ae8df54eb68f56e02cff705ee2d65dd526ad9089b08cde442280eac8742c1",
     "592d64497963b4a5f63d60e6493e7db631a0b42e6bf0f5a4e8372fd72fc79d68"),
)


def checked(condition):
    if not condition:
        raise ValueError("evidence_check_failed")


def document(conn, digest):
    row = acquire._snapshot(conn, digest)
    data = json.loads(row["content"])
    checked(row["kind"] == euro_soccer_store._DOCUMENT and row["source"] == euro_soccer_store._document_source(data["key"]))
    return euro_soccer_store._document(data["key"], row["content"])


def public_read(conn, document, digest):
    reference, = (row for row in document["references"] if row["sha256"] == digest)
    body = acquire._snapshot(conn, digest)
    receipt_row = acquire._snapshot(conn, reference["receipt_sha256"])
    receipt = json.loads(receipt_row["content"])
    request = receipt["request"]
    request_source = euro_soccer_store._NAMESPACE + "/requests/" + sha256(euro_soccer_store._encode(request)).hexdigest()
    checked(receipt_row["kind"] == euro_soccer_store._RECEIPT and body["kind"] == euro_soccer_store._RAW)
    checked(receipt["namespace"] == euro_soccer_store._NAMESPACE and receipt["body_sha256"] == digest)
    checked(receipt["request_key"] == receipt_row["source"] == request_source)
    checked(operating_sports_capture.MarketStore.validate_request(request["url"], request["body"]) == request)
    received = datetime.fromisoformat(receipt["received_at"])
    checked(datetime.fromisoformat(receipt["requested_at"]) <= received == receipt_row["fetched_at"])
    checked(datetime.fromisoformat(reference["received_at"]) == received)
    return json.loads(body["content"]), request, received, reference["receipt_sha256"]


def input_shape(call):
    try:
        call()
    except acquire.AcquisitionError as exc:
        return exc.code
    return "accepted"


def inspect_fixture(conn, root, closing_digest, lineup_digest):
    close = document(conn, closing_digest)
    lineup = document(conn, lineup_digest)
    identity = ("league", "fixture_id", "home_id", "away_id", "kickoff")
    checked(all(close[k] == lineup[k] for k in identity))
    checked(close["league"] == "epl" and close["slot"] == "closing" and close["complete"] and lineup["slot"] == "lineup")
    kickoff = datetime.fromisoformat(close["kickoff"])
    detail, match_request, detail_at, detail_receipt = public_read(conn, lineup, lineup["lineup_sha256"])
    game = detail["general"]
    checked(match_request["method"] == "GET" and str(game["matchId"]) == close["fixture_id"])
    checked(all(str(game[side + "Team"]["id"]) == close[side + "_id"] for side in ("home", "away")))
    checked(datetime.fromisoformat(game["matchTimeUTCDate"]) == kickoff and not game["started"] and not game["finished"])

    batch, book_request, received, book_receipt = public_read(conn, close, close["book_sha256"])
    checked(detail_at < received == datetime.fromisoformat(close["received_at"]) < kickoff)
    checked(book_request["method"] == "POST")
    books = {row["asset_id"]: row for row in batch}
    checked(len(books) == len(batch) == len(book_request["body"]))
    checked(books.keys() == {item["token_id"] for item in book_request["body"]})
    winner_contracts = [c for c in close["contracts"] if c["kind"] == "match_winner"]
    checked(sorted(contract["directions"][0] for contract in winner_contracts) == ["away", "draw", "home"])
    gamma_hash, = {c["gamma_sha256"] for c in winner_contracts}
    event, event_request, event_at, event_receipt = public_read(conn, close, gamma_hash)
    checked(event_request["method"] == "GET" and event_at <= received and datetime.fromisoformat(event["startTime"]) == kickoff)
    outcomes = {}
    for contract in winner_contracts:
        market, = (row for row in event["markets"] if row["id"] == contract["market_id"])
        parsed = polymarket._parse_market(market, expected_condition_id=contract["condition"])
        checked(parsed.game_start_at == kickoff and sha256(parsed.description.encode()).hexdigest() == contract["terms_sha256"])
        checked({"Yes": parsed.yes_token_id, "No": parsed.no_token_id} == contract["tokens"])
        prices = {}
        for side, token in contract["tokens"].items():
            raw = books[token]
            checked(raw["market"] == parsed.condition_id)
            clock = capture._d1_book_clock(raw["timestamp"])
            quote = capture._d1_book_prices(raw)
            checked(quote["bid"] is not None and quote["ask"] is not None and quote["bid"] < quote["ask"])
            classification, reason = capture._classify_odp_observation("CLOSE", clock, kickoff, received_at=received)
            checked(classification == "CLOSE" and reason is None)
            prices[side] = {"observed_at": clock.isoformat(), "bid": str(quote["bid"]), "ask": str(quote["ask"]),
                            "time_classification": classification}
        outcomes[contract["directions"][0]] = {
            "market_id": parsed.market_id, "rules_sha256": contract["terms_sha256"], "quotes": prices,
            "d1_question_supported": prepare_capture._soccer_proposition(event, parsed.question, "match_winner") is not None,
        }
    ids = [c["market_id"] for c in winner_contracts]
    conditions = [c["condition"] for c in winner_contracts]
    candidates = conn.execute("SELECT count(*) FROM papersim.candidates WHERE market_id = ANY(%s) "
                              "AND condition_id = ANY(%s) AND NOT is_legacy", (ids, conditions)).fetchone()[0]
    tested = {}
    for name, digest in (("closing_document", closing_digest), ("book_body", close["book_sha256"])):
        tested[name] = input_shape(lambda: acquire.read_capture(repo_root=root, batch_sha256=digest, _connection=conn))
    for name, request in (("book_request", book_request), ("event_request", event_request)):
        tested[name] = input_shape(lambda: acquire._request_fields(request["url"]))
    return {
        "fixture_id": close["fixture_id"], "fixture": event["title"], "kickoff_utc": kickoff.isoformat(),
        "originals": {"closing_document": closing_digest, "lineup_document": lineup_digest,
                      "fixture_detail": lineup["lineup_sha256"], "fixture_detail_receipt": detail_receipt,
                      "event": gamma_hash, "event_receipt": event_receipt,
                      "book": close["book_sha256"], "book_receipt": book_receipt},
        "prematch_fixture_detail_received_utc": detail_at.isoformat(), "event_received_utc": event_at.isoformat(),
        "batch_received_utc": received.isoformat(), "contracts_in_original_slot": len(close["contracts"]),
        "tokens_in_original_batch": len(books), "verified_match_winner_markets": outcomes,
        "d1_capture_input_checks": tested, "matching_nonlegacy_b1_candidates_in_this_store": candidates,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--study-root", type=Path, required=True)
    args = parser.parse_args()
    with closing(connect_managed(args.study_root)) as conn, conn.transaction():
        conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
        checked(conn.execute("SELECT current_setting('transaction_read_only')").fetchone() == ("on",))
        results = [inspect_fixture(conn, args.study_root, *pair) for pair in DOCUMENTS]
    report = {
        "scope": "Read-only field verification of archived English Premier League match-winner inputs for FX-44.",
        "selection": "The two complete English Premier League closing batches in the published partial W48 count.",
        "interpretation": [
            "The independent fixture detail, Gamma gameStartTime and original CLOB token clocks bind kickoff and quote time.",
            "Each YES and NO row checks only the OD-P time condition. The original saved B1 decision would identify its bought side.",
            "The research evidence contains a batch POST and an event-by-ID GET. D1 expects individual book GETs and its tagged discovery request receipts.",
            "The managed readback checks each digest under its actual stored type. A D1 batch requires its own manifest and registered input receipts.",
        ],
        "formal_standard_c_rows_added": 0,
        "formal_parallel_days_added": 0,
        "fixtures": results,
    }
    print(json.dumps(report, allow_nan=False, ensure_ascii=False, indent=2, sort_keys=True))


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        # The exception message can contain private connection parameters.
        print("Readback failed (" + type(exc).__name__ + ").", file=sys.stderr)
        sys.exit(1)
