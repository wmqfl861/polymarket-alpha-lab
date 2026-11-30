from copy import deepcopy
from datetime import UTC, datetime, timedelta
import gzip
import json
from pathlib import Path

import pytest

from polymarket_alpha_lab.papersim import news_iteration as iteration


P = iteration.PREFIX
HERE = Path(__file__).resolve().parents[1]
NOW = datetime(2026, 11, 30, 12, tzinfo=UTC)


class MemoryStore:
    def __init__(self, originals=()):
        self.docs = {key: (doc, digest) for key, doc, digest in originals}

    def latest(self, key):
        return self.docs[key][0] if key in self.docs else None

    def save(self, key, document):
        return self.docs.setdefault(key, (deepcopy(document), iteration.digest(document)))[0]

    def keys(self, prefix):
        return {key for key in self.docs if key.startswith(prefix)}

    def records(self, prefix, *, with_sha256=False):
        return [(key, *self.docs[key]) if with_sha256 else (key, self.docs[key][0])
                for key in sorted(self.keys(prefix))]


def stored_originals():
    path = HERE / "docs/paper-sim/research/phase-zero-20261128/forward-20261129/increment-1517-originals.json.gz"
    items = []
    for digest, raw in json.loads(gzip.decompress(path.read_bytes()))["blobs"].items():
        envelope = json.loads(raw)
        if isinstance(envelope, dict) and "document" in envelope:
            items.append((envelope["key"], envelope["document"], digest))
    return MemoryStore(items)


def nba(**_):
    return {"evidence": [], "status": "no_registered_games", "coverage": {}, "model_comparison": {}}


def run(store, now, analyst):
    return iteration.run_cycle(store, clock=lambda: now, feeds_reader=lambda *_: [],
                               nba_reader=nba, analyst=analyst)


def choose(packet):
    return {"candidate": "adaptive_mix", "reason": "Compare on independent forward matches.",
            "evidence_ids": [packet["evidence"][0]["id"]]}


def unexpected(*_):
    raise AssertionError("The review must not be repeated")


def test_display_references_bind_to_frozen_evidence_ids_without_changing_packet(monkeypatch):
    packet = {"task": "Compare football.", "evidence": [{"id": "euro-scores/abc"}, {"id": "club/source/def"}]}
    def answer(request):
        assert [r["id"] for r in request["evidence"]] == ["E01", "E02"]
        return {"candidate": "team_news", "reason": "Compare.", "evidence_ids": ["E01", "E02"]}
    monkeypatch.setattr(iteration, "review_packet", answer)
    assert iteration.review_candidates(packet)["evidence_ids"] == [r["id"] for r in packet["evidence"]]
    assert packet["evidence"][0]["id"] == "euro-scores/abc"


def test_daily_decision_uses_real_sealed_history_and_never_backfills_forecasts():
    store = stored_originals()
    first = run(store, NOW, choose)
    assert first["counts"]["settled_pairs"] == 2
    assert first["prospective"]["sealed"] == 0 and first["status"] == "selected"
    packet = store.latest(first["packet_key"])
    assert first["latest_choice"]["packet_sha256"] == iteration.digest(packet)
    assert first["active_candidate"] == "adaptive_mix" and len(store.keys(P + "reviews/")) == 1
    assert run(store, NOW + timedelta(minutes=5), unexpected)["repeat"]
    next_day = run(store, NOW + timedelta(days=1), unexpected)
    assert next_day["status"] == "unchanged_evidence" and next_day["active_decision_key"] == first["active_decision_key"]


def test_failed_review_cannot_select_and_retry_uses_identical_frozen_packet():
    store = stored_originals()
    def wrong(packet):
        return {**choose(packet), "evidence_ids": [packet["evidence"][1]["id"]]}

    first = run(store, NOW, wrong)
    assert first["status"] == "codex_missing_football_score_reference" and first["active_candidate"] is None
    assert run(store, NOW + timedelta(minutes=2), unexpected)["repeat"]
    packet = store.latest(first["packet_key"])
    retry = run(store, NOW + timedelta(hours=1), choose)
    assert retry["status"] == "selected" and retry["latest_choice"]["packet_sha256"] == iteration.digest(packet)
    assert len(store.keys(P + "forecasts/")) == 0


def test_updated_response_contract_keeps_failed_receipt_and_uses_the_same_packet(monkeypatch):
    store = stored_originals()
    def invalid(_):
        raise iteration.CodexReviewError("codex_response_invalid")

    run(store, NOW, invalid)
    first_attempts = store.keys(P + "attempts/")
    assert len(first_attempts) == 1
    packet_key, packet = store.records(P + "packets/")[0]
    monkeypatch.setattr(iteration, "OUTPUT_SCHEMA_VERSION", "revised-schema")
    blocked = run(store, NOW + timedelta(minutes=1), unexpected)
    assert blocked["status"] == "codex_response_invalid"
    result = run(store, NOW + timedelta(hours=1), choose)
    assert result["status"] == "selected" and result["packet_key"] == packet_key
    assert result["latest_choice"]["packet_sha256"] == iteration.digest(packet)
    assert first_attempts == store.keys(P + "attempts/")


@pytest.mark.parametrize("code", ["codex_rate_limited", "codex_auth_unavailable", "codex_provider_refused"])
def test_terminal_receipt_stops_the_utc_day_through_schema_changes(monkeypatch, code):
    store = stored_originals()
    def refuse(_):
        raise iteration.CodexReviewError(code)

    assert run(store, NOW, refuse)["status"] == code
    monkeypatch.setattr(iteration, "OUTPUT_SCHEMA_VERSION", "another-schema")
    assert run(store, NOW + timedelta(hours=3), unexpected)["status"] == code
    assert len(store.keys(P + "attempts/")) == 1
    assert run(store, NOW + timedelta(days=1), choose)["status"] == "selected"


def test_transient_retries_are_limited_across_old_failures_schema_and_unfinished_calls(monkeypatch):
    store = stored_originals()
    day = NOW.date().isoformat()
    store.save(P + "attempts/" + day + "/old-schema/09", {"status": "codex_response_invalid"})
    store.save(P + "call-starts/" + day + "/10", {"at_utc": NOW.replace(hour=10).isoformat()})
    def fail(_):
        raise iteration.CodexReviewError("codex_timeout")
    assert run(store, NOW, fail)["status"] == "codex_timeout"
    monkeypatch.setattr(iteration, "OUTPUT_SCHEMA_VERSION", "new-schema")
    assert run(store, NOW + timedelta(hours=1), fail)["status"] == "codex_timeout"
    assert run(store, NOW + timedelta(hours=2), unexpected)["status"] == "codex_daily_retry_limit"
    assert run(store, NOW + timedelta(days=1), choose)["status"] == "selected"


def test_scheduled_cycle_archives_feeds_and_seals_three_tracks_without_historical_choice(monkeypatch):
    store = stored_originals()
    historical = run(store, NOW, choose)
    expected = historical["latest_choice"]
    absolute = NOW + timedelta(minutes=1)
    probs = {"home": .5, "draw": .3, "away": .2}
    row = {"prediction_key": "new/forward", "fixture_id": "10", "league": "scop", "status": "upcoming",
           "decision_at_utc": absolute.isoformat(), "observed_at_utc": absolute.isoformat(),
           "kickoff_utc": (absolute + timedelta(minutes=26)).isoformat(), "observation_sha256": "a" * 64,
           "baseline": probs, "news": {}, "market": probs, "prior_settled_pairs": 2,
           "weights_before": {"baseline": .5, "context": .5}, "result": None,
           "variant_probabilities": {"baseline": probs, "bayesian_average": probs, "context": probs}}
    saved = iteration.evaluate
    def evaluate(*args, **kwargs):
        return {**saved(*args, **kwargs), "predictions": [row]}
    monkeypatch.setattr(iteration, "evaluate", evaluate)
    monkeypatch.setattr(iteration, "review_packet", unexpected)
    feeds = []
    def archive(*_):
        feeds.append(absolute.date())
        return [{"source": "club", "status": "archived"}]
    cycle = iteration.run_cycle(store, clock=lambda: absolute, feeds_reader=archive, nba_reader=unexpected)
    assert cycle["status"] == "fixed_tracks_only" and cycle["model_calls"] == 0
    assert cycle["active_candidate"] is cycle["latest_choice"] is cycle["packet_key"] is None
    assert cycle["weights"] == historical["weights"] and feeds == [absolute.date()]
    assert cycle["club_feed_status"] == {"club": "archived"}
    forecast = store.latest(P + "forecasts/new/forward")
    assert forecast["probabilities"] == row["variant_probabilities"]
    assert forecast["candidate"] is forecast["decision_key"] is forecast["selected_probability"] is None
    assert store.latest(expected["key"]) == expected
    row.update(status="settled", result={"label": "home", "available_at_utc": (NOW + timedelta(hours=4)).isoformat()})
    data = iteration.live_scores(store, [row])
    assert data["paired_with_market"]["n"] == 1 and data["selected_vs_baseline"]["n"] == 0
    assert set(data["paired"]["scores"]) == set(row["variant_probabilities"])


def test_only_prior_decision_is_sealed_and_scored_once_at_original_probabilities():
    store = MemoryStore()
    probs = {"home": .5, "draw": .3, "away": .2}
    row = {"prediction_key": "test/forward", "fixture_id": "10", "league": "scop", "status": "upcoming",
           "decision_at_utc": NOW.isoformat(), "observed_at_utc": NOW.isoformat(),
           "kickoff_utc": (NOW + timedelta(minutes=26)).isoformat(), "observation_sha256": "f" * 64,
           "baseline": probs, "news": {}, "market": probs, "prior_settled_pairs": 2,
           "weights_before": {"baseline": .5, "context": .5}, "result": None,
           "variant_probabilities": {"baseline": probs, "bayesian_average": probs, "context": None}}
    report = {"predictions": [row]}
    earlier = {"key": "older", "available_at_utc": (NOW - timedelta(minutes=5)).isoformat(),
               "review": {"candidate": "team_news"}}
    tied = {"key": "new", "available_at_utc": NOW.isoformat(), "review": {"candidate": "adaptive_mix"}}
    iteration.record_live(store, report, [earlier, tied], NOW - timedelta(days=1), lambda: NOW + timedelta(minutes=1))
    saved = store.records(P + "forecasts/")[0][1]
    assert saved["decision_key"] == "older" and saved["context_fallback"] and saved["selected_probability"] == probs
    iteration.record_live(store, report, [tied], NOW - timedelta(days=1), lambda: NOW + timedelta(minutes=3))
    assert len(store.keys(P + "forecasts/")) == 1
    later = (NOW + timedelta(hours=3)).isoformat()
    row.update(status="settled", result={"label": "home", "available_at_utc": later},
               variant_probabilities={"baseline": None})
    scored = iteration.live_scores(store, [row])
    assert scored["settled"] == 1 and scored["selected_vs_baseline"]["n"] == 1
    assert scored["selected_vs_baseline"]["scores"]["codex_selected"]["brier"] == .38
    assert scored["selected_vs_market"]["n"] == scored["adaptive_vs_market"]["n"] == 1
    assert scored["paired"]["n"] == 0
    row.update(status="conflicting_source_records")
    assert iteration.live_scores(store, [row])["source_conflicts"] == 1
    row.update(status="upcoming", prediction_key="late/forward")
    iteration.record_live(store, report, [earlier], NOW, lambda: NOW + timedelta(minutes=8))
    assert len(store.keys(P + "forecasts/")) == 1
