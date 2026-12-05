from datetime import UTC, datetime, timedelta
from hashlib import sha256
import json
from types import SimpleNamespace

import pytest

from polymarket_alpha_lab.papersim import sports_paper_pricing
from tools.analysis.recommendation_quality_books import market_quote


NOW = datetime(2026, 12, 5, 3, tzinfo=UTC)
CONDITION = "0x" + "a" * 64


def book(token, bid, ask):
    def ladder(price):
        return [] if price is None else [{"price": str(price), "size": "8"}]
    return {"market": CONDITION, "asset_id": token, "timestamp": str(int(NOW.timestamp() * 1000)),
            "bids": ladder(bid), "asks": ladder(ask)}


def receipt(books, evidence_changes=None):
    selected = books if isinstance(books, dict) else books[0]
    wire = json.dumps(books, separators=(",", ":")).encode()
    digest = sha256(wire).hexdigest()
    capture = sports_paper_pricing.book_evidence(selected, token_id="101", condition_id=CONDITION, observed_at=NOW)
    evidence = {"sport": "basketball", "kickoff": (NOW + timedelta(hours=5)).isoformat(),
                "valid_until": (NOW + timedelta(minutes=2)).isoformat(), "token_id": "101",
                "condition_id": CONDITION, "quoted_at": NOW.isoformat(), "price": float(capture["best_ask_price"]),
                "book_response_sha256": digest, "book_response_index": -1 if isinstance(books, dict) else 0,
                **capture, **(evidence_changes or {})}

    def execute(sql, params):
        assert params == (digest,)
        return SimpleNamespace(fetchone=lambda: {"raw_body": wire, "first_received_at": NOW})
    return SimpleNamespace(execute=execute), evidence


@pytest.mark.parametrize(("books", "basis", "expected"), [
    ([book("101", .53, .57), book("102", .42, .50)], "paired_midpoints", .55 / 1.01),
    ([book("101", .53, .57), book("102", None, .50)], "paired_asks_only", .57 / 1.07),
    (book("101", .53, .57), "missing", None),
    ([book("101", .53, .57), book("102", .42, .50) | {"market": "0x" + "b" * 64}], "missing", None),
    ([book("101", .53, .57), book("102", .39, .41)], "missing", None),
    ([book("101", .53, .57), book("102", .49, .51)], "missing", None),
    ([book("101", .53, .57), book("102", .52, .50)], "missing", None),
    ([book("101", .53, .57), book("102", .42, .50), book("102", .42, .50)], "missing", None),
])
def test_only_the_selected_receipt_can_supply_the_complement(books, basis, expected):
    connection, e = receipt(books)
    out = market_quote(connection, e, NOW)
    assert out["basis"] == basis
    assert out["probability"] == (pytest.approx(expected) if expected is not None else None)


@pytest.mark.parametrize(("changes", "submitted_at"), [
    ({"market_probability": .58, "book_response_sha256": None}, NOW),
    ({"book_snapshot_sha256": "0" * 64}, NOW),
    ({"quoted_at": (NOW - timedelta(minutes=1)).isoformat()}, NOW),
    ({"price": .50}, NOW),
    ({"valid_until": None}, NOW),
    ({}, NOW + timedelta(minutes=2)),
    ({}, NOW - timedelta(seconds=1)),
])
def test_one_recorded_probability_ask_or_later_receipt_is_not_a_paired_fair_value(changes, submitted_at):
    connection, e = receipt([book("101", .53, .57), book("102", .42, .50)], changes)
    assert market_quote(connection, e, submitted_at)["basis"] == "missing"


@pytest.mark.parametrize(("index", "token", "expected"), [
    (1, "102", "paired_midpoints"), (0, "102", "missing"), (True, "102", "missing"),
    (1, "101", "missing"), (1, None, "missing"),
])
def test_recorded_opposing_reference_matches_the_second_book_in_the_same_response(index, token, expected):
    connection, e = receipt([book("101", .53, .57), book("102", .42, .50)], {
        "market_probability_basis": "same_batch_midpoint",
        "opposite_book_response_index": index, "opposite_book_token_id": token,
    })
    assert market_quote(connection, e, NOW)["basis"] == expected
