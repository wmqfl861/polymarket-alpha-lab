"""Reproduce the formal basketball CNY review from synthetic, same-acquisition public books."""

from datetime import timedelta
from decimal import Decimal
from hashlib import sha256
import json
from unittest.mock import MagicMock

import pytest

import basketball_feed as feed
import basketball_models as models
import football_shortlist as shortlist
import paper_book_archive
import sports_portfolio as portfolio
from tools.sports_paper_handoff.tests.test_basketball_prices import FIXTURE, OFFICIAL, RAW, TIP, _model


@pytest.fixture
def formal_review(monkeypatch):
    now = TIP - timedelta(minutes=28)
    official = OFFICIAL | {"schedule_observed_at": feed.utc_iso(now)}
    earlier = OFFICIAL | {"schedule_observed_at": feed.utc_iso(TIP - timedelta(hours=2))}
    news = {"injuries": []}
    info = FIXTURE | {"model": _model(now), "basketball_official": official,
                      "_paper_scopes": {("nba", "match_winner", None, None, models.NBA_VERSION)}}
    info["basketball_news_baseline"] = feed._news_snapshot(news, earlier, info)
    raw = {k: v for k, v in RAW.items() if k != "liquidityNum"}
    market = feed._contract(info, raw, "1338695", info["base_slug"])
    members = [{"asset_id": opt.token_id, "market": market.condition_id, "timestamp": str(int(now.timestamp()*1000)),
                "bids": [{"price": bid, "size": "1"}],
                "asks": [{"price": ask, "size": ".01"}, {"price": ".85", "size": "10000"}]}
               for opt, bid, ask in zip(market.options, (".55", ".43"), (".57", ".45"), strict=True)]
    monkeypatch.setattr(feed, "_official_summary", lambda *_: (official, news))
    monkeypatch.setattr(feed, "_fixture_markets", lambda *_: ("scheduled", None, [market], False))
    monkeypatch.setattr(feed, "_market_direct", lambda *_: (raw, now))
    monkeypatch.setattr(feed.common, "_book_single", lambda *_: pytest.fail("unexpected single-token recovery"))
    monkeypatch.setattr(feed, "_books", lambda *_: pytest.fail("formal review requested unpaired tokens"))

    def run(case, *, scope=True):
        batches = [[members[0]], [members[1]]] if case == "split" else [members]
        result = {}
        for batch in batches:
            digest = sha256(json.dumps(batch, sort_keys=True).encode()).hexdigest()
            for index, original in enumerate(batch):
                book = paper_book_archive.RetainedBook(original, digest, index)
                result[original["asset_id"]] = (book, now)
        if case == "one_side":
            del result["301"]
        if case == "plain_book":
            book, received = result["301"]
            result["301"] = dict(book), received
        if case == "wrong_asset":
            result["301"], result["302"] = result["302"], result["301"]
        if case == "wrong_condition":
            result["301"][0]["market"] = "0x" + "0"*64
        if case == "repeated_index":
            result["301"][0].response_reference["book_response_index"] = 1
        if case == "different_receive":
            result["301"] = result["301"][0], now - timedelta(milliseconds=1)
        if case == "stale_opposite":
            result["301"][0]["timestamp"] = str(int((now - feed.common.BOOK_AGE -
                                                    timedelta(seconds=1)).timestamp()*1000))
        if case == "swapped_direct_terms":
            direct = raw | {"clobTokenIds": json.dumps(list(reversed(json.loads(raw["clobTokenIds"]))))}
            monkeypatch.setattr(feed, "_market_direct", lambda *_: (direct, now))
        calls = []
        def book_batch(tokens, clock, deadline):
            calls.append(tuple(tokens))
            return result
        monkeypatch.setattr(feed.common, "_book_batch", book_batch)
        answer = feed.review(info if scope else info | {"_paper_scopes": frozenset()}, now, "t30")
        assert calls == [("301", "302")]
        return answer
    return run, info, now


def test_paired_formal_review_reproduces_earlier_price_and_rmb_allocation(formal_review, monkeypatch):
    run, info, now = formal_review
    decision = run("complete")
    assert decision["status"] == "paper" and len(decision["signals"]) == 1
    signal = decision["signals"][0]
    assert signal["token_id"] == "302" and signal["price"] == signal["entry_price"] == .45
    assert signal["price_basis"] == "best_ask" and signal["fee_rate"] == .05
    assert signal["best_ask_price"] == "0.45" and signal["best_ask_size"] == "0.01"
    assert signal["market_probability_basis"] == "same_batch_midpoint"
    assert signal["market_probability"] == .44 and signal["opposite_book_token_id"] == "301"
    assert (signal["book_response_index"], signal["opposite_book_response_index"]) == (1, 0)
    assert signal["direct_contract_verified"] and len(signal["variants"]) == 6
    assert signal["valid_until"] == feed.utc_iso(now + feed.common.BOOK_AGE)
    assert len(signal["book_response_sha256"]) == 64

    row = {"info": info, "fixture_key": info["id"], "revision": 1, "kickoff": TIP}
    selected, reason = shortlist._signal_direction(row, signal, [signal["valid_until"]], now, TIP, now)
    assert reason == "qualified" and selected.quote.price == Decimal(".45")
    db = MagicMock()
    db.execute.return_value.fetchall.return_value = []
    monkeypatch.setattr(portfolio, "status", lambda *_, **kw: {
        "started_at": now - timedelta(days=1), "equity_fen": 1_000_000, "available_cash_fen": 1_000_000})
    allocation, = portfolio.plan(db, [selected.quote], now=now)
    assert allocation.stake_fen == 15_000
    assert allocation.quote.settlement_evidence["signal"]["opposite_book_response_index"] == 0
    assert run("complete", scope=False)["signals"] == []


@pytest.mark.parametrize("case", ["split", "one_side", "plain_book", "wrong_asset", "wrong_condition",
                                  "repeated_index", "different_receive", "stale_opposite", "swapped_direct_terms"])
def test_cross_batch_unbound_or_direction_conflicting_books_cannot_make_a_formal_signal(formal_review, case):
    run, _, _ = formal_review
    review = run(case)
    assert review["status"] == "watch" and not review["signals"]
    if case != "swapped_direct_terms":
        assert all(record["market_probability"] is None for record in review["observations"])
    if case not in {"stale_opposite", "swapped_direct_terms"}:
        assert all("same_batch_pair_unverified" in record["reasons"] for record in review["observations"])
