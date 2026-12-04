from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from datetime import UTC, datetime, timedelta
from hashlib import sha256
import json
import os
from contextlib import nullcontext
from threading import Barrier

import pytest

from polymarket_alpha_lab.papersim import euro_soccer_store as study
from polymarket_alpha_lab.papersim import operating_sports_capture as capture
from polymarket_alpha_lab.papersim.store_psycopg import connect_managed
from tests.test_papersim_report_store_native import _managed_test_postgres, repo  # noqa: F401
from tools.analysis import sports_research_positions as positions


def position(now):
    return {"fixture": {"fixture_key": "event-registration", "revision": 3,
                        "kickoff": (now + timedelta(hours=2)).isoformat()},
            "market": {"condition_id": "0x" + "a" * 64, "token_id": "123"},
            "entry": {"entered_at": now.isoformat(), "valid_until": (now + timedelta(seconds=25)).isoformat(),
                      "quantity_shares": 1, "amount_cny": 0, "price": .56, "fee_per_share": .01232}}


def test_original_position_survives_newer_price_and_fixture_revision():
    now = positions.REGISTERED + timedelta(hours=4)
    slots = {}
    class Store:
        def save_at_decision(self, key, decide):
            if key not in slots and (doc := decide(now)) is not None:
                slots[key] = doc
            return slots.get(key)
    original = position(now)
    opened = positions.book_position(Store(), original, {"batch": "a"})
    retry = deepcopy(original)
    retry["entry"]["price"] = .49
    retry["fixture"]["revision"] = 4
    duplicate = positions.book_position(Store(), retry, {"batch": "b"})
    assert (opened["status"], duplicate["status"]) == ("booked", "already_booked")
    assert opened["position_id"] == duplicate["position_id"]
    assert len(slots) == 1 and next(iter(slots.values()))["entry"]["price"] == .56


def test_loses_eligibility_while_waiting_for_slot_and_can_retry_a_new_batch():
    now = positions.REGISTERED + timedelta(hours=1)
    class Store:
        def save_at_decision(self, key, decide):
            return decide(now + timedelta(seconds=25))
    row = position(now)
    assert positions.book_position(Store(), row, {}) == {"status": "expired_before_booking", "position_id": None}
    row["entry"]["valid_until"] = (now + timedelta(seconds=30)).isoformat()
    assert positions.book_position(Store(), row, {})["status"] == "booked"


def test_reschedule_while_waiting_is_checked_under_lock():
    now = positions.REGISTERED + timedelta(hours=1)
    class Store:
        def save_at_decision(self, key, decide):
            return decide(now)
    result = positions.book_position(Store(), position(now), {}, still_current=lambda at: False)
    assert result == {"status": "fixture_changed_before_booking", "position_id": None}


@pytest.mark.parametrize("kind,book,expected", [
    ("moneyline", True, None), ("match_winner", True, None), ("moneyline", False, "window_missing_same_batch_book"),
    ("total", True, "window_has_no_winner_contract")])
def test_fixed_windows_keep_unparsed_winners_and_mark_missing_books(kind, book, expected):
    from types import SimpleNamespace
    from tools.analysis.sports_research_scan import _targets
    now = positions.REGISTERED + timedelta(hours=2)
    kickoff = now + timedelta(minutes=20)
    info = {"id": "registered", "league": "cwbb", "home": "H", "away": "A", "kickoff": kickoff.isoformat()}
    identity = capture.operating_identity(info)
    key = capture.NAMESPACE + "/".join(identity[k] for k in ("league","fixture_id","home_id","away_id","kickoff")) + "/forward"
    doc = dict(identity, slot="forward", received_at=now.isoformat(), book_sha256="book" if book else None,
               references=[{"sha256": "event", "receipt_sha256": "event-request"},
                           {"sha256": "book", "receipt_sha256": "book-request"}],
               contracts=[{"kind": kind, "market_id": "3001", "gamma_sha256": "event"}])
    raw = study.document_bytes(key, doc)
    returned = [(study._document_source(key), raw, sha256(raw).hexdigest())]
    conn = SimpleNamespace(transaction=nullcontext, execute=lambda *_: SimpleNamespace(fetchall=lambda: returned))
    ref, = positions.recent_windows(SimpleNamespace(conn=conn), now)
    row = {"id": "registered", "info": info, "kickoff": kickoff}
    assert list(_targets([ref], row, lambda _: pytest.fail("exact window identity suffices"))) == [ref]
    assert ref.get("gap") == expected
    if not expected:
        assert ref["market_id"] == "3001" and ref["book_receipt"] == "book-request"


def test_shared_gamma_parent_cannot_override_conflicting_official_identity():
    from tools.analysis.sports_research_scan import _targets
    kickoff = positions.REGISTERED + timedelta(hours=2)
    info = {"id": "registered", "root_event_id": "123", "league": "nba", "home": "H", "away": "A",
            "kickoff": kickoff.isoformat(), "basketball_official": {"id":"10", "home_id":"11", "away_id":"12"}}
    row = {"id": "registered", "info": info, "kickoff": kickoff}
    ref = {**capture.operating_identity(info), "home_id": "other", "event_receipt": "event-request"}
    assert list(_targets([ref], row, lambda _: {"payload": {"id": "123"}})) == []
    fallback = {**ref, "fixture_id": "operating/registered"}
    assert list(_targets([fallback], row, lambda _: {"payload": {"id": "123"}})) == [fallback]


@pytest.mark.skipif(os.environ.get("POLYMARKET_ALPHA_LAB_RUN_NATIVE_PROJECT_POSTGRES") != "1",
                    reason="explicit native papersim proof is opt-in")
def test_native_simultaneous_entries_keep_one_cost_and_same_batch_receipts(repo, monkeypatch):
    from contextlib import closing
    now = datetime.now(UTC)
    # The test's forward registration is relative to its isolated database clock.
    monkeypatch.setattr(positions, "REGISTERED", now - timedelta(hours=1))
    entry = position(now)
    entry["entry"]["valid_until"] = (now + timedelta(minutes=10)).isoformat()
    gate = Barrier(2)
    def acquire(n):
        with closing(connect_managed(repo[0])) as db:
            store = capture.MarketStore(db)
            gate.wait(timeout=10)
            return positions.book_position(store, entry, {"test_batch": n})
    with _managed_test_postgres(repo[0], monkeypatch):
        with ThreadPoolExecutor(max_workers=2) as pool:
            attempts = list(pool.map(acquire, (1, 2)))
        assert sorted(r["status"] for r in attempts) == ["already_booked", "booked"]
        with closing(connect_managed(repo[0])) as db:
            store = capture.MarketStore(db)
            assert len(store.records(positions.POSITIONS)) == 1
            body = b'[{"asset_id":"321"}]'
            monkeypatch.setattr(study, "_download", lambda _: body)
            original = store.fetch(capture.pm.CLOB_BASE_URL + "/books", [{"token_id": "321"}])
            again = store.fetch(capture.pm.CLOB_BASE_URL + "/books", [{"token_id": "321"}])
            assert original.sha256 == again.sha256 and original.receipt_sha256 != again.receipt_sha256
            output = positions.read_response(store, again.receipt_sha256)
            assert output["raw"] == body and output["payload"] == json.loads(body)
            assert sha256(output["receipt_raw"]).hexdigest() == again.receipt_sha256
            monkeypatch.setattr(positions, "REGISTERED", again.received_at + timedelta(microseconds=1))
            with pytest.raises(ValueError, match="predates_registration"):
                positions.read_response(store, again.receipt_sha256)
