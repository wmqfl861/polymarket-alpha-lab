from datetime import UTC, datetime, timedelta
import json
import sys
from types import SimpleNamespace
from unittest.mock import Mock, call

import pytest

from polymarket_alpha_lab.papersim import operating_sports_capture as capture
from tools.sports_market_windows import operating


KICKOFF = datetime(2026, 11, 28, 15, tzinfo=UTC)
FIXTURE = {"league": "epl", "fixture_id": "101", "fotmob_home_id": "42", "fotmob_away_id": "43",
           "kickoff": KICKOFF.isoformat()}


@pytest.mark.parametrize("lead,expected", [
    (timedelta(minutes=75), "lineup"), (timedelta(minutes=30, microseconds=1), "lineup"),
    (timedelta(minutes=30), None), (timedelta(minutes=25, microseconds=1), None),
    (timedelta(minutes=25), "forward"), (timedelta(minutes=20, microseconds=1), "forward"),
    (timedelta(minutes=20), None), (timedelta(minutes=3), "closing"), (timedelta(0), None),
])
def test_only_epl_forward_collection_starts_at_the_midpoint(lead, expected):
    now = KICKOFF - lead
    assert capture.scheduled_slot("epl", KICKOFF, now) == expected
    for league in capture.SCOPE - {"epl"}:
        assert capture.scheduled_slot(league, KICKOFF, now) == capture.capture_window(KICKOFF, now)


@pytest.mark.parametrize("first_available_lead", [25, 22])
def test_minute_scan_seals_once_on_the_first_available_eligible_tick(first_available_lead, tmp_path, monkeypatch, capsys):
    now = KICKOFF - timedelta(minutes=30)

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return now

    monkeypatch.setattr(operating, "datetime", Clock)
    monkeypatch.setattr(capture, "datetime", Clock)
    # The real minute entry reads the operating inventory and writes only to the research store.
    (tmp_path / "football_store.py").touch()
    monkeypatch.setenv("PAL_OPERATING_SPORTS_SCRIPTS", str(tmp_path))
    monkeypatch.setattr(sys, "path", sys.path.copy())
    monkeypatch.setattr(sys, "argv", ["operating.py", "scan", "--repo-root", str(tmp_path)])
    connection = SimpleNamespace(close=lambda: None)
    inventory_connection = Mock(return_value=connection)
    monkeypatch.setitem(sys.modules, "football_store", SimpleNamespace(connect=inventory_connection))
    monkeypatch.setitem(sys.modules, "football_feed", SimpleNamespace())
    monkeypatch.setitem(sys.modules, "basketball_feed", SimpleNamespace())
    monkeypatch.setattr(operating, "inventory", lambda *_: [FIXTURE])
    research_connection = Mock(return_value=connection)
    monkeypatch.setattr(operating, "connect_managed", research_connection)
    contract = {"tokens": {"away": "12", "home": "11"}, "condition": "condition"}
    collect = Mock(return_value=([contract], [], set()))
    monkeypatch.setattr(capture, "_collect_contracts", collect)
    saved = {}

    def book(url, body):
        assert url == capture.pm.CLOB_BASE_URL + "/books" and body == [{"token_id": "11"}, {"token_id": "12"}]
        timestamp = int((now - timedelta(minutes=4)).timestamp() * 1000)
        books = [{"asset_id": token["token_id"], "market": "condition", "timestamp": str(timestamp),
                  "bids": [{"price": "0.4", "size": "8"}], "asks": [{"price": "0.5", "size": "9"}]} for token in body]
        return SimpleNamespace(payload=books, sha256="a" * 64, receipt_sha256="b" * 64, received_at=now)

    fetch = Mock(side_effect=book)
    store = SimpleNamespace(latest=saved.get, save=saved.__setitem__, fetch=fetch)
    monkeypatch.setattr(capture, "MarketStore", lambda _: store)
    for lead in (30, 26):
        now = KICKOFF - timedelta(minutes=lead)
        operating.main()
        assert json.loads(capsys.readouterr().out) == {}
    research_connection.assert_not_called()
    now = KICKOFF - timedelta(minutes=first_available_lead)
    operating.main()
    assert json.loads(capsys.readouterr().out) == {"saved": 1}
    document, = saved.values()
    assert document["slot"] == "forward" and document["received_at"] == now.isoformat()
    assert document["complete"] and document["gaps"] == [] and document["book_sha256"] == "a" * 64
    now += timedelta(minutes=1)
    operating.main()
    assert json.loads(capsys.readouterr().out) == {"pending_or_already_sealed": 1}
    collect.assert_called_once()
    fetch.assert_called_once()
    assert inventory_connection.call_args_list == [call(read_only=True)] * 4


def test_earlier_forward_seal_under_prior_identity_prevents_a_new_book():
    prior = {"league": "epl", "fixture_id": "operating/old", "home_id": "operating/home",
             "away_id": "operating/away", "kickoff": KICKOFF.isoformat()}
    fields = ("league", "fixture_id", "home_id", "away_id", "kickoff")
    old_key = capture.NAMESPACE + "/".join(prior[field] for field in fields) + "/forward"
    original = {"received_at": (KICKOFF - timedelta(minutes=29)).isoformat(), "complete": False}
    store = SimpleNamespace(latest={old_key: original}.get)
    assert not capture.capture_fixture(FIXTURE | {"prior_identity": prior}, store, None, None,
                                       clock=lambda: KICKOFF - timedelta(minutes=24))


def test_source_failure_stays_unsealed_and_an_incomplete_response_stays_sealed(monkeypatch):
    now = KICKOFF - timedelta(minutes=25)
    contract = {"tokens": {"home": "11"}, "condition": "condition"}
    monkeypatch.setattr(capture, "_collect_contracts", lambda *args: ([contract], [], set()))
    incomplete = SimpleNamespace(payload=[], received_at=now + timedelta(minutes=1),
                                 sha256="a" * 64, receipt_sha256="b" * 64)
    fetch = Mock(side_effect=[OSError("source unavailable"), incomplete])
    saved = {}
    store = SimpleNamespace(latest=saved.get, save=saved.__setitem__, fetch=fetch)
    with pytest.raises(OSError, match="source unavailable"):
        capture.capture_fixture(FIXTURE, store, None, None, clock=lambda: now)
    assert not saved and fetch.call_count == 1
    now += timedelta(minutes=1)
    assert capture.capture_fixture(FIXTURE, store, None, None, clock=lambda: now)
    document, = saved.values()
    assert not document["complete"] and document["gaps"] == ["unexpected_or_missing_batch_tokens"]
    now += timedelta(minutes=1)
    assert not capture.capture_fixture(FIXTURE, store, None, None, clock=lambda: now)
    assert fetch.call_count == 2
