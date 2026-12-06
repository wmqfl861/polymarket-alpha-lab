from datetime import UTC, datetime, timedelta

from polymarket_alpha_lab.papersim import fixture_predictions
from polymarket_alpha_lab.papersim.sports_paper_portfolio_store import jsonb
from tests.test_sports_paper_runtime_adoption import db as db, native as native


NOW = datetime(2026, 12, 5, 18, tzinfo=UTC)
KICKOFF = NOW + timedelta(minutes=30)


def forecast(sport, probability, observed, basis="team_model"):
    probabilities = {"home": probability, "away": 1 - probability}
    if sport == "football":
        probabilities.update(draw=.2, away=round(.8 - probability, 6), over_2_5=.51, under_2_5=.49)
    return {"basis": basis, "probabilities": probabilities,
            "models": [{"model_version": "fixture-model", "observed_at": observed.isoformat(),
                        "sha256": "a" * 64, "probabilities": probabilities}]}


def store_publication(connection, fixture_id, revision, model, at):
    document = {"fixture_id": fixture_id, "revision": revision, "kickoff": KICKOFF.isoformat(),
                "forecast": model}
    digest = fixture_predictions._digest(document)
    connection.execute("INSERT INTO football_notify.source_cache VALUES (%s,%s)", (
        f"{fixture_predictions.PREFIX}history/{fixture_id}/{revision}/{digest}",
        jsonb(dict(document, recorded_at=at.isoformat(), sha256=digest))))
    return digest


def test_competing_publications_use_each_reviews_own_clock_and_keep_the_display_forecast(db, monkeypatch):
    connect, _ = db
    early = NOW - timedelta(minutes=20)
    later = NOW - timedelta(minutes=10)
    between = early + timedelta(minutes=5)
    fixtures = {"football": ("football", "epl", early), "basketball": ("basketball", "nba", later),
                "no-early-model": ("basketball", "nba", early), "invalid-clock": ("football", "epl", early)}
    current = {key: forecast(sport, .6, NOW) for key, (sport, _, _) in fixtures.items()}
    monkeypatch.setattr(fixture_predictions, "_forecast", lambda row, *args, **kwargs: current[row["id"]])

    with connect() as connection:
        for key, (sport, league, cutoff) in fixtures.items():
            info = {"id": key, "sport": sport, "league": league, "state": "scheduled", "home": "A",
                    "away": "B", "kickoff": KICKOFF.isoformat()}
            connection.execute("""INSERT INTO football_notify.fixture
                (id,revision,kickoff,fixture_state,info,watch,highlight,first_seen,last_seen)
                VALUES (%s,2,%s,'scheduled',%s,true,false,%s,%s)""",
                (key, KICKOFF, jsonb(info), NOW - timedelta(days=1), NOW))
            review = {"recorded_at": (cutoff + timedelta(seconds=6)).isoformat(), "assessed_at": cutoff.isoformat(),
                      "coverage": "evaluated", "outcome": "thresholds_unmet",
                      "reason_code": "thresholds_unmet"}
            if key == "invalid-clock":
                review["assessed_at"] = "not-a-clock"
            connection.execute("""INSERT INTO football_notify.job
                (key,fixture_key,revision,stage,starts_at,deadline,next_try,state,detail)
                VALUES (%s,%s,2,'t30',%s,%s,%s,'expired',%s)""",
                (key + "/t30", key, cutoff, KICKOFF, cutoff, jsonb({"pregame_review_history": [review]})))

        before = early - timedelta(minutes=4)
        football_proof = store_publication(connection, "football", 2, forecast("football", .45, before), before)
        store_publication(connection, "football", 2, forecast("football", .55, between), between)
        store_publication(connection, "football", 2, forecast("football", .58, before, "pitchapi_research_xg"),
                          before + timedelta(minutes=1))
        basketball_proof = store_publication(connection, "basketball", 2, forecast("basketball", .45, between), between)
        store_publication(connection, "no-early-model", 2, forecast("basketball", .41, before, "market_reference"), before)
        store_publication(connection, "no-early-model", 1, forecast("basketball", .41, before), before)
        # The packet's internal model clock predates the assessment, but its first publication is too late.
        store_publication(connection, "no-early-model", 2, forecast("basketball", .45, before),
                          early + timedelta(seconds=1))
        store_publication(connection, "invalid-clock", 2, forecast("football", .41, before), before)

        results = {row["fixture_id"]: row for row in fixture_predictions.report(connection, NOW)["fixtures"]}
        for key, digest, at in (("football", football_proof, before), ("basketball", basketball_proof, between)):
            decision = results[key]["decision"]
            assert decision["status"] == "not_recommended"
            assert decision["source_assessment_sha256"] == digest
            assert datetime.fromisoformat(decision["source_assessment_published_at"]) == at
        missing = results["no-early-model"]["decision"]
        assert missing["status"] == "evaluation_incomplete"
        assert missing["reason"] == "model_forecast_missing"
        assert "source_assessment_sha256" not in missing
        assert results["invalid-clock"]["decision"]["status"] != "not_recommended"
        assert "source_assessment_sha256" not in results["invalid-clock"]["decision"]
        for key, result in results.items():
            assert result["forecast"] == current[key]
