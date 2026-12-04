import gzip
import json
from types import SimpleNamespace

from tests.test_handicap_probabilities import ARCHIVE
from tests.test_handicap_review import soccer_snapshot
from tools.analysis import handicap_capture as capture


def test_selected_markets_and_fixture_revisions_round_trip_to_sealed_study(tmp_path, monkeypatch):
    # Replay one unaltered archive batch, preserving the actual request token order.
    manifest = json.loads((ARCHIVE / "manifest.json").read_bytes())
    responses, receipts = {}, {}
    for item in [*manifest["markets"], manifest["books"]]:
        source = item["source"]
        body = gzip.decompress((ARCHIVE / f"{source}.json.gz").read_bytes())
        raw = (ARCHIVE / f"{source}-receipt.json").read_bytes()
        request = json.loads(raw)["request"]
        responses[request["url"]] = (request, SimpleNamespace(
            raw=body, sha256=item["body_sha256"], receipt_sha256=item["receipt_sha256"], payload=json.loads(body)))
        receipts[item["receipt_sha256"]] = {"content": raw}
    monkeypatch.setattr(capture.snapshots, "read_snapshot", lambda conn, digest: receipts[digest])
    sealed = {}

    def fetch(url, body=None):
        request, response = responses[url]
        assert request["body"] == body
        return response

    store = SimpleNamespace(fetch=fetch, conn=None, save=sealed.setdefault, latest=sealed.get)
    soccer = soccer_snapshot()
    fixtures = {soccer["fixture"]["id"]: soccer}
    nba_event = next(res.payload for _, res in responses.values()
                     if isinstance(res.payload, dict) and res.payload["slug"].startswith("nba-"))
    nba_fixture = {"id": "nba-fixture", "sport": "basketball", "base_slug": nba_event["slug"],
                   "events": [{"id": nba_event["id"]}]}
    fields = {"fixture": nba_fixture, "observed_at": soccer["observed_at"]}
    fixtures["nba-fixture"] = {**fields, "sha256": capture.common.document_digest(fields)}
    picks = [(soccer["fixture"]["id"], soccer["fixture"]["events"][0]["id"], manifest["markets"][0]["market_id"]),
             ("nba-fixture", nba_event["id"], manifest["markets"][1]["market_id"])]
    output = tmp_path / "export"
    report = capture.capture(store, fixtures, picks, output)
    evidence = json.loads((output / "research-receipt.json").read_bytes())
    assert report["formal_entries"] == 0 and report["one_share_scenarios"] == 1
    assert sealed[evidence["review"]["key"]] == report
    assert sealed[evidence["inputs"]["key"]]["fixtures"] == json.loads((output / "fixtures.json").read_bytes())
    assert capture.preview(output, json.loads((output / "fixtures.json").read_bytes())) == report
