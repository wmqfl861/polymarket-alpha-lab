from contextlib import nullcontext
from datetime import timedelta
from email.message import Message
from io import BytesIO
import json
import os
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from tests.test_papersim_report_store_native import _managed_test_postgres, repo  # noqa: F401
from tests.test_sports_research_outcome import ENTERED, FINAL, NOW, TIP, position, proofs
from tools.analysis import sports_research_terminal as terminal


def winner(event, token):
    row = position("basketball", "cbb")
    row["market"].update(event_id=event, token_id=token)
    return row


class Store:
    def __init__(self, rows):
        self.conn = SimpleNamespace(transaction=nullcontext)
        self.docs = {}
        self.rows = rows
        self.requests = []
        self.received = set()
        self.handler = lambda url: {"id": url.rsplit("/", 1)[1]}

    def latest(self, key):
        return self.docs.get(key)

    def save(self, key, value):
        return self.docs.setdefault(key, value)

    def fetch(self, url, *, decode_calendar):
        self.requests.append(url)
        payload = self.handler(url)
        if payload["id"] == url.rsplit("/", 1)[1]:
            self.received.add(url)
        return SimpleNamespace(payload=payload, sha256="1" * 64, receipt_sha256="2" * 64, received_at=NOW)


@pytest.fixture
def scenario(monkeypatch):
    monkeypatch.setattr(terminal, "_run_lock", lambda db: nullcontext(True))
    monkeypatch.setattr(terminal.positions, "open_positions", lambda store: [
        p for p in store.rows if terminal.positions.OUTCOMES + terminal.positions.position_suffix(p) not in store.docs])
    monkeypatch.setattr(terminal, "CacheEvents", lambda store: store)
    monkeypatch.setattr(terminal, "Originals", lambda conn: None)
    monkeypatch.setattr(terminal.outcome, "_entry_description", lambda originals, p: "Frozen winner rules")

    def read(store, runtime, rows, at):
        result = []
        for row in rows:
            official, proof = proofs(row, scores=(77, 70))
            event = row["market"]["event_id"]
            url = terminal.pm.GAMMA_EVENTS_URL + "/" + event
            if row.get("no_score"):
                official = None
            proof["token_order"] = ["8888", row["market"]["token_id"]]
            linked = bool(url in store.received or row.get("already_final"))
            result.append(terminal.outcome.grade(row, official=official, terminal=proof if linked else None, as_of=at))
        return result
    monkeypatch.setattr(terminal, "_read_results", read)
    return lambda store, **kw: terminal.refresh(store, store, clock=lambda: kw.get("at", NOW))


def test_only_missing_exact_terminal_is_fetched_once_per_event_and_originals_are_reported(scenario):
    rows = [winner("321", "122"), winner("321", "123"), winner("322", "124"), winner("323", "125")]
    rows[2]["already_final"] = True
    rows[3]["no_score"] = True
    store = Store(rows)
    report = scenario(store)
    assert store.requests == [terminal.pm.GAMMA_EVENTS_URL + "/321"]
    assert report["requested_events"] == 1 and report["state"] == "complete"
    assert report["receipts"][0]["receipt_sha256"] == "2" * 64
    assert report["receipts"][0]["body_sha256"] == "1" * 64
    assert [p["status"] for p in report["positions"]] == ["WIN", "WIN", "WIN", "PENDING"]
    assert report["positions"][3]["reason"] == "independent_result_pending"
    assert scenario(store)["requested_events"] == 0
    assert len(store.docs) == 3


def test_unstarted_or_unverified_prior_event_never_requests(scenario, monkeypatch):
    row = winner("321", "119")
    store = Store([row])
    tip = terminal.common.stamp(row["fixture"]["kickoff"])
    for now in (tip - timedelta(seconds=1), tip):
        assert scenario(store, at=now)["requested_events"] == 0
    monkeypatch.setattr(terminal.outcome, "_entry_description", lambda originals, p: None)
    result = scenario(store)
    assert result["requested_events"] == 0
    assert result["positions"][0]["reason"] == "original_winner_event_unverified"
    assert not store.docs


@pytest.mark.parametrize("code", [401, 403, 429])
def test_source_refusal_stops_remaining_events_and_subsequent_manual_calls(scenario, code):
    store = Store([winner("321", "108"), winner("322", "109")])
    store.handler = Mock(side_effect=terminal.study.PublicFetchError("refused", "http_refused", code))
    first, second = scenario(store), scenario(store)
    assert first["state"] == second["state"] == "source_paused"
    assert first["pause"]["http_status"] == code and first["receipts"] == []
    assert len(store.requests) == 1 and first["requested_events"] == 1 and second["requested_events"] == 0
    assert all(p["status"] == "PENDING" for p in second["positions"])


def test_existing_collector_refusal_and_event_binding_error(scenario):
    row = winner("321", "105")
    store = Store([row])
    store.docs[terminal.prediction_market_reference.PAUSE] = {"reason": "http_refused", "status": 403}
    assert scenario(store)["state"] == "source_paused" and not store.requests
    other = Store([row])
    other.handler = lambda _: {"id": "322"}
    result = scenario(other)
    assert result["state"] == "source_unavailable" and result["error"]["category"] == "event_identity_mismatch"
    assert result["positions"][0]["status"] == "PENDING" and not other.docs


def test_html_with_json_header_stops_before_archiving():
    with pytest.raises(terminal.study.PublicFetchError, match="gamma_html"):
        terminal._decode_event(b"\xef\xbb\xbf  <!doctype html>", NOW)


@pytest.mark.parametrize("mime", ["text/html", "application/xhtml+xml", "application/json"])
def test_http_200_interception_page_stops_following_run(scenario, monkeypatch, mime):
    store = Store([winner("321", "108"), winner("322", "109")])
    url = terminal.pm.GAMMA_EVENTS_URL + "/321"
    class Response(BytesIO):
        status = 200
        headers = Message()
        def geturl(self):
            return url
    Response.headers["Content-Type"] = mime
    response = Response(b"<!doctype html><html>temporary refusal</html>")
    monkeypatch.setattr(terminal.study, "build_opener", lambda *_: SimpleNamespace(open=lambda *a, **kw: response))
    store.handler = lambda target: terminal.study._download({"method":"GET","body":None,"url":target})
    first, second = scenario(store), scenario(store)
    assert first["state"] == second["state"] == "source_paused" and len(store.requests) == 1
    assert first["pause"]["category"] == "html_instead_of_event" and first["pause"]["http_status"] == 200


@pytest.mark.skipif(os.environ.get("POLYMARKET_ALPHA_LAB_RUN_NATIVE_PROJECT_POSTGRES") != "1",
                    reason="requires the opt-in native project database")
def test_real_study_raw_receipts_feed_the_existing_grader_and_next_run_is_empty(repo, monkeypatch):
    row = winner("321", "102")
    market = row["market"]
    raw = {"id": market["market_id"], "conditionId": market["condition_id"], "slug": "home-wins",
           "gameStartTime": row["fixture"]["kickoff"], "question": "Home wins?", "sportsMarketType": "moneyline",
           "description": "Full game including overtime.", "outcomes": ["Other", "Selected"],
           "clobTokenIds": ["101", "102"], "closed": False}
    event = {"id": "321", "startTime": row["fixture"]["kickoff"], "markets": [raw]}
    market.update(terms_sha256=terminal.outcome.terms_digest(raw), options={"Other": "101", "Selected": "102"})
    selected = row["fixture"]["fixture_key"]
    fixture = {"id": selected, "revision": 1, "kickoff": TIP, "info": row["fixture"]}
    official, _ = proofs(row, (77, 70))
    monkeypatch.setattr(terminal.outcome, "_fixture_rows", lambda *_: {selected: fixture})
    monkeypatch.setattr(terminal.outcome, "_visible_scores", lambda *_: {(selected, 1): official})
    for reader in ("_football_proofs", "_basketball_proofs", "_college_proofs"):
        monkeypatch.setattr(terminal.outcome, reader, lambda *_: ())
    monkeypatch.setattr(terminal, "CacheEvents", lambda _: SimpleNamespace(latest=lambda key: None))
    downloads = []
    def wire(request):
        downloads.append(request)
        return json.dumps(event).encode()
    monkeypatch.setattr(terminal.study, "_download", wire)
    clock = ENTERED - timedelta(seconds=1)
    monkeypatch.setattr(terminal.study, "_utc_now", lambda: clock)
    with _managed_test_postgres(repo[0], monkeypatch) as (_, connection):
        store = terminal.MarketStore(connection)
        first = store.fetch(terminal.pm.GAMMA_EVENTS_URL + "/321")
        row["evidence"] = {"event_sha256": first.sha256, "event_receipt_sha256": first.receipt_sha256,
                           "market_received_at": terminal.common.utc_iso(clock)}
        suffix = terminal.positions.position_suffix(row)
        store.save(terminal.positions.POSITIONS + suffix, row)
        raw.update(closed=True, umaResolutionStatus="resolved", closedTime=terminal.common.utc_iso(FINAL),
                   outcomePrices=["0", "1"])
        clock = NOW
        report = terminal.refresh(store, None, clock=lambda: clock)
        assert report["requested_events"] == 1 and [p["status"] for p in report["positions"]] == ["WIN"]
        finished = store.latest(terminal.positions.OUTCOMES + suffix)
        assert finished["net_pnl_per_share"] == .498
        receipt, = report["receipts"]
        assert receipt["receipt_sha256"] == finished["contract_result"]["receipt_sha256"]
        assert receipt["body_sha256"] == finished["contract_result"]["body_sha256"]
        assert terminal.refresh(store, None, clock=lambda: clock)["positions"] == []
        assert len(downloads) == 2
