"""Reconcile the five November 29 forward captures with the original archived book bytes."""

from collections import Counter
from datetime import datetime
from hashlib import sha256
import json
from pathlib import Path

from polymarket_alpha_lab.papersim.basketball_study.book_archive import RetainedBook
from polymarket_alpha_lab.papersim.football_evidence import collect as forward
from polymarket_alpha_lab.papersim.store_psycopg import connect_sports_paper_peer


HERE = Path(__file__).resolve().parent
CASES = HERE / "2026-11-29-retained-quote-batches.json"


def same_market_batch(raw, contracts):
    body = forward.feed.pm._decode_json(raw)
    if not isinstance(body, list) or not all(isinstance(book, dict) for book in body):
        return None
    identifiers = {book.get("asset_id"): book.get("market") for book in body}
    return body if len(identifiers) == len(body) and identifiers == contracts else None


def replay(connection, case):
    observed, first, kickoff = (datetime.fromisoformat(case[key]) for key in
                                ("capture_at_utc", "fixture_source_received_utc", "kickoff_utc"))
    rows = connection.execute("""
        SELECT c.token_id, c.condition_id, count(*) AS observations,
               bool_and(o.ask_price IS NULL AND o.book_observed_at IS NULL
                        AND o.evidence->>'book_received_at' IS NULL
                        AND o.evidence->>'token_id' = c.token_id
                        AND o.evidence->>'condition_id' = c.condition_id) AS original_gap
        FROM football_notify.football_forward_observation o
        JOIN football_notify.football_forward_contract c USING (fixture_key, fixture_revision, market_id, outcome)
        WHERE o.league = %s AND o.kickoff = %s AND o.observed_at = %s AND o.evidence->>'fixture_id' = %s
          AND (o.evidence->>'fixture_observed_at')::timestamptz = %s
        GROUP BY c.token_id, c.condition_id
    """, (case["league"], kickoff, observed, case["fixture_id"], first)).fetchall()
    contracts = {r["token_id"]: r["condition_id"] for r in rows}
    frequency = {r["token_id"]: r["observations"] for r in rows}
    if (len(rows) != len(contracts) or len(rows) != case["unique_contract_tokens"]
            or sum(frequency.values()) != case["observation_rows"] or not all(r["original_gap"] for r in rows)):
        raise ValueError("Original fixture, directions or observation counts disagree")

    responses = connection.execute("""
        SELECT response_sha256, first_received_at, raw_body FROM football_notify.paper_book_response
        WHERE first_received_at BETWEEN %s AND %s ORDER BY first_received_at, response_sha256
    """, (first, observed)).fetchall()
    matches = []
    for response in responses:
        raw = bytes(response["raw_body"])
        if sha256(raw).hexdigest() != response["response_sha256"]:
            raise ValueError("Archived body digest mismatch")
        body = same_market_batch(raw, contracts)
        if body is not None:
            matches.append((response, body))
    if len(responses) != case["archived_public_bodies_in_precise_interval"] or len(matches) != 1:
        raise ValueError("Expected exactly one matching batch in the original capture interval")
    response, body = matches[0]
    received = response["first_received_at"]
    if (response["response_sha256"] != case["batch_sha256"] or len(response["raw_body"]) != case["batch_bytes"]
            or received != datetime.fromisoformat(case["batch_first_received_utc"]) or not first <= received <= observed < kickoff):
        raise ValueError("The batch differs from the one registered at capture time")

    directions, observations = Counter(), Counter()
    for index, book in enumerate(body):
        token = book["asset_id"]
        earliest = first - forward.feed.BOOK_AGE
        retained = RetainedBook(book, response["response_sha256"], index)
        quote = forward._quote(contracts[token], token, retained, received, kickoff, earliest)
        if quote != forward._quote(contracts[token], token, book, received, kickoff, earliest):
            raise ValueError("Retained and decoded copies of the same book produced different quotes")
        if quote is None:
            source_time = forward.feed.pm._parse_order_book(token, book).book_observed_at
            if source_time is not None and received - forward.feed.BOOK_AGE <= source_time <= received:
                raise ValueError("Price was rejected despite a valid source time")
            reason = "stale_or_missing_quote_time"
        elif quote["ask"] is None:
            reason = "no_ask"
        elif quote["entry_price"] is None:
            reason = "valid_ask_inadequate_registered_depth"
        else:
            reason = "valid_ask_and_registered_depth_entry"
        directions[reason] += 1
        observations[reason] += frequency[token]
    if directions != case["with_plain_payload_distinct_tokens"] or observations != case["with_plain_payload_observation_rows"]:
        raise ValueError("Replayed quote counts differ from the published receipt")
    return observations


def main():
    totals = Counter()
    cases = json.loads(CASES.read_bytes())
    with connect_sports_paper_peer(read_only=True) as connection, connection.transaction():
        connection.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
        for case in cases:
            totals.update(replay(connection, case))
    print(json.dumps({"fixtures": len(cases), "observation_rows": sum(totals.values()), "outcomes": totals}, sort_keys=True))


if __name__ == "__main__":
    main()
