from datetime import UTC, datetime, timedelta
from email.message import Message
from hashlib import sha256
from io import BytesIO
import json
from threading import Event, Lock
from urllib.request import Request

import pytest

from tests.test_papersim_snapshots import FakeConn
from tools.analysis import polymarket_public_history as http
from tools.analysis import sports_history_collect as collect
from tools.analysis import sports_history_contracts as contracts
from tools.analysis import sports_history_freeze as freeze
from tools.analysis import sports_history_inventory as inventory


def test_prices_take_last_observation_at_or_before_registered_window():
    kickoff = "2026-03-01T14:00:00+00:00"
    at = int(datetime.fromisoformat(kickoff).timestamp())
    payload = {
        "history": [
            {"t": at - 31 * 60, "p": 0.07},
            {"t": at - 30 * 60 + 1, "p": 0.8},
            {"t": at - 10 * 60, "p": 0.3},
            {"t": at - 5 * 60 + 1, "p": 1.0},
        ]
    }
    windows, count = contracts.points_at_windows(payload, kickoff)
    assert count == 4
    assert windows["30"] == {"t": at - 31 * 60, "p": 0.07}
    assert windows["5"] == {"t": at - 10 * 60, "p": 0.3}
    assert contracts.points_at_windows(
        {"history": [{"t": at - 35 * 60 - 1, "p": 0}]}, kickoff
    )[0] == {"30": None, "5": None}
    with pytest.raises(ValueError, match="Conflicting"):
        contracts.points_at_windows(
            {"history": [{"t": at, "p": 0}, {"t": at, "p": 1}]}, kickoff
        )


def test_rejected_route_remains_stopped_with_new_parameters(monkeypatch):
    reader = inventory.ArchivedReader.__new__(inventory.ArchivedReader)
    reader.conn = None
    reader.receipts = {}
    reader.collect = True
    reader.rejected = {
        inventory.endpoint(http.EVENTS): {"status": 406, "receipt_sha256": "b" * 64}
    }
    monkeypatch.setattr(
        http,
        "fetch_and_archive",
        lambda *_: pytest.fail("request after archived refusal"),
    )
    with pytest.raises(http.Rejected) as err:
        reader.get(http.events_page_url("42", 20, season=True))
    assert err.value.status == 406


class _HistoryArchive(FakeConn):
    def cursor(self, *, name=None):
        if name is None:
            return super().cursor()
        archive = self

        class Observations:
            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

            def execute(self, sql, params):
                assert name == "public_history_receipts" and "WITH observations" in sql
                self.params = params

            def __iter__(self):
                kinds, prefix, *_ = self.params
                return archive.observations(kinds, prefix)

        return Observations()

    def observations(self, kinds, prefix):
        for row in self.snapshots.values():
            if row["kind"] not in kinds or not row["source"].startswith(prefix):
                continue
            rec = json.loads(row["content"])
            body = self.snapshots.get(rec["body_sha256"])
            legacy = body and rec["status"] == 200 and "stop_reason" not in rec and "json_status" not in rec
            yield row["content_sha256"], row["content"], body["content"] if legacy else None

    def execute(self, sql, params):
        assert sql.startswith("SELECT content FROM papersim.snapshots")
        row = self.snapshots.get(params[0])
        class Cursor:
            def fetchone(self):
                return (row["content"],) if row else None
        return Cursor()


class _Response(BytesIO):
    def __init__(self, status, media, raw, length, error=None):
        super().__init__(raw)
        self.status = status
        self.headers = Message()
        self.headers["Content-Type"] = media
        self.headers["Content-Length"] = str(length)
        self.error = error

    def open(self, request, timeout):
        return self

    def read(self, n):
        if self.error is not None:
            raise self.error
        return super().read(n)


@pytest.mark.parametrize(("status", "media", "raw", "length", "body_error"), [
    (429, "application/json", b"", 0, "public_response_empty"),
    (403, "application/json", b"{}", 9, "public_response_incomplete"),
    (429, "application/json", b"{}", 2, "public_response_unreadable"),
    (200, "text/html", b"", 0, "public_response_empty"),
    (200, "text/html", b"<html>", 6, None),
    (200, "application/json", b"\xef\xbb\xbf <html>", 10, None),
    (200, "text/plain", b"[]", 2, None),
])
def test_refusal_is_archived_before_restart_without_inventing_a_body(
    monkeypatch, status, media, raw, length, body_error
):
    archive = _HistoryArchive()
    url = http.events_page_url("42", 0, season=True)
    error = TimeoutError() if body_error == "public_response_unreadable" else None
    with pytest.raises(http.Rejected) as stopped:
        http.fetch_and_archive(archive, url, opener=_Response(status, media, raw, length, error))
    receipt = json.loads(archive.snapshots[stopped.value.evidence["receipt_sha256"]]["content"])
    if body_error:
        assert receipt["body_sha256"] is None and receipt["body_error"] == body_error
        assert {row["kind"] for row in archive.snapshots.values()} == {http.BODYLESS_REFUSAL_KIND, http.ROUTE_STOP_KIND}
    else:
        assert archive.snapshots[receipt["body_sha256"]]["content"] == raw
        assert {row["kind"] for row in archive.snapshots.values()} == {http.RAW_KIND, http.RECEIPT_KIND, http.ROUTE_STOP_KIND}
    before = datetime.fromisoformat(receipt["received_at"]) - timedelta(microseconds=1)
    assert not inventory.ArchivedReader(archive, collect=False, cutoff=before).rejected
    assert inventory.ArchivedReader(archive, collect=False).get(url) == (None, None)
    restarted = inventory.ArchivedReader(archive, collect=True)
    assert set(restarted.rejected) == {inventory.endpoint(url)}
    monkeypatch.setattr(http, "fetch_and_archive", lambda *a: pytest.fail("request after retained refusal"))
    with pytest.raises(http.Rejected) as repeated:
        restarted.get(http.events_page_url("42", 20, season=True))
    assert repeated.value.evidence["receipt_sha256"] == stopped.value.evidence["receipt_sha256"]


@pytest.mark.parametrize(("media", "body", "accepted"), [
    ("application/json", b'[{"sport":"nba"}]', True),
    ("text/plain", b'[{"sport":"nba"}]', False),
    ("application/json", b" " * 300 + b"<html>temporary page</html>", False),
])
def test_existing_receipts_replay_only_admissible_json(media, body, accepted, monkeypatch):
    archive = _HistoryArchive()
    at = datetime.now(UTC)
    url = http.events_page_url("42", 0, season=True)
    digest = sha256(body).hexdigest()
    register = http.snapshots.register_snapshot
    register(archive, http.SnapshotRegistration(body, http.RAW_KIND, http.NAMESPACE + "/responses/test", at))
    receipt = {"namespace": http.NAMESPACE, "request": {"method": "GET", "url": url}, "status": 200,
               "body_sha256": digest, "received_at": at.isoformat(), "response_headers": {"content_type": media}}
    record = register(archive, http.SnapshotRegistration(json.dumps(receipt).encode(), http.RECEIPT_KIND,
                                                          http.NAMESPACE + "/receipts/test", at))
    reader = inventory.ArchivedReader(archive, collect=True)
    monkeypatch.setattr(http, "fetch_and_archive", lambda *a: pytest.fail("unexpected request during readback"))
    if accepted:
        assert reader.get(url) == ([{"sport": "nba"}], record["content_sha256"])
    else:
        with pytest.raises(http.Rejected):
            reader.get(http.events_page_url("42", 20, season=True))
        assert url not in reader.receipts


def test_price_workers_check_shared_stop_before_next_dispatch(monkeypatch):
    stopped, dispatch = Event(), Lock()
    opener = collect.PriceConnection(stopped, dispatch)
    peer = collect.PriceConnection(stopped, dispatch)
    class Connection:
        host = opener.connection.host
        requests = 0

        def request(self, *args, **kwargs):
            self.requests += 1

        def getresponse(self):
            return _Response(429, "application/json", b"", 0)

    connection = Connection()
    monkeypatch.setattr(opener, "connection", connection)
    monkeypatch.setattr(peer, "connection", connection)
    start = int(http.START.timestamp())
    url = http.prices_history_url("42", start, start + 60)
    with pytest.raises(http.Rejected):
        http.fetch_and_archive(_HistoryArchive(), url, opener=opener, on_stop=opener.stop)
    with pytest.raises(InterruptedError):
        peer.open(Request(url, method="GET"), 15)
    assert connection.requests == 1


def test_idle_reader_and_price_fetch_observe_committed_route_marker(monkeypatch):
    archive = _HistoryArchive()
    first = inventory.ArchivedReader(archive, collect=True)
    idle = inventory.ArchivedReader(archive, collect=True)
    url = http.prices_history_url("41", 1, 61)
    sibling = http.prices_history_url("42", 1, 61)
    monkeypatch.setattr(http, "build_opener", lambda *a: _Response(429, "application/json", b"", 0))
    with pytest.raises(http.Rejected) as original:
        first.get(url)

    class NoDispatch:
        def open(self, *args, **kwargs):
            pytest.fail("dispatched after the other collector committed its stop")

    monkeypatch.setattr(http, "build_opener", lambda *a: NoDispatch())
    with pytest.raises(http.Rejected) as from_reader:
        idle.get(sibling)
    with pytest.raises(http.Rejected) as from_worker:
        http.fetch_and_archive(archive, sibling, opener=NoDispatch())
    assert (from_reader.value.evidence["receipt_sha256"] == from_worker.value.evidence["receipt_sha256"]
            == original.value.evidence["receipt_sha256"])
    assert http.fetch_and_archive(archive, http.REGISTRY,
                                  opener=_Response(200, "application/json", b"[]", 2))["payload"] == []


@pytest.mark.parametrize("legacy", [True, False])
def test_invalid_json_is_an_archived_gap_until_a_valid_receipt_exists(legacy):
    archive = _HistoryArchive()
    raw = b'{"sport":'
    url = http.REGISTRY
    if legacy:
        at = datetime.now(UTC)
        digest = sha256(raw).hexdigest()
        register = http.snapshots.register_snapshot
        register(archive, http.SnapshotRegistration(raw, http.RAW_KIND, http.NAMESPACE + "/responses/test", at))
        receipt = {"namespace": http.NAMESPACE, "request": {"method": "GET", "url": url}, "status": 200,
                   "body_sha256": digest, "received_at": at.isoformat(), "response_headers": {"content_type": "application/json"}}
        register(archive, http.SnapshotRegistration(json.dumps(receipt).encode(), http.RECEIPT_KIND,
                                                     http.NAMESPACE + "/receipts/test", at))
    else:
        with pytest.raises(http.PublicHistoryError, match="public_history_json_invalid"):
            http.fetch_and_archive(archive, url, opener=_Response(200, "application/json", raw, len(raw)))
        rec, = [r for r in archive.snapshots.values() if r["kind"] == http.RECEIPT_KIND]
        document = json.loads(rec["content"])
        assert document["json_status"] == "invalid"
        at = rec["fetched_at"]
    assert archive.snapshots[sha256(raw).hexdigest()]["content"] == raw
    good = http.fetch_and_archive(archive, url, opener=_Response(200, "application/json", b"[]", 2))
    earlier = inventory.ArchivedReader(archive, collect=False, cutoff=at)
    assert url not in earlier.receipts and not earlier.rejected
    assert earlier.get(url) == (None, None)
    assert inventory.ArchivedReader(archive, collect=False).get(url) == ([], good["receipt_sha256"])


def test_basketball_moneyline_directions_follow_official_away_first_order():
    kickoff = "2026-03-01T14:00:00Z"
    base = "nba-away-home-2026-03-01"
    row = {
        "slug": base,
        "sportsMarketType": "moneyline",
        "gameStartTime": kickoff,
        "closed": True,
        "umaResolutionStatus": "resolved",
        "outcomes": ["Visitors", "Hosts"],
        "outcomePrices": [1, 0],
        "clobTokenIds": ["52", "38"],
        "conditionId": "0x" + "a" * 64,
        "events": [
            {
                "slug": base,
                "startTime": kickoff,
                "title": "Visitors vs. Hosts",
                "series": [{"id": "7"}],
            }
        ],
    }
    registry = {"nba": {"series": "7", "ordering": "away"}}
    rows, why = contracts.contracts(row, "nba", registry)
    assert why is None
    assert [(r["direction"], r["outcome"], r["home"]) for r in rows] == [
        ("away", 1, "Hosts"),
        ("home", 0, "Hosts"),
    ]
    assert (
        contracts.contracts(row, "cbb", registry)[1] == "other_or_unidentified_league"
    )
    assert (
        contracts.contracts(row | {"outcomePrices": [0.5, 0.5]}, "nba", registry)[1]
        == "unconfirmed_settlement"
    )
    assert (
        contracts.contracts(
            row
            | {"events": [row["events"][0] | {"startTime": "2026-03-01T12:00:00Z"}]},
            "nba",
            registry,
        )[1]
        == "event_start_mismatch"
    )


def test_multiple_contracts_for_one_fixture_direction_are_excluded():
    row = {"fixture_id": "unique-game", "market": "match_winner", "direction": "draw"}
    kept, excluded = freeze.gate_fixtures(
        [row | {"token_id": "1"}, row | {"token_id": "2"}]
    )
    assert kept == []
    assert excluded[0]["tokens"] == ["1", "2"]
    assert freeze.score_outcomes((2, 1)) == {
        "home": 1,
        "draw": 0,
        "away": 0,
        "over": 1,
        "under": 0,
    }
