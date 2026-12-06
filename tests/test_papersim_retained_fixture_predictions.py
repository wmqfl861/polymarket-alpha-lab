from datetime import UTC, datetime, timedelta

from polymarket_alpha_lab.papersim import retained_fixture_predictions as retained
from polymarket_alpha_lab.papersim.basketball_study.public_data import utc_iso
from polymarket_alpha_lab.papersim.pipeline import MODEL_VERSION_SOCCER
from polymarket_alpha_lab.papersim.sports_paper_portfolio_store import jsonb
from polymarket_alpha_lab.papersim.sports_settlement import basketball, forward
from tests.test_papersim_basketball_prediction_report import NOW as BASKETBALL_TIME, TIP, model_fixture
from tests.test_sports_paper_runtime_adoption import db as db, native as native


START = datetime(2026, 12, 1, 15, tzinfo=UTC)
CAPTURE = START - timedelta(minutes=30)
GAME = {"id": "g", "revision": 2, "kickoff": START, "info": {"league": "epl", "fixture_id": "88",
                                                            "fotmob_home_id": "19", "fotmob_away_id": "27"}}


def observation(side, probability, *, clock=CAPTURE, version=MODEL_VERSION_SOCCER, digest="a"*64):
    return {"fixture_key": "g", "fixture_revision": 2, "kickoff": START, "league": "epl", "observed_at": clock,
            "model_observed_at": CAPTURE-timedelta(minutes=8), "provider_id": "88", "provider_league": "47",
            "team_ids": ["19", "27"], "variants": [probability]*10, "probability": probability, "digest": digest,
            "model_version": version, "side": side, "market_id": "10"+side}


def test_one_sealed_capture_and_version_own_their_probabilities_and_partial_coverage():
    first = [observation("home", .47), observation("draw", .25), observation("away", .28)]
    later = CAPTURE + timedelta(minutes=2)
    second = [observation("over_2_5", .55, clock=later), observation("under_2_5", .45, clock=later)]
    shadow = [observation("over_2_5", .41, version="shadow", digest="b"*64)]
    r = retained._football_groups({"g":GAME}, first + second + shadow, START)["g"]
    assert r["basis"] == "retained_forward_model" and r["observed_at"] == utc_iso(CAPTURE)
    assert r["partial"] and r["probabilities"] == {"home":.47, "draw":.25, "away":.28}
    assert r["models"][0]["missing_outcomes"] == ["over_2_5", "under_2_5"]
    assert r["models"][1]["probabilities"] == {"over_2_5":.41}
    complete = first + [observation("over_2_5", .55), observation("under_2_5", .45)]
    r = retained._football_groups({"g":GAME}, complete, START)["g"]
    assert not r["partial"] and len(r["probabilities"]) == 5


def test_foreign_or_after_kickoff_evidence_and_tampered_medians_are_ineligible():
    base = observation("home", .47)
    invalid = [base | patch for patch in (
        {"fixture_revision":3}, {"kickoff":START-timedelta(seconds=1)}, {"league":"lal"},
        {"observed_at":START}, {"model_observed_at":START+timedelta(seconds=1)},
        {"variants":[.88]*10}, {"digest":"unknown"}, {"team_ids":["27","19"]},
    )]
    assert retained._football_groups({"g":GAME}, invalid, START) == {}
    assert retained._football_groups({"g":GAME}, [base], CAPTURE) == {}
    conflicting = base | {"digest":"b"*64}
    assert retained._football_groups({"g":GAME}, [base, conflicting], START) == {}


def test_basketball_uses_both_signed_models_from_one_original_pregame_sample():
    info = model_fixture("nba")
    f = {"id":info["id"], "revision":1, "kickoff":TIP, "info":{"sport":"basketball","league":"nba"}}
    s = {"fixture_key":info["id"], "fixture_revision":1, "kickoff":TIP, "league":"nba", "phase":"forward",
         "sample_id":882, "observed_at":BASKETBALL_TIME, "started_at":BASKETBALL_TIME-timedelta(seconds=4),
         "packet":info}
    r = retained._basketball_result(f, s, TIP)
    assert r["basis"] == "retained_forward_model" and r["source"] == "basketball_forward_snapshot"
    assert r["sample_id"] == 882 and len(r["models"]) == 2
    assert r["probabilities"] == r["models"][-1]["probabilities"] and set(r["probabilities"]) == {"home","away"}
    assert retained._basketball_result(f, s | {"observed_at":TIP}, TIP) is None
    assert retained._basketball_result(f, s | {"fixture_revision":2}, TIP) is None
    changed = info | {"basketball_official": info["basketball_official"] | {"schedule_observed_at":utc_iso(TIP)}}
    assert retained._basketball_result(f, s | {"packet":changed}, TIP) is None


def test_future_and_empty_target_sets_never_query_any_evidence():
    assert retained.retained_forecasts(None, [GAME], CAPTURE) == {}
    assert retained.retained_forecasts(None, [], START) == {}


def test_postgres_latest_invalid_sample_recovers_an_earlier_sealed_forecast_for_exact_fixture_only(db):
    connect, _ = db
    with connect() as connection:
        connection.execute("""
            INSERT INTO football_notify.basketball_forward_study (study_key,registered_at,protocol)
            VALUES (%s,%s,'{}')
        """, (forward.STUDY, BASKETBALL_TIME - timedelta(days=1)))
        fixtures = []
        valid_samples = {}
        for league in ("nba", "bkeurocup"):
            info = model_fixture(league)
            info["basketball_contracts"] = [{
                "fixture_key": info["id"], "kickoff": info["kickoff"], "market_kind": "total", "line": 217.5,
                "market_id": "42", "condition_id": "0x" + "a" * 64, "contract_digest": "b" * 64,
                "direct_contract_verified": True, "direct_contract_observed_at": utc_iso(BASKETBALL_TIME),
                "settlement_scope": basketball.EXPLICIT_OT,
            }]
            connection.execute("""
                INSERT INTO football_notify.fixture
                    (id, revision, kickoff, fixture_state, info, watch, highlight, first_seen, last_seen)
                VALUES (%s,1,%s,'scheduled',%s,true,false,%s,%s)
            """, (info["id"], TIP, jsonb(info), BASKETBALL_TIME, BASKETBALL_TIME))
            row = {"id": info["id"], "revision": 1, "info": info, "kickoff": TIP}
            fixtures.append(row)
            for phase, lead in (("forward", 28), ("closing", 2)):
                packet = info
                if league == "nba" and phase == "closing":
                    packet = info | {"model": {}, "nba_ratings_model": {}}
                captured = TIP - timedelta(minutes=lead)
                sample = forward._record(connection, row | {"phase": phase}, {"updated_fixture": packet}, captured, captured)
                assert sample is not None
                if packet is info:
                    valid_samples[info["id"]] = sample["sample_id"]
        with connection.transaction():
            connection.execute("SET TRANSACTION READ ONLY")
            actual = retained.retained_forecasts(connection, fixtures, TIP)
            assert {key: doc["sample_id"] for key, doc in actual.items()} == valid_samples
            assert actual["fixture-nba"]["phase"] == "forward"
            assert actual["fixture-bkeurocup"]["phase"] == "closing"
            assert all(set(doc["probabilities"]) == {"home", "away"} for doc in actual.values())
            assert all([t["line"] for t in m["totals"]] == [217.5] for doc in actual.values() for m in doc["models"])
            wrong_revision = fixtures[0] | {"revision": 2}
            wrong_tip = fixtures[1] | {"kickoff": TIP - timedelta(minutes=1)}
            assert retained.retained_forecasts(connection, [wrong_revision, wrong_tip], TIP) == {}

        from polymarket_alpha_lab.papersim import fixture_predictions as coverage
        # A missed forecast in an older, already-written report must re-enter the normal repair path.
        key = coverage.PREFIX + "current/fixture-nba/1"
        connection.execute("INSERT INTO football_notify.source_cache VALUES (%s, %s)",
                           (key, jsonb({"scope": "reference", "forecast": {"basis": "unavailable"}})))
        connection.execute("UPDATE football_notify.fixture SET last_seen=%s WHERE id='fixture-nba'", (TIP,))
        assert coverage.reconcile(connection, TIP + timedelta(days=2))["state"] == "complete"
        saved = connection.execute("SELECT payload FROM football_notify.source_cache WHERE cache_key=%s", (key,)).fetchone()["payload"]
        assert saved["forecast"]["sample_id"] == valid_samples["fixture-nba"]
        assert saved["decision"]["status"] == "not_evaluated"
        assert saved["decision"]["reason"] == "no_recorded_pregame_decision"
        assert coverage.reconcile(connection, TIP + timedelta(days=2))["changed"] == 0
