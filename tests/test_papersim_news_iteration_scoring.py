"""Prospective probabilities, source custody, clock ties and same-denominator scores."""
from copy import deepcopy
from datetime import UTC, datetime, timedelta
import gzip
from hashlib import sha256
import json
import math
from pathlib import Path

import pytest

from polymarket_alpha_lab.papersim import news_iteration_scoring as scoring
from polymarket_alpha_lab.papersim.euro_soccer_store import document_bytes

ARCHIVE = Path(__file__).resolve().parents[1] / "docs/paper-sim/research/phase-zero-20261128/forward-20261129/increment-1517-originals.json.gz"


@pytest.fixture(scope="module")
def originals():
    blobs = json.loads(gzip.decompress(ARCHIVE.read_bytes()))["blobs"]
    items = []
    for digest, raw in blobs.items():
        envelope = json.loads(raw)
        if isinstance(envelope, dict) and "document" in envelope:
            items.append((envelope["key"], envelope["document"], digest))
    return items


def seal(key, doc):
    return key, doc, sha256(document_bytes(key, doc)).hexdigest()


def changed(originals, kind, transform):
    records = []
    for key, doc, digest in deepcopy(originals):
        if doc["fixture_id"] == "5811825" and doc["kind"] == kind and (kind == "result" or doc["slot"] == "forward"):
            transform(doc)
            records.append(seal(key, doc))
        else:
            records.append((key, doc, digest))
    return records


def event_pair(rows, ident, start, likelihood, *, market=True, result_delay=10000):
    """Re-clock source-shaped normalized events to exercise statistical time boundaries."""
    template = next(row for row in rows if row["kind"] == "forecast")
    decision = start.isoformat()
    observed = (start + timedelta(milliseconds=1)).isoformat()
    prediction_key = f"{scoring.MODEL_VERSION}/{ident}/forward"
    row = dict(template, fixture_id=str(ident), prediction_key=prediction_key, document_id=str(ident), decision_at_utc=decision,
               observed_at_utc=observed, kickoff_utc=(start + timedelta(minutes=25)).isoformat(),
               baseline=dict(zip(scoring.DIRECTIONS, (likelihood[0], (1-likelihood[0])/2, (1-likelihood[0])/2))),
               context=dict(zip(scoring.DIRECTIONS, (likelihood[1], (1-likelihood[1])/2, (1-likelihood[1])/2))))
    if not market:
        row["market"] = None
    finish = start + timedelta(seconds=result_delay)
    final = {"kind": "result", "league": row["league"], "fixture_id": str(ident), "prediction_key": prediction_key,
             "document_id": row["document_id"], "decision_at_utc": decision, "forecast_sealed_at_utc": observed,
             "observed_at_utc": finish.isoformat(), "result": {"label": "home", "score": [1, 0],
             "received_at_utc": (finish-timedelta(seconds=1)).isoformat(), "available_at_utc": finish.isoformat(),
             "document_sha256": str(ident), "source_sha256": str(ident)}}
    return row, final


def test_real_published_originals_and_scores(originals):
    rows = scoring.build_europe_rows(originals)
    report = scoring.evaluate(rows, as_of="2026-11-29T15:17:49.551020Z")
    assert report["counts"]["settled"] == report["counts"]["settled_pairs"] == 2
    assert report["counts"]["gaps"] == {}
    assert report == scoring.evaluate(scoring.build_europe_rows(originals[::-1] + originals), as_of=report["as_of_utc"])
    assert report["expert_weights"]["context"] == pytest.approx(.5077771424953202)
    cohort = report["metrics"]["paired_market"]
    assert cohort["n"] == 2
    assert cohort["scores"]["market"]["log_loss"] == pytest.approx(.8303502007862169)
    assert cohort["scores"]["bayesian_average"]["brier"] == pytest.approx(.6837008174299641)
    for row in report["predictions"]:
        assert row["weights_before"] == dict(baseline=.5, context=.5)
        assert row["news"]["lineup_mode"] == "confirmed" and len(row["news"]["sides"]["home"]["starters"]) == 11
        assert row["sources"]["observation_sha256"] == row["observation_sha256"]
        assert row["prediction_key"].endswith("/forward")
        assert row["result"]["source_sha256"] and row["variant_probabilities"]["bayesian_average"] == row["outcome_probabilities"]


def test_upcoming_boundary_and_separate_result_clock(originals):
    rows = scoring.build_europe_rows(originals)
    assert scoring.evaluate(rows, as_of="2026-11-29T11:30:00Z")["predictions"] == []
    before = scoring.evaluate(rows, as_of="2026-11-29T12:15:00Z")
    assert before["counts"]["upcoming"] == 1 and before["predictions"][0]["result"] is None
    closed = scoring.evaluate(rows, as_of="2026-11-29T13:01:00Z")
    assert closed["counts"]["awaiting_result"] == 2 and not closed["updates"]
    one = next(row for row in rows if row["kind"] == "result")
    during = scoring.evaluate(rows, as_of=one["result"]["received_at_utc"])
    assert not any(row["result"] is not None for row in during["predictions"] if row["fixture_id"] == one["fixture_id"])
    with pytest.raises(ValueError, match="timezone"):
        scoring.evaluate(rows, as_of="2026-11-29T13:01:00")


def test_prior_only_updates_and_log_space(originals):
    base = scoring.build_europe_rows(originals)
    start = datetime(2026, 11, 28, 12, tzinfo=UTC)
    t = start + timedelta(seconds=10000)
    r1, f1 = event_pair(base,1,start,(.2,.8))
    r2, f2 = event_pair(base,2,t,(.8,.2))
    r3, f3 = event_pair(base,3,t+timedelta(seconds=1),(.5,.5),market=False)
    rows=[f3,r3,f1,r1,r2,f2]
    checkpoint = scoring.evaluate(rows, as_of=t+timedelta(seconds=2))
    a,b,c = checkpoint["predictions"]
    assert a["prior_settled_pairs"] == b["prior_settled_pairs"] == 0
    assert c["prior_settled_pairs"] == 1
    assert b["weights_before"] == {"baseline":.5, "context":.5}
    assert c["weights_before"] == pytest.approx({"baseline":.2, "context":.8})
    full=scoring.evaluate(rows,as_of=t+timedelta(days=1))
    assert full["expert_weights"] == pytest.approx(dict(baseline=.5,context=.5))
    assert full["metrics"]["paired_market"]["n"]==2
    assert full["metrics"]["paired_experts"]["n"]==3
    assert full["predictions"][1]["outcome_probabilities"]==b["outcome_probabilities"]
    assert scoring._weights([-100001.,-100000.])["baseline"]==pytest.approx(1/(1+math.e))


@pytest.mark.parametrize("change,why",[
    (lambda d: d["forecast"]["news"].update(fetched_at="2026-11-28T00:00:00Z"), "news_outside_forecast_window"),
    (lambda d: d["forecast"]["news"].update(lineup_mode="postgame"), "unknown_news_status"),
    (lambda d: d["forecast"]["news"]["home"].update(team_id="77"), "news_team_or_status_mismatch"),
    (lambda d: d["forecast"]["news"].update(blockers=["absent"]), "news_unavailable_or_blocked"),
    (lambda d: d["forecast"]["context"].update(home_win=1.2), "context_unavailable"),
])
def test_bad_news_falls_back_without_fitting_a_new_weight(originals,change,why):
    rows=scoring.build_europe_rows(changed(originals,"observation",change))
    out=scoring.evaluate(rows,as_of="2026-12-01T00:00:00Z")
    row=next(r for r in out["predictions"] if r["fixture_id"]=="5811825")
    assert row["context_gap"]==why and row["context"] is None
    assert row["outcome_probabilities"]==row["baseline"]
    assert row["market"] and len(out["updates"])==1


def test_invalidated_pregame_input_market_and_result_are_independent(originals):
    bad=changed(originals,"observation",lambda d: d["calendar_receipts"][0].update(received_at="2026-12-01T00:00:00Z"))
    r=scoring.evaluate(scoring.build_europe_rows(bad),as_of="2026-12-02T00:00:00Z")
    assert r["counts"]["predictions"]==1 and r["counts"]["gaps"]["invalid_baseline_or_input_receipts"]==1
    bad=changed(originals,"observation",lambda d:d["markets"]["fixture"].pop("fixture_id"))
    a=next(r for r in scoring.build_europe_rows(bad) if r["kind"]=="forecast" and r["fixture_id"]=="5811825")
    assert a["market"] is None and a["market_gap"]=="market_fixture_mismatch" and a["context"]
    bad=changed(originals,"result",lambda d:d["forward"]["receipt"].update(source="unverified_final"))
    r=scoring.evaluate(scoring.build_europe_rows(bad),as_of="2026-12-02T00:00:00Z")
    assert r["counts"]["awaiting_result"]==1 and r["counts"]["settled"]==1
    bad=changed(originals,"result",lambda d:d["forward"].update(observation_id="a"*64))
    r=scoring.evaluate(scoring.build_europe_rows(bad),as_of="2026-12-02T00:00:00Z")
    assert r["counts"]["gaps"]["unbound_or_superseded_result"]==1


def test_duplicate_conflicting_seals_do_not_supply_two_labels(originals):
    base=scoring.build_europe_rows(originals)
    start=datetime(2026,11,28,12,tzinfo=UTC)
    r,f=event_pair(base,1,start,(.2,.8))
    later=start+timedelta(hours=4)
    conflict=deepcopy(f)
    conflict["observed_at_utc"]=later.isoformat()
    conflict["result"].update(score=[0,1],label="away",available_at_utc=later.isoformat(),document_sha256="other")
    r2,f2=event_pair(base,2,later+timedelta(seconds=1),(.8,.2))
    answer=scoring.evaluate([r,f,conflict,r2,f2],as_of=later+timedelta(seconds=5))
    assert [u["action"] for u in answer["updates"]]==["settled_pair","retracted_conflicting_pair"]
    assert answer["counts"]["settled_pairs"]==0 and answer["counts"]["conflicting_source_records"]==1
    assert answer["predictions"][1]["weights_before"]==pytest.approx({"baseline":.5,"context":.5})
    assert answer["predictions"][1]["prior_settled_pairs"]==0


def test_custody_and_non_forward_windows(originals):
    key,doc,digest=next(r for r in originals if r[1].get("slot")=="forward")
    with pytest.raises(ValueError,match="SHA-256 mismatch"):
        scoring.build_europe_rows([(key,dict(doc,home_name="A"),digest)])
    assert not scoring.build_europe_rows([seal(key,dict(doc,model_version="future_model"))])
    assert not scoring.build_europe_rows([seal(key,dict(doc,kickoff="2026-11-28T00:00:00Z"))])
    assert not scoring.build_europe_rows([seal(key,dict(doc,status="postponed"))])
    assert not scoring.build_europe_rows([r for r in originals if r[1].get("slot")=="closing"])


def test_verified_baseline_only_result_is_scored_without_changing_prior(originals):
    base = scoring.build_europe_rows(originals)
    start = datetime(2026, 11, 28, 12, tzinfo=UTC)
    first, final = event_pair(base, 1, start, (.2, .8))
    first.update(context=None, context_gap="no_current_lineup_or_reported_absence")
    later, _ = event_pair(base, 2, start + timedelta(hours=4), (.3, .7))
    report = scoring.evaluate([first, final, later], as_of=start + timedelta(hours=4, seconds=1))
    assert report["counts"]["settled"] == 1
    assert report["metrics"]["all_settled"]["n"] == 1
    assert report["metrics"]["paired_experts"]["n"] == report["metrics"]["paired_market"]["n"] == 0
    assert report["predictions"][1]["weights_before"] == {"baseline": .5, "context": .5}
    assert report["updates"] == []


def test_projected_xi_player_can_be_doubtful_but_not_reported_out(originals):
    def set_doubtful(doc):
        news = doc["forecast"]["news"]
        news["lineup_mode"] = "predicted"
        home = news["home"]
        home["uncertain"].append([home["starters"][0], "injury"])

    rows = scoring.build_europe_rows(changed(originals, "observation", set_doubtful))
    row = next(r for r in rows if r["kind"] == "forecast" and r["fixture_id"] == "5811825")
    assert row["context"] and row["news"]["lineup_mode"] == "predicted"
