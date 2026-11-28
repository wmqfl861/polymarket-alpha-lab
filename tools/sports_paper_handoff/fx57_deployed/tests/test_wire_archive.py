"""Exercise exact response replay through the production public-book fetch boundary."""

from contextlib import nullcontext
from datetime import UTC, datetime
import hashlib
import json

import pytest
import football_feed as feed
import paper_book_archive as archive
from tools.sports_paper_handoff.tests.conftest import account, offline_sources


@pytest.mark.parametrize("batch", [False, True])
def test_round_trip_original_response_and_canonical_member(account, monkeypatch, batch):
    db, _ = account
    db.execute(archive.SCHEMA)
    now = datetime(2026, 11, 28, 12, tzinfo=UTC)
    book = {"asks": [{"size": "1.0", "price": "0.35"}, {"price": "0.35", "size": "2"}],
            "market": "synthetic", "asset_id": "2", "bids": []}
    content = [book | {"asset_id": "1"}, book] if batch else book
    raw = (json.dumps(content, indent=2) + "\n").encode()
    monkeypatch.setattr(archive.football_store, "connect", lambda: nullcontext(db))
    monkeypatch.setattr(feed.pm, "_fetch_bytes", lambda *args, **kwargs: (raw, now))
    if batch:
        saved, received = feed._book_batch(["1", "2"], lambda: now, 1000)["2"]
    else:
        _, (saved, received) = feed._book_single("2", lambda: now, 1000)
    assert received == now
    evidence = feed.paper_pricing.book_evidence(saved, token_id="2", condition_id="synthetic", observed_at=now)
    assert evidence["best_ask_price"] == "0.35" and evidence["best_ask_size"] == "3.0"
    assert evidence["book_snapshot_sha256"] == feed.document_digest(book)
    assert evidence["book_response_sha256"] == hashlib.sha256(raw).hexdigest()
    assert evidence["book_response_index"] == (1 if batch else -1)
    assert archive.readback(db, evidence, feed.pm._decode_json) == (book, len(raw))
    assert bytes(db.execute("SELECT raw_body FROM football_notify.paper_book_response").fetchone()["raw_body"]) == raw
    archive.retain(raw, now, feed.pm._decode_json)
    assert db.execute("SELECT count(*) AS n FROM football_notify.paper_book_response").fetchone()["n"] == 1
    with pytest.raises(ValueError, match="digest_mismatch"):
        archive.readback(db, evidence | {"book_condition_id": "other"}, feed.pm._decode_json)


def test_malformed_json_is_archived_before_decoding_and_storage_failure_returns_no_quote(account, monkeypatch):
    db, _ = account
    db.execute(archive.SCHEMA)
    now = datetime.now(UTC)
    monkeypatch.setattr(archive.football_store, "connect", lambda: nullcontext(db))
    monkeypatch.setattr(feed.pm, "_fetch_bytes", lambda *args, **kwargs: (b"{", now))
    assert feed._book_batch(["2"], lambda: now, 1000) == {}
    assert bytes(db.execute("SELECT raw_body FROM football_notify.paper_book_response").fetchone()["raw_body"]) == b"{"

    def unavailable():
        raise RuntimeError("simulated_storage_unavailable")

    monkeypatch.setattr(archive.football_store, "connect", unavailable)
    monkeypatch.setattr(feed.pm, "_fetch_bytes", lambda *args, **kwargs: (b'{"asset_id":"2"}', now))
    assert feed._book_single("2", lambda: now, 1000) == ("2", (None, None))


def test_readback_follows_first_recorded_portfolio_position_to_wire(account, monkeypatch):
    from datetime import timedelta
    import sports_portfolio as portfolio
    from tools.sports_paper_handoff.fx57_deployed.readback import snapshot

    db, key = account
    db.execute(archive.SCHEMA)
    now = datetime.now(UTC)
    since = now - timedelta(minutes=1)
    monkeypatch.setattr(archive.football_store, "connect", lambda: nullcontext(db))
    monkeypatch.setattr(portfolio.store, "db_now", lambda _: now)
    db.execute("UPDATE football_notify.sports_portfolio_account SET started_at=%s WHERE restart_key=%s", (since, key))
    raw = b'[{"market":"synthetic","asset_id":"701","bids":[],"asks":[{"price":".4","size":"1"}]}]'
    book, = archive.retain(raw, now, feed.pm._decode_json)
    signal = {"price_basis": "best_ask"} | feed.paper_pricing.book_evidence(
        book, token_id="701", condition_id="synthetic", observed_at=now)
    quote = portfolio.Quote(sport="football", fixture_key="synthetic-match", market_id="701", token_id="701",
                            fixture_revision=1, outcome="Yes", model_version="synthetic", condition_id="synthetic",
                            model_probability=".62", price=".4", fee_rate=".05", observed_at=now,
                            valid_until=now + timedelta(minutes=5), kickoff=now + timedelta(hours=1),
                            settlement_evidence={"fixture": {"league": "synthetic"}, "signal": signal})
    planned = portfolio.plan(db, [quote], restart_key=key)
    assert len(planned) == 1
    assert portfolio.enter(db, [quote], restart_key=key, round_key="example", expected=planned) == planned
    result = snapshot(db, since, key, archive, feed)
    assert result["formal_positions_since_deployment"] == 1
    first = result["first_natural_position"]
    assert first["best_ask_price_size_and_capacity_recomputed"] and first["both_digests_recomputed"]
    assert first["capacity_group"] == "insufficient"
    assert first["book_response_sha256"] == result["raw_response_sample"]["response_sha256"]
