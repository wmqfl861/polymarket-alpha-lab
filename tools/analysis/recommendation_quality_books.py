"""Recover the two sides of a historical focus quote from one retained CLOB response."""

from datetime import datetime, timedelta
from decimal import Decimal, InvalidOperation
from hashlib import sha256
import json
import re

from polymarket_alpha_lab.papersim import gates, sports_paper_pricing
from polymarket_alpha_lab.papersim.adapters import polymarket as pm
from polymarket_alpha_lab.papersim.basketball_study.public_data import stamp


AGES = {"football": timedelta(minutes=5), "basketball": timedelta(minutes=2)}


def market_quote(connection, evidence, submitted_at):
    """Return a contemporaneous benchmark, independently of scores and contract payouts."""
    selected_token = evidence.get("token_id")
    condition = evidence.get("condition_id")
    digest = evidence.get("book_response_sha256")
    result = {"basis": "missing", "probability": None, "provenance": "unproved",
              "stored_probability": evidence.get("market_probability")}

    def missing(reason):
        return result | {"reason": reason}

    if not isinstance(digest, str) or not re.fullmatch("[0-9a-f]{64}", digest):
        return missing("response_reference_missing")
    row = connection.execute("""
        SELECT raw_body, first_received_at FROM football_notify.paper_book_response
        WHERE response_sha256=%s
    """, (digest,)).fetchone()
    if row is None:
        return missing("retained_response_missing")
    body = bytes(row["raw_body"])
    if sha256(body).hexdigest() != digest:
        return missing("response_digest_mismatch")
    received = row["first_received_at"]
    at = stamp(submitted_at.isoformat() if isinstance(submitted_at, datetime) else submitted_at)
    kickoff = stamp(evidence.get("kickoff"))
    valid_until = stamp(evidence.get("valid_until"))
    age = AGES.get(evidence.get("sport"))
    if not at or not kickoff or not age or not valid_until:
        return missing("fixture_or_submission_clock_missing")
    if received > at or at >= kickoff:
        return missing("response_or_kickoff_clock_conflict")
    try:
        decoded = json.loads(body)
    except (UnicodeDecodeError, ValueError):
        return missing("invalid_retained_response")
    ix = evidence.get("book_response_index")
    if type(ix) is not int:
        return missing("selected_index_missing")
    if isinstance(decoded, dict) and ix == -1:
        selected, books = decoded, [decoded]
    elif isinstance(decoded, list) and 0 <= ix < len(decoded):
        selected, books = decoded[ix], decoded
    else:
        return missing("selected_index_mismatch")
    if (not selected_token or not condition or not isinstance(selected, dict)
            or (evidence.get("book_token_id"), evidence.get("book_condition_id")) != (selected_token, condition)
            or (selected.get("asset_id"), selected.get("market")) != (selected_token, condition)):
        return missing("selected_token_condition_mismatch")
    same_market = [(index, book) for index, book in enumerate(books) if isinstance(book, dict) and book.get("market") == condition]
    counterpart = [(index, book) for index, book in same_market if book.get("asset_id") != selected_token]
    try:
        parsed = pm._parse_order_book(selected_token, selected)
        wire = sports_paper_pricing.book_evidence(selected, token_id=selected_token, condition_id=condition,
                                                  observed_at=parsed.book_observed_at)
        if (wire is None or wire["book_snapshot_sha256"] != evidence.get("book_snapshot_sha256")
                or parsed.book_observed_at != stamp(evidence.get("book_observed_at"))
                or Decimal(wire["best_ask_price"]) != Decimal(str(evidence.get("best_ask_price")))
                or Decimal(wire["best_ask_size"]) != Decimal(str(evidence.get("best_ask_size")))
                or Decimal(wire["best_ask_price"]) != Decimal(str(evidence.get("price")))):
            return missing("selected_snapshot_or_ask_mismatch")
        result.update(response_sha256=digest, received_at=received.isoformat())
        if len(same_market) == 1:
            result["provenance"] = "selected_response_contains_one_side"
            return missing("counterparty_not_in_selected_response")
        if len(same_market) != 2 or len(counterpart) != 1:
            return missing("complementary_token_ambiguous")
        other_index, other_raw = counterpart[0]
        other_token = other_raw.get("asset_id")
        if not isinstance(other_token, str) or not other_token.isdigit():
            return missing("complementary_token_ambiguous")
        if "opposite_book_response_index" in evidence or "opposite_book_token_id" in evidence:
            recorded_index = evidence.get("opposite_book_response_index")
            if type(recorded_index) is not int or recorded_index != other_index or evidence.get("opposite_book_token_id") != other_token:
                return missing("complementary_reference_mismatch")
        other = pm._parse_order_book(other_token, other_raw)
    except (pm._MarketRejected, InvalidOperation, TypeError, ValueError):
        return missing("invalid_order_book")
    result["provenance"] = "both_tokens_in_selected_response"
    clocks = [parsed.book_observed_at, other.book_observed_at]
    if any(t is None or not at - age <= t <= received for t in clocks) or at >= valid_until:
        return missing("pair_stale_or_clocks_conflict")
    expected_quote = min(clocks) if evidence["sport"] == "football" else clocks[0]
    if expected_quote != stamp(evidence.get("quoted_at")):
        return missing("selected_quote_clock_mismatch")
    sides = [p.executable_top for p in (parsed, other)]
    bids = [b.price if b else None for b, _ in sides]
    asks = [a.price if a else None for _, a in sides]
    if any(a is None or not 0 < a < 1 for a in asks):
        return missing("ask_missing_or_invalid")
    if any(b is not None and not 0 < b < a for b, a in zip(bids, asks)):
        return missing("invalid_or_crossed_book")
    if sum(asks) < 1 - gates.GATE_EPSILON or (None not in bids and sum(bids) > 1 + gates.GATE_EPSILON):
        return missing("inconsistent_complementary_prices")
    if None in bids:
        return result | {"basis": "paired_asks_only", "probability": asks[0] / sum(asks), "reason": None}
    mids = [(b + a) / 2 for b, a in zip(bids, asks)]
    if evidence["sport"] == "basketball" and not 0.90 <= sum(mids) <= 1.10:
        return missing("midpoints_outside_basketball_tolerance")
    return result | {"basis": "paired_midpoints", "probability": mids[0] / sum(mids), "reason": None}
