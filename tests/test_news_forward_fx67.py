"""Registered cutoff, blocked interval and actual pre-kickoff custody for FX-67."""

from datetime import timedelta
import gzip
from hashlib import sha256
import json
from pathlib import Path

import pytest

from tools.analysis import news_forward_fx67 as study


def originals():
    path = Path(__file__).resolve().parents[1] / (
        "docs/paper-sim/research/phase-zero-20261128/forward-20261129/increment-1517-originals.json.gz"
    )
    sources = {}
    for digest, raw in json.loads(gzip.decompress(path.read_bytes()))["blobs"].items():
        envelope = json.loads(raw)
        if isinstance(envelope, dict) and "document" in envelope:
            document = envelope["document"]
            if document.get("slot") == "forward" or document.get("kind") == "result":
                sources[envelope["key"]] = document, digest, study.utc(document["observed_at"])
    return sources


def test_preexisting_fixtures_and_scope_require_registered_source_seals():
    docs = originals()
    end = study.utc("2026-11-29T15:17:49.551020+00:00")
    earlier = end - timedelta(days=2)
    old = study.prior_fixtures(docs, end)
    excluded = {(row["league"], row["fixture_id"]) for row in old}
    assert excluded == {("bel1", "5811825"), ("tur", "5904813")}
    assert study.prior_fixtures(docs, earlier) == []
    assert study.score_rows(docs, excluded, earlier, end)[0] == []
    eligible, gaps = study.score_rows(docs, set(), earlier, end)
    assert not gaps and len(eligible) == 2
    assert study.score_rows(docs, set(), study.utc(eligible[0]["kickoff"]), end)[0] == eligible[1:]
    assert all(set(row["brier"]) == {"baseline", "context", "market"} for row in eligible)
    key = next(k for k in docs if k.endswith("/forward") and docs[k][0]["fixture_id"] == eligible[0]["fixture_id"])
    doc, digest, _ = docs[key]
    docs[key] = doc, digest, end
    remaining, gaps = study.score_rows(docs, set(), earlier, end)
    assert remaining == eligible[1:]
    assert gaps["observation_registered_outside_forward"] == 1


def test_only_a_bound_pre_kickoff_adaptive_seal_contributes():
    docs = originals()
    end = study.utc("2026-11-29T15:17:49.551020+00:00")
    start = end - timedelta(days=2)
    model = [(key, doc, digest) for key, (doc, digest, _) in docs.items()]
    original = study.evaluate(study.build_europe_rows(model), as_of=end)["predictions"][0]
    key = original["prediction_key"]
    doc, digest, at = docs[key]
    saved = {
        "kind": "prospective_forecast", "version": study.VERSION, "amount_cny": 0, "research_only": True,
        "fixture_id": doc["fixture_id"], "league": doc["league"], "kickoff_utc": doc["kickoff"],
        "source_sha256": digest, "prediction_key": key, "sealed_at_utc": at.isoformat(),
        "probabilities": original["variant_probabilities"], "market": original["market"],
    }
    live_key = study.LIVE_PREFIX + key

    def adaptive_seals(live, stored_at):
        receipt = sha256(study.archive.document_bytes(live_key, live)).hexdigest()
        docs[live_key] = live, receipt, stored_at
        eligible, _ = study.score_rows(docs, set(), start, end)
        return [(row["fixture_id"], row["prospective_iteration_forecast_sha256"]) for row in eligible
                if "bayesian_average" in row["brier"]]

    assert [item[0] for item in adaptive_seals(saved, at)] == [doc["fixture_id"]]
    assert adaptive_seals(dict(saved, fixture_id="1"), at) == []
    assert adaptive_seals(dict(saved, source_sha256="0" * 64), at) == []
    assert adaptive_seals(dict(saved, market=None), at) == []
    assert adaptive_seals(saved, end) == []


@pytest.mark.parametrize(("gain", "expected"), [(0.01, "improved"), (0.0, "no_improvement")])
def test_single_registered_300_game_decision_and_descriptive_denominators(gain, expected):
    sunday = study.utc("2027-03-07T23:00:00+00:00")
    rows = []
    for i in range(301):
        losses = {"baseline": 0.6, "context": 0.6 - gain, "market": 0.5}
        if i < 290:
            losses["bayesian_average"] = 0.59
        rows.append({"kickoff": (sunday + timedelta(days=i % 2)).isoformat(),
                     "gain": gain if i < 300 else -2, "max_change_pp": 0.1, "brier": losses})
    result = study.summarize(rows, study.DEADLINE)
    assert result["decision"] == expected
    assert result["decision_cohort"] == 300 and result["eligible_at_cutoff"] == 301
    assert result["mean_brier_gain"] == pytest.approx(gain)
    assert result["utc_week_interval"]["weeks"] == 2
    assert result["track_minus_market"]["bayesian_average"]["n"] == 290
    assert study.summarize(rows[:299], study.DEADLINE)["decision"] == "insufficient_at_deadline"
