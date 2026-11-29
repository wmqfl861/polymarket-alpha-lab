"""Reproduce the retained-response handoff to all three operating quote readers."""

from contextlib import nullcontext
from datetime import UTC, datetime, timedelta
from hashlib import sha256
import json
from types import SimpleNamespace

import pytest

import basketball_feed
import football_feed
import football_forward
import paper_book_archive
from tools.sports_paper_handoff.tests.conftest import account, offline_sources


@pytest.mark.parametrize("batch", [False, True])
def test_quote_readers_preserve_original_response_and_selected_member(account, monkeypatch, batch):
    db, _ = account
    db.execute(paper_book_archive.SCHEMA)
    now = datetime(2026, 11, 29, 12, tzinfo=UTC)
    tip = now + timedelta(minutes=15)
    lower = now - football_feed.BOOK_AGE
    member = {"asset_id": "2", "market": "fixture-example", "timestamp": str(int(now.timestamp() * 1000)),
              "bids": [{"price": "0.49", "size": "3"}],
              "asks": [{"price": "0.50", "size": "1"}, {"price": "0.60", "size": "1000"}]}
    raw = (json.dumps([member | {"asset_id": "1"}, member] if batch else member, indent=2) + "\n").encode()
    monkeypatch.setattr(paper_book_archive.football_store, "connect", lambda: nullcontext(db))
    monkeypatch.setattr(football_feed.pm, "_fetch_bytes", lambda *args, **kwargs: (raw, now))
    if batch:
        book, at = football_feed._book_batch(["1", "2"], lambda: now, 1000)["2"]
    else:
        _, (book, at) = football_feed._book_single("2", lambda: now, 1000)
    market = SimpleNamespace(condition_id="fixture-example")
    option = SimpleNamespace(token_id="2")

    level, stamp, football = football_feed._validated_book(market, option, (book, at))
    basketball = basketball_feed._parsed_book(market, option, (book, at))
    forward = football_forward._quote(market.condition_id, option.token_id, book, at, tip, lower)
    assert level == basketball["asks"] == forward["asks"] == [(0.50, 1.0), (0.60, 1000.0)]
    assert football == basketball["displayed_book"]
    assert stamp == basketball["at"] == forward["observed_at"] == now
    assert football["book_response_sha256"] == sha256(raw).hexdigest()
    assert football["book_response_index"] == (1 if batch else -1)
    assert football["book_snapshot_sha256"] == football_feed.document_digest(member)
    assert (football["best_ask_price"], football["best_ask_size"]) == ("0.50", "1")
    assert paper_book_archive.readback(db, football, football_feed.pm._decode_json) == (member, len(raw))

    def assert_rejected(candidate, received):
        assert football_feed._validated_book(market, option, (candidate, received)) is None
        assert basketball_feed._parsed_book(market, option, (candidate, received)) is None
        assert football_forward._quote(market.condition_id, option.token_id, candidate, received, tip, lower) is None

    assert_rejected(book, at + football_feed.BOOK_AGE + timedelta(seconds=1))
    assert_rejected(book, at - timedelta(seconds=1))
    for changed in ({"market": "other"}, {"asset_id": "1"}, {"asks": [{}]},
                    {"bids": [{"price": ".70", "size": "1"}]}):
        assert_rejected(paper_book_archive.RetainedBook(member | changed, sha256(raw).hexdigest(), -1), at)

    class OtherMapping(dict):
        pass

    assert_rejected(OtherMapping(member), at)
