from copy import deepcopy
from hashlib import sha256
import json
from types import SimpleNamespace

import pytest

from tests.test_handicap_probabilities import fixture_market
from tools.analysis import handicap_capture as capture
from tools.analysis import sports_handicap_quotes as quotes


AT = "2026-11-30T06:50:20Z"
BOOKS = capture.pm.CLOB_BASE_URL + "/books"


def fixture_events():
    fixture, child, first = fixture_market("football")
    root = {**child, "id": str(child["parentEventId"]), "slug": fixture["base_slug"]}
    second = next(m for m in child["markets"] if m["sportsMarketType"] == "spreads" and m["id"] != first["id"])
    root["markets"] = [deepcopy(first)]
    child["markets"] = [deepcopy(first), deepcopy(second)]
    fixture["events"] = [{"id": event["id"], "slug": event["slug"]} for event in (root, child)]
    return fixture, root, child


class Store:
    def __init__(self, monkeypatch, events):
        self.events = {capture.pm.GAMMA_EVENTS_URL + "/" + event["id"]: event for event in events}
        self.calls = []
        self.saved = {}
        self.receipts = {}
        self.conn = None
        monkeypatch.setattr(capture.snapshots, "read_snapshot", lambda conn, digest: self.receipts[digest])

    def fetch(self, url, body=None):
        self.calls.append((url, body))
        value = [] if url == BOOKS else self.events[url]
        raw = json.dumps(value).encode()
        digest = sha256(raw).hexdigest()
        request = {"method": "POST" if body else "GET", "url": url, "body": body}
        receipt = {"request": request, "request_key": "papersim/euro-soccer-study/v1/requests/"
                   + capture.common.document_digest(request), "body_sha256": digest, "requested_at": AT, "received_at": AT}
        evidence = json.dumps(receipt).encode()
        receipt_digest = sha256(evidence).hexdigest()
        self.receipts[receipt_digest] = {"content": evidence}
        return SimpleNamespace(raw=raw, sha256=digest, receipt_sha256=receipt_digest, payload=value)

    def save(self, key, value):
        return self.saved.setdefault(key, value)

    def latest(self, key):
        return self.saved.get(key)


def discover(store, fixture, output, repeat=False):
    row = {"fixture": fixture, "observed_at": AT}
    row["sha256"] = capture.common.document_digest(row)
    ids = [fixture["id"]] * (2 if repeat else 1)
    return capture.capture(store, {fixture["id"]: row}, [], output, fixture_ids=ids)


def test_root_and_more_markets_share_one_batch_and_each_registered_response(tmp_path, monkeypatch):
    fixture, root, child = fixture_events()
    fixture["events"].append({"id": "777", "slug": fixture["base_slug"] + "-first-half"})
    # Dynamic listing values may differ between the two Gamma events.
    child["markets"][0]["volume"] = 100
    store = Store(monkeypatch, (root, child))
    out = tmp_path / "capture"
    report = discover(store, fixture, out, repeat=True)
    assert len(report["markets"]) == 2 and report["formal_entries"] == report["one_share_scenarios"] == 0
    manifest = json.loads((out / "manifest.json").read_bytes())
    assert manifest["ask_depth_method"] == quotes.DEPTH_METHOD
    cover = manifest["fixture_discovery"][fixture["id"]]
    assert cover["status"] == "spreads_found" and cover["market_ids"] == [m["id"] for m in child["markets"]]
    assert [url for url, _ in store.calls] == [*store.events, BOOKS]
    assert len({r["token_id"] for r in store.calls[-1][1]}) == 4
    evidence = json.loads((out / "research-receipt.json").read_bytes())
    assert store.saved[evidence["inputs"]["key"]]["manifest"] == manifest
    reads = []
    original = quotes.registered

    def read(directory, entry):
        reads.append(entry["source"])
        return original(directory, entry)

    monkeypatch.setattr(quotes, "registered", read)
    assert report == capture.preview(out, json.loads((out / "fixtures.json").read_bytes()))
    assert sorted(reads) == sorted([ref["source"] for ref in cover["events"]] + [manifest["books"]["source"]])


def test_fixture_alias_and_model_input_round_trip_through_spread_discovery(tmp_path, monkeypatch):
    fixture, root, child = fixture_events()
    fixture["model"]["observed_at"] = AT
    key = "registered-football-fixture"
    source = {"fixture": fixture, "registered_fixture_id": key, "observed_at": AT}
    row = {**source, "sha256": capture.common.document_digest(source)}
    out = tmp_path / "capture"
    report = capture.capture(Store(monkeypatch, (root, child)), {key: row}, [], out, fixture_ids=[key])
    assert list(report["fixture_discovery"]) == [key]
    assert report["markets"][0]["forecast"]["fixture_id"] == key
    assert report["markets"][0]["forecast"]["model_sha256"] == fixture["model"]["sha256"]
    assert report == capture.preview(out, [row])
    with pytest.raises(ValueError, match="digest invalid"):
        capture.preview(out, [row | {"registered_fixture_id": fixture["id"]}])


@pytest.mark.parametrize("change", ["different_tokens", "different_condition", "different_margin", "alias_conflict",
                                    "event_time", "team", "game_id", "both_nonnumeric", "unregistered_slug"])
def test_fixture_discovery_rejects_conflicting_market_or_event_before_books(tmp_path, monkeypatch, change):
    fixture, root, child = fixture_events()
    if change == "different_tokens":
        child["markets"][0]["clobTokenIds"] = '["111","222"]'
    elif change == "different_condition":
        child["markets"][0]["conditionId"] = "0x" + "e" * 64
    elif change == "different_margin":
        child["markets"][0]["line"] = 9.5
    elif change == "alias_conflict":
        child["markets"][0].update(id="555", question="Other giving team")
    elif change == "team":
        child["teams"] = deepcopy(child["teams"])
        child["teams"][0].update(id=12345678, name="Unexpected")
    elif change == "event_time":
        child["startTime"] = "2026-12-01T22:00:00Z"
    elif change == "game_id":
        child["gameId"] = 12345678
    elif change == "both_nonnumeric":
        root["gameId"] = fixture["game_id"] = "invalid"
    else:
        child["slug"] += "-in-play"
    store = Store(monkeypatch, (root, child))
    with pytest.raises(ValueError, match="conflicting|disagree"):
        discover(store, fixture, tmp_path / "capture")
    assert BOOKS not in [url for url, _ in store.calls]
    assert not (tmp_path / "capture").exists()


def test_equivalent_alias_with_distinct_market_id_and_same_condition_is_selected_once(tmp_path, monkeypatch):
    fixture, root, child = fixture_events()
    child["markets"][0]["id"] = "555"
    store = Store(monkeypatch, (root, child))
    result = discover(store, fixture, tmp_path / "capture")
    assert [m["market_id"] for m in result["markets"]] == [root["markets"][0]["id"], child["markets"][1]["id"]]
    assert len(store.calls[-1][1]) == 4


def test_explicit_market_binds_fixture_metadata_without_a_model(tmp_path, monkeypatch):
    fixture, root, _ = fixture_events()
    fixture.pop("model")
    fixture["kickoff"] = "2026-12-01T22:00:00Z"
    store = Store(monkeypatch, (root,))
    fields = {"fixture": fixture, "observed_at": AT}
    row = {**fields, "sha256": capture.common.document_digest(fields)}
    selection = [(fixture["id"], root["id"], root["markets"][0]["id"])]
    with pytest.raises(ValueError, match="disagree"):
        capture.capture(store, {fixture["id"]: row}, selection, tmp_path / "capture")
    assert [url for url, _ in store.calls] == list(store.events)


def test_fixture_without_supported_spread_has_replayable_gamma_evidence_and_no_book_request(tmp_path, monkeypatch):
    fixture, root, child = fixture_events()
    root["markets"] = [{**root["markets"][0], "active": False}]
    child["markets"] = [{**child["markets"][1], "question": "3-way handicap"}]
    store = Store(monkeypatch, (root, child))
    output = tmp_path / "capture"
    result = discover(store, fixture, output)
    cover = result["fixture_discovery"][fixture["id"]]
    assert cover["status"] == "no_supported_open_spread" and cover["unverified_market_ids"] == [child["markets"][0]["id"]]
    assert result["received_at"] is result["batch_sha256"] is None
    assert [url for url, _ in store.calls] == list(store.events)
    assert [capture.registered(output, item)[0]["id"] for item in cover["events"]] == [root["id"], child["id"]]
    manifest_path = output / "manifest.json"
    manifest = json.loads(manifest_path.read_bytes())
    assert "books" not in manifest
    fixtures = json.loads((output / "fixtures.json").read_bytes())
    assert capture.preview(output, fixtures) == result
    manifest["fixture_discovery"][fixture["id"]]["unverified_market_ids"] = []
    manifest_path.write_text(json.dumps(manifest))
    with pytest.raises(ValueError, match="differs from registered events"):
        capture.preview(output, fixtures)


def test_unregistered_event_and_excess_batch_never_request_books(tmp_path, monkeypatch):
    fixture, root, child = fixture_events()
    store = Store(monkeypatch, (root, child))
    monkeypatch.setattr(capture.operating_sports_capture, "MAX_BATCH", 2)
    with pytest.raises(ValueError, match="exceed one registered book batch"):
        discover(store, fixture, tmp_path / "excess")
    assert BOOKS not in [url for url, _ in store.calls]
    fixture["events"] = [{"id": "333", "slug": fixture["base_slug"] + "-unrelated"}]
    store.calls.clear()
    empty = discover(store, fixture, tmp_path / "empty")
    assert empty["fixture_discovery"][fixture["id"]]["status"] == "no_registered_fixture_event"
    assert not store.calls


def test_dedicated_root_is_verified_and_keeps_old_exact_margin_only_archive_replayable(tmp_path, monkeypatch):
    fixture, root, _ = fixture_events()
    fixture["root_event_id"] = root["id"]
    fixture["events"] = [{"id": "1234", "slug": fixture["base_slug"] + "-exact-margin"}]
    fixture["model"]["observed_at"] = AT
    store = Store(monkeypatch, (root,))
    out = tmp_path / "new"
    report = discover(store, fixture, out)
    fixture_id = fixture["id"]
    assert report["fixture_discovery"][fixture_id]["market_ids"] == [root["markets"][0]["id"]]
    assert report["markets"][0]["forecast"]["model_sha256"] == fixture["model"]["sha256"]
    assert [url for url, _ in store.calls] == [*store.events, BOOKS]
    sealed = json.loads((out / "fixtures.json").read_bytes())
    assert sealed[0]["fixture"]["events"] == [{"id": "1234", "slug": fixture["base_slug"] + "-exact-margin"}]
    assert capture.preview(out, sealed) == report

    # Old captures sealed this exact fixture as missing its parent and contain no source or book.
    output = tmp_path / "historical"
    output.mkdir()
    old_detail = {"events": [], "market_ids": [], "unverified_market_ids": [], "status": "no_registered_fixture_event"}
    old_manifest = {"markets": [], "fixture_discovery": {fixture_id: old_detail}}
    (output / "manifest.json").write_text(json.dumps(old_manifest))
    old = capture.preview(output, sealed)
    assert old["fixture_discovery"] == old_manifest["fixture_discovery"] and not old["markets"]
    assert old["batch_sha256"] is None
    old_manifest["fixture_event_method"] = "unrecognized"
    (output / "manifest.json").write_text(json.dumps(old_manifest))
    with pytest.raises(ValueError, match="unknown spread fixture event method"):
        capture.preview(output, sealed)


@pytest.mark.parametrize("change", ["conflicting_id", "conflicting_slug", "game_id", "kickoff", "teams", "closed"])
def test_separately_registered_root_fails_closed_before_books(tmp_path, monkeypatch, change):
    fixture, root, _ = fixture_events()
    fixture["root_event_id"] = root["id"]
    fixture["events"] = [{"id": "1234", "slug": fixture["base_slug"] + "-exact-margin"}]
    if change == "conflicting_id":
        fixture["events"].append({"id": "555", "slug": fixture["base_slug"]})
    elif change == "conflicting_slug":
        fixture["events"][0]["id"] = root["id"]
    elif change == "game_id":
        root["gameId"] = "555"
    elif change == "kickoff":
        root["startTime"] = "2026-12-01T00:00:00Z"
    elif change == "teams":
        root["teams"] = deepcopy(root["teams"])
        root["teams"][0].update(id=555, name="Different Team")
    else:
        root["closed"] = True
    store = Store(monkeypatch, (root,))
    with pytest.raises(ValueError, match="conflicting|disagree"):
        discover(store, fixture, tmp_path / "output")
    assert BOOKS not in [url for url, _ in store.calls]
