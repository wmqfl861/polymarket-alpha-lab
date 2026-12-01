"""FX-74. Identify both buy tokens from the sealed single-fixture Gamma event."""

from datetime import datetime, timedelta
import gzip
from hashlib import sha256
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from polymarket_alpha_lab.papersim import close_window, named_soccer_total, prepare, prepare_capture, prepare_inputs, scan
from polymarket_alpha_lab.papersim.adapters import polymarket
from polymarket_alpha_lab.papersim.d1compare import journal


ROOT = Path(__file__).resolve().parents[1]
RECEIPT = ROOT / "docs/paper-sim/design/fx-44/2026-12-01-epl-fixture-total.json"
ORIGINAL = ROOT / "docs/paper-sim/research/full-review-20261201/fx74/gamma-0451-original.json.gz"


def sealed_event():
    receipt = json.loads(RECEIPT.read_bytes())
    body = gzip.decompress(ORIGINAL.read_bytes())
    assert sha256(body).hexdigest() == receipt["originals"]["event"]["sha256"]
    event = json.loads(body)
    market = next(m for m in event["markets"] if m["id"] == receipt["market_id"])
    return receipt, event, market


def test_sealed_named_total_binds_over_and_under_in_preparation_and_close_window():
    receipt, event, raw = sealed_event()
    observed = datetime.fromisoformat(receipt["originals"]["event"]["received_at"])
    # A league page wraps events in an array. The event bytes also work
    # directly for the scheduled-fixture reader used by the public scan.
    page = json.dumps([event]).encode()
    target_row = next(m for m in journal.gamma_page_index(page)["markets"]
                      if m["market_id"] == receipt["market_id"])
    entry = journal.capture(polymarket.GAMMA_EVENTS_URL, observed, {"sequence": 1}, page)
    row = {"page": {"markets": [target_row]}, "sequence": 1, "source_kind": polymarket.SOURCE_KIND_GAMMA,
           "content_sha256": entry.content_sha256, "request_meta": {"query": {"tag_slug": "soccer"}},
           "status": "received", "window_status": "in_window", "source_observed_at": None}
    binding = {"binding_status": "unresolved_outcomes", "condition_id": raw["conditionId"], "market_id": raw["id"],
               "slug": raw["slug"], "side_tokens": {}, "book_tokens": sorted(receipt["tokens"].values()),
               "observations": [{"sequence": 1, "path": target_row["path"]}]}
    manifest = {"scope": {"tag_slugs": ["soccer"]}, "requests": [row], "markets": [binding]}
    queue = scan.QueueScanConfig(queue="test", lineage="club-soccer/over_under", market_type="over_under",
                                 model_key="soccer", data_source_version="fixture")
    config = scan.ScanConfig(team="test", queues=(queue,))
    targets, rejected = prepare_capture._targets(config, manifest, [entry])
    assert rejected == []
    assert len(targets) == 2
    capture = prepare._Capture(manifest, observed - timedelta(seconds=1), observed,
                               {1: prepare._Response(row, entry)}, {raw["conditionId"]: binding}, {}, {})
    for (condition, kind, side), (target, _, _) in targets.items():
        market, original, _, tokens = prepare._gamma_market(capture, prepare_inputs._selection(target, config, queue), [])
        assert tokens == {"YES": receipt["tokens"]["Over"], "NO": receipt["tokens"]["Under"]}
        assert market.fee_rate_bps == 500.0
        assert target["model_side"] == {"YES": "over", "NO": "under"}[side]
        assert original["outcomes"] == raw["outcomes"]
        assert prepare_inputs._soccer_terms(target, market, event, raw, "Coventry City", "Ipswich Town") == (2.5, None)
        candidate = {"condition_id": condition, "market_slug": raw["slug"], "yes_token_id": tokens["YES"],
                     "no_token_id": tokens["NO"], "event_start_at": datetime.fromisoformat(receipt["kickoff"])}
        request = SimpleNamespace(market_kind=kind, market_id=raw["id"], question=raw["question"])
        assert close_window._market_boundary(capture, candidate, request)["sources"][0]["snapshot_sha256"] == entry.content_sha256

    reversed_raw = {**raw, "outcomes": ["Under", "Over"],
                    "clobTokenIds": [receipt["tokens"]["Under"], receipt["tokens"]["Over"]]}
    assert named_soccer_total.bind(event, reversed_raw) == named_soccer_total.bind(event, raw)
    assert named_soccer_total.binary_view(reversed_raw, named_soccer_total.bind(event, reversed_raw))["outcomes"] == ["No", "Yes"]


@pytest.mark.parametrize("mutation", ["threshold", "direction", "kickoff", "teams", "duplicate_token"])
def test_named_total_refuses_unverified_direction_or_fixture(mutation):
    _, event, market = sealed_event()
    if mutation == "threshold":
        market["description"] = market["description"].replace("3 or more goals", "4 or more goals")
    elif mutation == "direction":
        market["outcomes"] = ["Yes", "No"]
    elif mutation == "kickoff":
        market["gameStartTime"] = "2026-12-01T21:00:00Z"
    elif mutation == "teams":
        event["teams"][0]["name"] = "Other FC"
    else:
        token = json.loads(market["clobTokenIds"])[0]
        market["clobTokenIds"] = [token, token]
    assert named_soccer_total.bind(event, market) is None
