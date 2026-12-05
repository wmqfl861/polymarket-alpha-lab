"""Use the normal batch reader and an isolated PostgreSQL original to exercise formal basketball pricing."""

from contextlib import contextmanager
from datetime import timedelta
from hashlib import sha256
import importlib.util
import json
from pathlib import Path
import subprocess
import time
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

import basketball_feed as feed
import basketball_models as models
import football_store
import football_shortlist as shortlist
import paper_book_archive
import sports_portfolio as portfolio
from tools.sports_paper_handoff.tests.test_basketball_prices import FIXTURE, OFFICIAL, RAW, TIP, _model


@pytest.fixture(scope="module")
def scratch():
    helper = Path(feed.__file__).resolve().parents[1] / "tests" / "offline_postgres.py"
    spec = importlib.util.spec_from_file_location("formal_wire_offline_postgres", helper)
    pg = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(pg)
    bins = Path(subprocess.check_output(["pg_config", "--bindir"], text=True).strip())
    with pg.temporary_postgres(bins):
        store = pg.scratch_database(None)
        with store.connect() as db:
            db.execute("CREATE SCHEMA football_notify")
            db.execute(paper_book_archive.SCHEMA)
        yield store


@pytest.fixture
def formal(monkeypatch, scratch):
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
    wire = json.dumps(members).encode()
    digest = sha256(wire).hexdigest()
    capture = feed.focus_preference.read_paired_books
    reads = []
    with scratch.connect() as db:
        db.execute("TRUNCATE football_notify.paper_book_response")
    monkeypatch.setattr(feed, "_official_summary", lambda *_: (official, news))
    monkeypatch.setattr(feed, "_fixture_markets", lambda *_: ("scheduled", None, [market], False))
    monkeypatch.setattr(feed, "_market_direct", lambda *_: (raw, now))
    monkeypatch.setattr(feed, "_books", lambda *_: pytest.fail("unpaired public request"))

    def run(case):
        @contextmanager
        def db_connect(*, read_only=False):
            if read_only:
                reads.append(True)
                if case == "archive_unavailable":
                    raise OSError("offline")
            with scratch.connect() as db:
                db.read_only = read_only
                yield db
        monkeypatch.setattr(football_store, "connect", db_connect)
        def fetch(url, *, opener, budget, now_utc):
            assert url == feed.common.pm.CLOB_BASE_URL + "/books"
            assert type(opener) is feed.common._BooksRequest
            assert set(opener.tokens) == {"301", "302"}
            return wire, now
        monkeypatch.setattr(feed.common.pm, "_fetch_bytes", fetch)
        if case == "already_retained":
            # The first acquisition may precede the current, independently completed POST.
            with scratch.connect() as db:
                db.execute("INSERT INTO football_notify.paper_book_response VALUES (%s,%s,%s)",
                           (digest, wire, now - timedelta(minutes=30)))
        def altered(markets, clock, deadline, limit, *, on_retained_batch):
            def observed(url, tokens, received, body):
                if case == "wrong_route":
                    url = "https://example.invalid/books"
                if case == "wrong_request":
                    tokens = ("993", "994")
                if case == "wrong_time":
                    received -= timedelta(seconds=1)
                if case == "unevidenced_acquisition":
                    return
                on_retained_batch(url, tokens, received, body)
            grouped = capture(markets, clock, deadline, limit, on_retained_batch=observed)
            pair = grouped[market.condition_id]
            if case in {"swapped_indices", "out_of_bounds", "alias_same_index"}:
                left, right = pair["301"][0].response_reference, pair["302"][0].response_reference
                if case == "swapped_indices":
                    left["book_response_index"], right["book_response_index"] = 1, 0
                if case == "out_of_bounds":
                    right["book_response_index"] = 400
                if case == "alias_same_index":
                    right["book_response_index"] = left["book_response_index"]
            if case == "unrecorded_sha":
                for book, at in pair.values():
                    book.response_reference["book_response_sha256"] = "b" * 64
            if case == "modified_member":
                pair["302"][0]["asks"][0]["price"] = ".43"
            if case == "wrong_token":
                pair["301"], pair["302"] = pair["302"], pair["301"]
            if case == "cross_batch":
                item, at = pair["301"]
                raw_side = json.dumps([dict(item)]).encode()
                with scratch.connect() as db:
                    db.execute("INSERT INTO football_notify.paper_book_response VALUES (%s,%s,%s)",
                               (sha256(raw_side).hexdigest(), raw_side, at))
                observed(feed.common.pm.CLOB_BASE_URL+"/books", ("301",), at, raw_side)
                pair["301"] = paper_book_archive.RetainedBook(dict(item), sha256(raw_side).hexdigest(), 0), at
            if case in {"archive_deleted_before_read", "first_clock_after_read"}:
                with scratch.connect() as db:
                    if case == "archive_deleted_before_read":
                        db.execute("DELETE FROM football_notify.paper_book_response WHERE response_sha256=%s", (digest,))
                    else:
                        db.execute("UPDATE football_notify.paper_book_response SET first_received_at=%s "
                                   "WHERE response_sha256=%s", (now + timedelta(seconds=1), digest))
            return grouped
        monkeypatch.setattr(feed.focus_preference, "read_paired_books", altered)
        return feed.review(info, now, "t30")
    return run, reads, digest, scratch, info, now


@pytest.mark.parametrize("case", ["genuine", "already_retained"])
def test_normal_public_post_validates_the_saved_wire_and_both_members(formal, case, monkeypatch):
    run, reads, digest, scratch, info, now = formal
    review = run(case)
    signal, = review["signals"]
    assert review["status"] == "paper" and reads == [True]
    assert signal["price"] == signal["entry_price"] == .45 and signal["market_probability"] == .44
    assert signal["book_response_source"] == "public_clob_post_books"
    assert signal["book_response_sha256"] == digest
    with scratch.connect() as db:
        row = db.execute("SELECT raw_body FROM football_notify.paper_book_response WHERE response_sha256=%s",
                         (digest,)).fetchone()
    raw = bytes(row["raw_body"])
    original = json.loads(raw)
    assert sha256(raw).hexdigest() == digest
    assert original[signal["book_response_index"]]["asset_id"] == signal["token_id"] == "302"
    assert original[signal["opposite_book_response_index"]]["asset_id"] == signal["opposite_book_token_id"] == "301"
    game = {"info": info, "fixture_key": info["id"], "revision": 1, "kickoff": TIP}
    entry, reason = shortlist._signal_direction(game, signal, [signal["valid_until"]], now, TIP, now)
    assert reason == "qualified"
    monkeypatch.setattr(portfolio, "status", lambda *_, **kw: {
        "started_at": now - timedelta(days=1), "equity_fen": 1_000_000, "available_cash_fen": 1_000_000})
    db = MagicMock()
    db.execute.return_value.fetchall.return_value = []
    allocation, = portfolio.plan(db, [entry.quote], now=now)
    assert allocation.stake_fen == 15_000


@pytest.mark.parametrize("case", [
    "swapped_indices", "out_of_bounds", "alias_same_index", "unrecorded_sha", "modified_member", "wrong_token",
    "cross_batch", "wrong_route", "wrong_request", "wrong_time", "unevidenced_acquisition", "first_clock_after_read",
    "archive_deleted_before_read", "archive_unavailable",
])
def test_unbound_or_missing_wire_cannot_make_a_formal_signal(formal, case):
    run, reads, _, _, _, _ = formal
    review = run(case)
    assert len(reads) <= 1
    assert review["status"] == "watch" and not review["signals"]
    assert all(o["market_probability"] is None and "same_batch_pair_unverified" in o["reasons"]
               for o in review["observations"])


def test_two_public_batches_and_many_conditions_use_one_read_only_original_lookup(scratch, monkeypatch):
    now = TIP - timedelta(minutes=28)
    markets, conditions = [], {}
    for i in range(31):
        condition = "0x" + format(1000+i, "064x")
        tokens = [str(10000+2*i), str(10001+2*i)]
        conditions.update(dict.fromkeys(tokens, condition))
        markets.append(SimpleNamespace(condition_id=condition, options=[SimpleNamespace(token_id=t) for t in tokens]))
    reads, posts = [], []
    @contextmanager
    def connect(*, read_only=False):
        with scratch.connect() as db:
            if read_only:
                reads.append(True)
                db.read_only = True
            yield db
    def fetch(url, *, opener, budget, now_utc):
        assert url == feed.common.pm.CLOB_BASE_URL + "/books"
        posts.append(opener.tokens)
        wire = [{"market": conditions[t], "asset_id": t} for t in reversed(opener.tokens)]
        return json.dumps(wire).encode(), now
    monkeypatch.setattr(football_store, "connect", connect)
    monkeypatch.setattr(feed.common.pm, "_fetch_bytes", fetch)
    result = feed._formal_books(markets, lambda: now, time.monotonic()+3)
    assert len(result) == 31 and sorted(map(len, posts)) == [2,60] and reads == [True]
    for market in markets:
        assert feed.focus_preference.retained_pair(market, result[market.condition_id])
