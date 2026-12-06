from datetime import UTC, datetime, timedelta

import pytest

from polymarket_alpha_lab.papersim import fixture_predictions as coverage
from polymarket_alpha_lab.papersim.sports_paper_portfolio_store import jsonb
from tests.test_sports_paper_runtime_adoption import db as db, native as native


NOW = datetime(2026, 12, 2, 10, tzinfo=UTC)


def fixture(key="g1", *, minutes=45, watch=True):
    tip = NOW + timedelta(minutes=minutes)
    return {"id": key, "revision": 1, "kickoff": tip, "first_seen": NOW - timedelta(hours=8),
            "last_seen": NOW - timedelta(minutes=1), "fixture_state": "scheduled", "watch": watch,
            "info": {"id": key, "sport": "football", "league": "epl", "root_event_id": "91", "state": "scheduled", "home": "H",
                     "away": "A", "kickoff": tip.isoformat()}, "saved": None}


def model_forecast(row, *, probabilities=None, basis="team_model", model_overrides=None):
    sport = row["info"].get("sport", "football")
    if probabilities is None:
        probabilities = ({"home": .44, "draw": .28, "away": .28, "over_2_5": .53, "under_2_5": .47}
                         if sport == "football" else {"home": .54, "away": .46})
    model = {"model_version": "synthetic-model-v1", "observed_at": (NOW - timedelta(minutes=5)).isoformat(),
             "sha256": "a" * 64, "probabilities": dict(probabilities)}
    model.update(model_overrides or {})
    return {"basis": basis, "probabilities": dict(probabilities), "models": [model]}


@pytest.mark.parametrize("league", ["por", "scop", "bel1", "nor", "tur"])
def test_european_forward_studies_have_a_decision_even_without_a_sealed_prediction(league):
    row = fixture(watch=False)
    row["info"]["league"] = league
    assert coverage._scope(row) == "reference"
    status = "calendar_source_paused"
    forecast = coverage._forecast(row, NOW, {}, {}, study={row["id"]: {
        "status": status, "reference_forecast": {"basis": "unavailable", "probabilities": {}, "models": []}}})
    assert forecast["probabilities"] == {} and forecast["report_only"]
    decision = coverage._decision(row, forecast, None, None, NOW)
    assert decision["status"] == "blocked" and decision["reason"] == status
    assert decision["stage"] == "research_forecast" and decision["coverage"] == "blocked"
    row["info"]["league"] = "unregistered-competition"
    assert coverage._scope(row) == "discovery"


def test_only_market_prices_do_not_fill_a_european_study_model_gap():
    row = fixture()
    row["info"]["league"] = "scop"
    market = {"basis": "market_reference", "probabilities": {"home": .51}, "team_model_reason": "calendar_source_paused"}
    decision = coverage._decision(row, market, None, None, NOW)
    assert (decision["status"], decision["stage"], decision["reason"]) == (
        "blocked", "research_forecast", "calendar_source_paused",
    )


def test_european_report_reads_forward_studies_once_and_keeps_model_research_only(db, monkeypatch):
    from polymarket_alpha_lab.papersim import euro_soccer_prediction_reference as study

    connect, _ = db
    games = [fixture("study1", watch=False), fixture("study2", watch=False)]
    calls = []

    def read(rows, as_of, end):
        calls.append(([row["id"] for row in rows], as_of, end))
        return {"by_fixture": {row["id"]: {
            "status": "research_only", "calendar_source": {"status": "available"},
            "reference_forecast": {"basis": "archived_team_model", "probabilities": {"over_2_5": .51}, "models": []},
            "research_observation": {"status": "research_only", "amount_cny": 0}} for row in rows}}

    monkeypatch.setattr(study, "read_references", read)
    with connect() as connection:
        for game in games:
            game["info"]["league"] = "scop"
            connection.execute("""INSERT INTO football_notify.fixture
                (id,revision,kickoff,fixture_state,info,watch,highlight,first_seen,last_seen)
                VALUES (%(id)s,%(revision)s,%(kickoff)s,%(fixture_state)s,%(info)s,false,false,%(first_seen)s,%(last_seen)s)""",
                               {**game, "info": jsonb(game["info"])})
        result = coverage.report(connection, NOW)
        assert calls == [(["study1", "study2"], NOW, NOW + timedelta(hours=24))]
        for game in result["fixtures"]:
            assert game["scope"] == "reference"
            assert game["forecast"]["probabilities"] == {"over_2_5": .51}
            assert game["decision"]["status"] == "research_only"
            assert game["decision"]["reason"] == "research_only"
            assert game["european_research"]["research_observation"]["amount_cny"] == 0


def test_archived_european_probability_keeps_its_original_forward_window_when_replayed():
    tip = NOW + timedelta(minutes=25)
    forecast = {"basis": "archived_european_research_baseline", "models": [{"slot": "forward"}],
                "probabilities": {"over_2_5": .51}, "expired": False, "report_only": True}
    published = {"kickoff": tip.isoformat(), "recorded_at": NOW.isoformat(), "forecast": forecast}
    assert coverage._forecast_at_cutoff(published, tip - timedelta(minutes=20, microseconds=1))["expired"] is False
    replay = coverage._forecast_at_cutoff(published, tip - timedelta(minutes=20))
    assert replay["expired"] is True and replay["report_only"] is True
    assert replay["probabilities"] == forecast["probabilities"]


def market(row):
    midpoints = {"home": 0.45, "draw": 0.25, "away": 0.3}
    legs = [{"market_id": str(i), "condition_id": "0x" + str(i) * 64, "first_outcome": side,
             "sha256": "d" * 64, "event_id": "91", "quoted_at": NOW.isoformat(), "bid": p, "ask": p}
            for i, (side, p) in enumerate(midpoints.items(), 1)]
    return {"basis": "market_reference", "models": [], "reason": "gamma_full_game_bid_ask_midpoints", "fixture_id": row["id"],
            "revision": row["revision"], "kickoff": row["kickoff"].isoformat(),
            "raw_midpoints": midpoints, "quoted_at": NOW.isoformat(), "event_id": "91", "sha256": "d" * 64,
            "scope": "regulation_and_stoppage_time", "normalization_sum": 1., "quotes": legs,
            "observed_at": NOW.isoformat(), "valid_until": (NOW + timedelta(minutes=5)).isoformat(),
            "probabilities": {"home": 0.45, "draw": 0.25, "away": 0.3}}


@pytest.mark.parametrize("league", ["epl", "uru1"])
def test_market_reference_keeps_the_football_archive_failure(league):
    row = fixture()
    row["info"]["league"] = league
    seasons = {"epl:2026": {}}
    research = {"version": 1}
    missing = coverage._forecast(row, NOW, {}, seasons, research)
    assert not missing["probabilities"]
    quoted_row = dict(row, market_reference=market(row), market_wire_sha256="d" * 64)
    quoted = coverage._forecast(quoted_row, NOW, {}, seasons, research)
    assert quoted["basis"] == "market_reference"
    assert quoted["probabilities"] == quoted_row["market_reference"]["probabilities"]
    assert quoted["team_model_reason"] == missing["reason_code"]
    assert quoted["archive_reason"] == missing["archive_reason"]
    if league == "uru1":
        assert quoted["research_archive_reason"] == missing["research_archive_reason"]
    decision = coverage._decision(row, quoted, None, None, NOW)
    assert decision["status"] == "insufficient_data"
    assert decision["reason"] == "independent_fixture_missing"


@pytest.mark.parametrize("basis", ["epl_score_research", "market_reference"])
@pytest.mark.parametrize(("reason", "expected_status", "expected_coverage"), [
    ("calendar_source_paused", "blocked", "blocked"),
    ("pitchapi_http_rejected", "blocked", "blocked"),
    ("team_model_missing", "insufficient_data", "missing_inputs"),
])
def test_unreviewed_model_fallback_distinguishes_source_failures_from_missing_inputs(
        basis, reason, expected_status, expected_coverage):
    row = fixture()
    row["info"]["fixture_id"] = "12345"
    probabilities = {"home": 0.5} if basis == "market_reference" else {}
    forecast = {"basis": basis, "probabilities": probabilities, "models": [], "team_model_reason": reason}

    decision = coverage._decision(row, forecast, None, None, NOW)

    assert decision["status"] == expected_status
    assert decision["reason"] == reason
    assert decision["coverage"] == expected_coverage
    assert decision["status"] != "not_recommended"


@pytest.mark.parametrize(("provider", "reason"), [
    ("fotmob", "calendar_unavailable"),
    ("pitchapi", "pitchapi_unavailable"),
])
def test_recorded_calendar_source_failure_blocks_missing_team_model(provider, reason):
    row = fixture()
    row["info"]["fixture_id"] = "12345"
    row["info"]["source_failure"] = {"provider": provider, "reason_code": reason,
                                      "category": "http_error", "http_status": 401}
    forecast = {"basis": "market_reference", "probabilities": {"home": 0.5},
                "team_model_reason": "team_model_missing"}

    decision = coverage._decision(row, forecast, None, None, NOW)

    assert decision["status"] == "blocked"
    assert decision["reason"] == reason
    assert decision["stage"] == "model_input_source"
    assert decision["coverage"] == "blocked"


def test_complete_below_gate_assessment_remains_a_model_decision_with_a_source_failure():
    row = fixture()
    row["info"]["source_failure"] = {"provider": "fotmob", "reason_code": "calendar_unavailable"}
    forecast = model_forecast(row)
    review = {"reason": "thresholds_unmet", "outcome": "below_gate", "stage": "t30",
              "coverage": "evaluated", "reviewed": NOW}

    decision = coverage._decision(row, forecast, review, None, NOW)

    assert decision["status"] == "not_recommended"
    assert decision["coverage"] == "evaluated"


def test_recommendation_uses_the_official_assessment_and_cannot_be_inferred_from_a_forecast():
    row = fixture()
    forecast = model_forecast(row)
    assert coverage._decision(row, forecast, None, None, NOW)["reason"] == "independent_fixture_missing"
    missing_model = {"probabilities": {}, "basis": "unavailable", "reason": "team_model_inputs_missing"}
    assert coverage._decision(row, missing_model, None, None, NOW)["reason"] == "team_model_inputs_missing"
    checked = {"reason": "thresholds_unmet", "outcome": "below_gate", "stage": "t30",
               "coverage": "evaluated", "reviewed": NOW}
    rejected = coverage._decision(row, forecast, checked, None, NOW)
    assert rejected["status"] == "not_recommended" and rejected["reason"] == "thresholds_unmet"
    assert rejected["coverage"] == "evaluated" and rejected["stage"] == "formal_model_decision"
    assert rejected["review_stage"] == "t30"
    missing_evaluated_model = coverage._decision(
        row, {"basis": "unavailable", "probabilities": {}}, checked, None, NOW)
    assert missing_evaluated_model["status"] == "evaluation_incomplete"
    assert missing_evaluated_model["reason"] == "model_forecast_missing"
    for coverage_value, outcome, expected in (
        ("source_gap", "not_evaluated", "insufficient_data"),
        ("missing_inputs", "below_gate", "insufficient_data"),
        ("partial_evidence", "not_evaluated", "partial_evidence"),
        ("window_not_evaluated", "not_evaluated", "awaiting_evaluation"),
        ("evaluated", "qualified", "awaiting_evaluation"),
        ("unknown_coverage", "below_gate", "evaluation_incomplete"),
    ):
        incomplete = {"reason": "review_incomplete", "outcome": outcome, "stage": "t30",
                      "coverage": coverage_value, "reviewed": NOW}
        assert coverage._decision(row, forecast, incomplete, None, NOW)["status"] == expected
    failed_source = {"reason": "http_429", "outcome": "not_evaluated", "stage": "t30",
                     "coverage": "source_gap", "reviewed": NOW}
    assert coverage._decision(row, forecast, failed_source, None, NOW)["status"] == "blocked"
    rejected_source = {"reason": "euro_study_http_rejected", "outcome": "not_evaluated", "stage": "t30",
                       "coverage": "evaluated", "reviewed": NOW}
    assert coverage._decision(row, forecast, rejected_source, None, NOW)["status"] == "blocked"
    contradictory = {"reason": "http_429", "outcome": "below_gate", "stage": "t30",
                     "coverage": "evaluated", "reviewed": NOW}
    assert coverage._decision(row, forecast, contradictory, None, NOW)["status"] == "blocked"
    issued = {"direction": "home", "model_version": "v", "issued_at": NOW,
              "valid_until": NOW + timedelta(minutes=2)}
    assert coverage._decision(row, forecast, checked, issued, NOW)["status"] == "recommended"
    assert coverage._decision(row, forecast, checked, issued, row["kickoff"])["status"] == "previously_recommended"
    assert coverage._decision(dict(row, fixture_state="cancelled"), forecast, checked, issued, NOW)["status"] == "previously_recommended"


@pytest.mark.parametrize("invalid_kind", ["missing_key", "non_finite", "out_of_range", "invalid_sum"])
def test_incomplete_or_invalid_model_probabilities_cannot_be_not_recommended(invalid_kind):
    row = fixture()
    probabilities = {"home": .44, "draw": .28, "away": .28, "over_2_5": .53, "under_2_5": .47}
    if invalid_kind == "missing_key":
        probabilities.pop("draw")
    elif invalid_kind == "non_finite":
        probabilities["home"] = float("nan")
    elif invalid_kind == "out_of_range":
        probabilities["away"] = 1.01
    else:
        probabilities.update(home=.60, draw=.30, away=.20)
    forecast = model_forecast(row, probabilities=probabilities)
    review = {"reason": "thresholds_unmet", "outcome": "below_gate", "stage": "t30",
              "coverage": "evaluated", "reviewed": NOW}

    decision = coverage._decision(row, forecast, review, None, NOW)

    assert decision["status"] == "evaluation_incomplete"
    assert decision["reason"] == "model_forecast_missing"


@pytest.mark.parametrize("evidence", [
    "missing_model_report", "missing_source_digest", "model_after_review", "model_probabilities_incomplete",
])
def test_below_gate_requires_a_matching_pregame_model_evaluation_report(evidence):
    row = fixture()
    forecast = model_forecast(row)
    model = forecast["models"][0]
    if evidence == "missing_model_report":
        forecast["models"] = []
    elif evidence == "missing_source_digest":
        model["sha256"] = "not-a-digest"
    elif evidence == "model_after_review":
        model["observed_at"] = (NOW + timedelta(seconds=1)).isoformat()
    else:
        model["probabilities"].pop("under_2_5")
    review = {"reason": "thresholds_unmet", "outcome": "below_gate", "stage": "t30",
              "coverage": "evaluated", "reviewed": NOW}

    decision = coverage._decision(row, forecast, review, None, NOW)

    assert decision["status"] == "evaluation_incomplete"
    assert decision["reason"] == "model_forecast_missing"


def test_basketball_model_report_requires_home_away_probabilities_that_sum_to_one():
    row = fixture()
    row["info"].update(sport="basketball", league="nba")
    forecast = model_forecast(row)
    review = {"reason": "thresholds_unmet", "outcome": "below_gate", "stage": "t30",
              "coverage": "evaluated", "reviewed": NOW}

    assert coverage._decision(row, forecast, review, None, NOW)["status"] == "not_recommended"

    bad_forecast = model_forecast(row, probabilities={"home": .61, "away": .46})
    decision = coverage._decision(row, bad_forecast, review, None, NOW)
    assert decision["status"] == "evaluation_incomplete"
    assert decision["reason"] == "model_forecast_missing"


def test_legacy_unreviewed_refusal_is_reclassified_as_incomplete():
    row = fixture()
    forecast = {"basis": "unavailable", "probabilities": {}, "models": [],
                "reason": "team_model_inputs_missing", "reason_code": "team_model_inputs_missing"}
    published = {"decision": {"status": "not_recommended", "reason": "team_model_inputs_missing"}}
    decision = coverage._published_decision(row, published, forecast, None, None, NOW)
    assert decision["status"] == "insufficient_data"
    assert decision["stage"] == "team_model" and decision["coverage"] == "missing_inputs"


def test_legacy_below_gate_with_source_failure_is_reclassified():
    row = fixture()
    forecast = {"basis": "unavailable", "probabilities": {}, "models": [],
                "reason": "team_model_missing", "reason_code": "team_model_missing"}
    published = {"decision": {"status": "not_recommended", "reason": "http_429",
                               "coverage": "evaluated", "outcome": "below_gate"}}
    decision = coverage._published_decision(row, published, forecast, None, None, NOW)
    assert decision["status"] == "blocked"
    assert decision["reason"] == "http_429" and decision["coverage"] == "blocked"
    assert decision["status"] != "not_recommended"


def test_legacy_below_gate_without_review_clock_is_reclassified():
    row = fixture()
    forecast = model_forecast(row)
    published = {"decision": {"status": "not_recommended", "reason": "thresholds_unmet",
                               "coverage": "evaluated", "outcome": "below_gate"}}

    decision = coverage._published_decision(row, published, forecast, None, None, NOW)

    assert decision["status"] != "not_recommended"


def test_unknown_forecast_basis_cannot_be_used_for_not_recommended():
    row = fixture()
    review = {"reason": "thresholds_unmet", "outcome": "below_gate", "stage": "t30",
              "coverage": "evaluated", "reviewed": NOW}
    forecast = model_forecast(row, basis="future_research_diagnostic")

    decision = coverage._decision(row, forecast, review, None, NOW)

    assert decision["status"] == "evaluation_incomplete"
    assert decision["reason"] == "model_forecast_missing"


@pytest.mark.parametrize("sport", ["football", "basketball"])
def test_live_threshold_outcome_requires_a_complete_review_and_model(sport):
    row = fixture()
    row["info"].update(sport=sport, league="nba" if sport == "basketball" else "epl")
    forecast = model_forecast(row)
    review = {"reason": "thresholds_unmet", "outcome": "thresholds_unmet", "stage": "t90",
              "coverage": "evaluated", "reviewed": NOW}
    decision = coverage._decision(row, forecast, review, None, NOW)
    assert decision["status"] == "not_recommended" and decision["stage"] == "formal_model_decision"
    assert decision["review_stage"] == "t90"
    for key in ("partial_books", "partial_coverage"):
        assert coverage._decision(row, forecast, dict(review, **{key: True}), None, NOW)["status"] == "partial_evidence"
    lineup_gap = dict(review, reason_codes=["lineups_unconfirmed", "news_unknown"], lineup_basis="lineups_unconfirmed")
    blocked = coverage._decision(row, forecast, lineup_gap, None, NOW)
    assert (blocked["status"], blocked["reason"], blocked["coverage"]) == (
        "insufficient_data", "lineups_unconfirmed", "source_gap",
    )
    assert blocked["reported_coverage"] == "evaluated"
    assert blocked["reason_codes"] == lineup_gap["reason_codes"]


def test_pitchapi_xg_has_a_reportable_research_forecast_and_cannot_be_a_formal_decision():
    row = fixture()
    row["info"].update(fixture_id="m_abcdef", reason_code="team_model_registered_xg_missing")
    variants = {"home": [.8] * 4 + [.1] * 6, "draw": [.1] * 4 + [.8] * 3 + [.1] * 3,
                "away": [.1] * 7 + [.8] * 3, "over_2_5": [.55] * 10, "under_2_5": [.45] * 10}
    observed = NOW - timedelta(minutes=1)
    model = {"basis": "pitchapi_research_xg", "model_version": "football-pitchapi-xg-research-v1",
             "report_only": True, "research_only": True, "observed_at": observed.isoformat(),
             "valid_until": (observed + coverage.MODEL_AGE).isoformat(),
             "latest_xg_received_at": observed.isoformat(), "calendar_observed_at": observed.isoformat(),
             "variant_probabilities": variants,
             "probabilities": {"home": .1, "draw": .1, "away": .1, "over_2_5": .55, "under_2_5": .45},
             **{key: row["info"][key] for key in ("league", "home", "away", "kickoff", "fixture_id")},
             **{key: "e" * 64 for key in ("calendar_sha256", "calendar_receipt_sha256",
                                         "xg_provenance_sha256", "input_sha256")}}
    model["sha256"] = coverage._digest(model)
    row["info"]["pitchapi_research_model"] = model
    forecast = coverage._forecast(row, NOW, {}, {})
    assert forecast["basis"] == "pitchapi_research_xg" and forecast["probabilities"] == model["probabilities"]
    assert forecast["team_model_reason"] == "team_model_registered_xg_missing"
    assert coverage._decision(row, forecast, None, None, NOW)["status"] == "research_only"
    checked = {"reason": "thresholds_unmet", "outcome": "thresholds_unmet", "stage": "t90",
               "coverage": "evaluated", "reviewed": NOW}
    assert coverage._decision(row, forecast, checked, None, NOW)["status"] == "evaluation_incomplete"
    assert coverage._pitchapi_research_forecast(row, observed + coverage.MODEL_AGE) is None
    model["away"] = "Different away team"
    assert coverage._pitchapi_research_forecast(row, NOW) is None
    model["away"] = row["info"]["away"]
    model["probabilities"]["home"] = .2
    model["sha256"] = coverage._digest({k: v for k, v in model.items() if k != "sha256"})
    assert coverage._pitchapi_research_forecast(row, NOW) is None


def test_lineup_observation_binds_the_sides_and_uses_its_actual_receipt_clock():
    row = fixture()
    row["info"].update(provider_fixture_id="m_abcdef", provider_home_team_id="t_111111",
                       provider_away_team_id="t_222222")
    observed = {"fixture_key": row["id"], "fixture_revision": row["revision"], "league": "epl",
                "provider": "pitchapi", "kickoff": row["info"]["kickoff"],
                "provider_fixture_id": "m_abcdef", "provider_home_team_id": "t_111111",
                "provider_away_team_id": "t_222222", "stage": "t90", "status": "predicted",
                "home": {"starter_count": 11, "confirmed": False, "lineup_type": "predicted"},
                "away": {"starter_count": 11, "confirmed": False, "lineup_type": "predicted"},
                "observed_at": row["last_seen"].isoformat(), "available_at": NOW.isoformat(),
                "body_sha256": "a" * 64, "receipt_sha256": "b" * 64, "goalkeepers_verified": False,
                "absences_available": False}
    row["info"]["pitchapi_lineup_observation"] = observed
    assert coverage._report_lineup(row, NOW)["status"] == "predicted"
    assert coverage._report_lineup(row, NOW - timedelta(microseconds=1)) is None
    row["info"]["provider_away_team_id"] = "t_333333"
    assert coverage._report_lineup(row, NOW) is None
    row["info"]["provider_away_team_id"] = "t_222222"
    observed["kickoff"] = (row["kickoff"] + timedelta(minutes=30)).isoformat()
    assert coverage._report_lineup(row, NOW) is None


def test_summary_counts_only_actual_decisions_as_completed():
    def item(status):
        return {"scope": "reference", "decision": {"status": status, "stage": "model", "coverage": "missing_inputs"},
                "forecast": {"basis": "unavailable", "probabilities": {}}, "persisted": True}

    summary = coverage._summarize([item("not_recommended"), item("blocked"), item("insufficient_data"),
                                   item("evaluation_incomplete")])
    assert summary["with_decision"] == 1
    assert summary["without_completed_decision"] == 3
    assert summary["blocked"] == 1 and summary["insufficient_data"] == 1
    assert summary["evaluation_incomplete"] == 1
    assert summary["decision_stages"] == {"model": 4}


def test_accepted_focus_quote_expires_at_its_own_deadline_and_keeps_original_fee_odds():
    from unittest.mock import MagicMock

    row = fixture(minutes=75)
    end = NOW + timedelta(minutes=1)
    receipt = {"fixture_key": row["id"], "revision": "1", "direction": "Home",
               "kickoff": row["kickoff"].isoformat(), "market_label": "全场胜负", "entry_price": .40,
               "fee_rate": .05, "quoted_at": NOW.isoformat(), "valid_until": end.isoformat(), "starts_at": NOW,
               "confirmed_at": NOW, "submitted_at": NOW, "platform_state": "accepted"}
    conn = MagicMock()
    conn.execute.return_value = [receipt]
    watch = coverage._research_watches(conn, [row], NOW)[(row["id"], 1)]
    assert watch["platform_state"] == "accepted"
    assert watch["decimal_odds_with_fee"] == pytest.approx(1 / .412)
    assert coverage._watch_quote_state(watch, row, NOW) == "current"
    assert coverage._watch_quote_state(watch, row, end) == "expired"
    assert coverage._watch_quote_state(watch, dict(row, fixture_state="cancelled"), NOW) == "expired"
    assert coverage._watch_quote_state(dict(watch, valid_until=None), row, NOW) == "unverified"
    assert not coverage._research_watches(conn, [dict(row, kickoff=end)], NOW)


def test_score_research_preserves_independent_market_and_formal_status(monkeypatch):
    from polymarket_alpha_lab.papersim import epl_score_reference

    row = fixture(minutes=100)
    row["market_reference"] = market(row)
    row["market_wire_sha256"] = row["market_reference"]["sha256"]
    probabilities = {"home": .45, "draw": .29, "away": .26, "over_2_5": .53, "under_2_5": .47}
    issued = {"status": "score_only_research", "as_of": NOW.isoformat(), "model_version": "score-research",
              "probabilities": probabilities, "published_at": NOW.isoformat()}
    monkeypatch.setattr(epl_score_reference, "read_forecast", lambda *_: issued)
    result = coverage._forecast(row, NOW, {}, {}, connection=object())
    assert result["probabilities"] == probabilities and result["basis"] == "epl_score_research"
    assert result["market_reference"] == row["market_reference"]
    assert result["team_model_reason"] == "team_model_missing" and result["report_only"]
    decision = coverage._decision(row, result, None, None, NOW)
    assert decision["status"] == "insufficient_data"
    assert decision["reason"] == "team_model_missing"
    publication = {"forecast":result, "kickoff":row["kickoff"].isoformat(), "recorded_at":NOW.isoformat()}
    later = coverage._forecast_at_cutoff(publication, NOW + timedelta(minutes=5))
    assert "market_reference" not in later and later["probabilities"] == probabilities
    assert not coverage._forecast_at_cutoff(publication, row["kickoff"])["probabilities"]
    monkeypatch.setattr(epl_score_reference, "read_forecast", lambda *_: {"status":"unavailable","reason":"team_history_unverified"})
    blocked = coverage._forecast(row, NOW, {}, {}, connection=object())
    assert blocked["basis"] == "market_reference" and blocked["score_reference"]["reason"] == "team_history_unverified"


def test_domestic_model_precedes_old_inputs_and_expires_at_its_own_source_clock(monkeypatch):
    from polymarket_alpha_lab.papersim import approved_domestic_model

    row = fixture(minutes=80)
    row["info"]["league"] = "bun"
    until = NOW + timedelta(minutes=2)
    model = {"basis":"verified_domestic_team_model","probabilities":{"home":.48}, "models":[],
             "observed_at":NOW.isoformat(), "valid_until":until.isoformat(), "report_only":True}
    monkeypatch.setattr(approved_domestic_model, "read_model", lambda *_: model)
    result = coverage._forecast(row, NOW, {}, {"a":{}}, connection=object())
    assert result == model
    assert coverage._decision(row, result, None, None, NOW)["reason"] == "no_completed_formal_review"
    published = {"forecast":result,"kickoff":row["kickoff"].isoformat(),"recorded_at":NOW.isoformat()}
    assert coverage._forecast_at_cutoff(published, until)["probabilities"] == model["probabilities"]
    assert not coverage._forecast_at_cutoff(published, until + timedelta(microseconds=1))["probabilities"]


def test_postgame_and_missing_sources_remain_distinguishable_from_a_prediction():
    row = fixture(minutes=-15)
    assert coverage._forecast(row, NOW, {}, {})["probabilities"] == {}
    source_time = (row["kickoff"] - timedelta(minutes=75)).isoformat()
    replay = {"basis": "sealed_pregame_research", "probabilities": {"home": 0.4}, "fixture_id": row["id"],
              "revision": 1, "kickoff": row["kickoff"].isoformat(), "reconstructed_after_kickoff": True,
              "source_report_sha256": "2" * 64, "model_file_sha256": "3" * 64,
              "observed_at": source_time, "recorded_at": NOW.isoformat(),
              "models": [{"observed_at": source_time, "sha256": "4" * 64}]}
    assert coverage._forecast(dict(row, replay=replay), NOW, {}, {}) == replay
    for invalid in (dict(replay, fixture_id="other"), dict(replay, observed_at=NOW.isoformat()),
                    dict(replay, recorded_at=(NOW + timedelta(seconds=1)).isoformat())):
        assert not coverage._forecast(dict(row, replay=invalid), NOW, {}, {})["probabilities"]
    future = fixture()
    future["market_reference"] = market(future)
    future["market_wire_sha256"] = "d" * 64
    assert coverage._forecast(future, NOW, {}, {})["basis"] == "market_reference"
    assert not coverage._forecast(future, NOW + timedelta(minutes=5), {}, {})["probabilities"]
    assert not coverage._market(dict(future, revision=2), NOW)


def test_every_fixture_has_a_decision_and_missing_or_expired_results_are_repaired_in_postgres(db):
    connect, _ = db
    rows = [fixture(), fixture("g2", watch=False)]
    with connect() as conn:
        for row in rows:
            conn.execute("""INSERT INTO football_notify.fixture
                (id,revision,kickoff,fixture_state,info,watch,highlight,first_seen,last_seen)
                VALUES (%(id)s,%(revision)s,%(kickoff)s,%(fixture_state)s,%(info)s,%(watch)s,false,
                        %(first_seen)s,%(last_seen)s)""", dict(row, info=jsonb(row["info"])))
        pending = coverage.report(conn, NOW)
        assert pending["stats"]["fixtures"] == 2
        assert pending["stats"]["with_decision"] == 0
        assert pending["stats"]["without_completed_decision"] == 2
        assert pending["stats"]["insufficient_data"] == 2
        assert pending["stats"]["pending_persistence"] == 2
        assert coverage.reconcile(conn, NOW)["changed"] == 2
        assert coverage.reconcile(conn, NOW)["changed"] == 0
        conn.execute("INSERT INTO football_notify.source_cache VALUES (%s,%s)",
                     (coverage.PREFIX + "market-wire/" + "d" * 64, jsonb({"sha256": "d" * 64})))
        name = coverage.PREFIX + "market/g1/1"
        conn.execute("INSERT INTO football_notify.source_cache VALUES (%s,%s)", (name, jsonb(market(rows[0]))))
        assert coverage.reconcile(conn, NOW)["changed"] == 1
        repaired = coverage.report(conn, NOW)["fixtures"][0]
        assert repaired["forecast"]["probabilities"] == market(rows[0])["probabilities"]
        assert repaired["decision"]["status"] == "insufficient_data"
        later = NOW + timedelta(minutes=6)
        assert coverage.reconcile(conn, later)["changed"] == 1
        expired = coverage.report(conn, later)["fixtures"][0]
        assert expired["last_available_forecast"]["basis"] == "market_reference"
        assert not expired["forecast"]["probabilities"]
        assert coverage.reconcile(conn, later)["changed"] == 0
        conn.execute("UPDATE football_notify.fixture SET revision=2 WHERE id='g1'")
        assert coverage.reconcile(conn, later)["changed"] == 1
        revised = coverage.report(conn, later)["fixtures"][0]
        assert revised["revision"] == 2 and "last_available_forecast" not in revised
        assert conn.execute("SELECT count(*) AS n FROM football_notify.sports_portfolio_position").fetchone()["n"] == 0


def test_prediction_query_and_csv_show_finals_without_changing_the_pregame_record(db, monkeypatch):
    import csv
    from io import StringIO
    from polymarket_alpha_lab.papersim import fixture_results
    from tools.sports_paper_handoff.fixture_predictions.export_csv import export

    connect, _ = db
    games = [fixture("finished", minutes=-150), fixture("unverified", minutes=-120),
             dict(fixture("postponed", minutes=-60), fixture_state="postponed"), fixture("future")]
    final = {"state": "final", "home_score": 0, "away_score": 2, "basis": "espn_research_final",
             "observed_at": NOW.isoformat(), "recorded_at": NOW.isoformat()}
    calls = []

    def lookup(connection, rows, as_of):
        calls.append((as_of, [r["id"] for r in rows]))
        return {("finished", 1): final}

    monkeypatch.setattr(fixture_results, "retained_results", lookup)
    with connect() as conn:
        for row in games:
            conn.execute("""INSERT INTO football_notify.fixture
                (id,revision,kickoff,fixture_state,info,watch,highlight,first_seen,last_seen)
                VALUES (%(id)s,%(revision)s,%(kickoff)s,%(fixture_state)s,%(info)s,%(watch)s,false,
                        %(first_seen)s,%(last_seen)s)""", dict(row, info=jsonb(row["info"])))
        coverage.reconcile(conn, NOW)
        assert calls == []
        report = coverage.report(conn, NOW, hours=1, past_hours=3)
        assert calls == [(NOW, ["finished", "unverified"])]
        assert report["stats"]["final_result_states"] == {"final": 1, "no_verified_final": 1, "postponed": 1, "not_started": 1}
        entry = next(row for row in report["fixtures"] if row["fixture_id"] == "finished")
        frozen = conn.execute("SELECT payload FROM football_notify.source_cache WHERE cache_key=%s",
                              (coverage.PREFIX + "current/finished/1",)).fetchone()["payload"]
        assert entry["final_result"] == final and entry["persisted"]
        assert "final_result" not in frozen and frozen["sha256"] == entry["sha256"]
        assert frozen["forecast"] == entry["forecast"] and frozen["decision"] == entry["decision"]
        stream = StringIO()
        export(report, stream)
        csv_rows = {r["比赛编号"]: r for r in csv.DictReader(StringIO(stream.getvalue()))}
        assert csv_rows["finished"]["主队终场得分"] == "0" and csv_rows["finished"]["客队终场得分"] == "2"
        assert csv_rows["finished"]["赛果补记时间（北京）"] == "2026-12-02 18:00:00"
        assert csv_rows["unverified"]["完赛状态"] == "尚无可核终场比分" and csv_rows["unverified"]["主队终场得分"] == ""
        assert csv_rows["future"]["正式结论"] == "数据不足"
        assert csv_rows["future"]["决策阶段"] == "球队模型输入"
        assert csv_rows["future"]["评估覆盖"] == "输入缺失"


def test_prediction_csv_shows_original_calendar_clocks_separately_from_the_formal_decision():
    import csv
    from io import StringIO
    from tools.sports_paper_handoff.fixture_predictions.export_csv import export

    time = "2026-12-05T12:39:20+00:00"
    game = {"fixture_id": "football-a", "sport": "football", "revision": 1, "league": "epl", "scope": "reference",
            "home": "Home", "away": "Away", "kickoff": "2026-12-06T14:00:00+00:00",
            "forecast": {"basis": "epl_score_research", "probabilities": {"home": .4}},
            "decision": {"status": "insufficient_data", "reason": "team_model_missing",
                         "stage": "current_team_model", "coverage": "missing_inputs"}}
    archived = {"state": "historical", "reasons": ["expired_source_http_receipt"],
                "receipt": {"http_received_at": "2026-12-05T11:55:37+00:00",
                            "center_published_at": "2026-12-06T00:00:00+00:00"}}
    calendar = {"primary": {"status": "paused", "http_status": 401, "since_utc": time},
                "sources": {"openligadb": archived}}
    stream = StringIO()
    export({"as_of": time, "fixtures": [{**game, "approved_calendar": calendar}, game]}, stream)
    observed, missing = list(csv.DictReader(StringIO(stream.getvalue())))
    assert observed["正式结论"] == "数据不足" and observed["主胜%"] == "40.00"
    assert observed["决策阶段"] == "现役球队模型输入" and observed["评估覆盖"] == "输入缺失"
    assert observed["主赛历状态"] == "已暂停（HTTP 401）" and observed["暂停起始（北京）"] == "2026-12-05 20:39:20"
    assert observed["备选赛历核验与实收（北京）"] == "OpenLigaDB 仅供历史核对（来源收件已过期，来源实收 2026-12-05 19:55:37）"
    assert not any(missing[key] for key in ("主赛历状态", "暂停起始（北京）", "备选赛历核验与实收（北京）"))


def test_prediction_csv_labels_source_refusal_as_blocked():
    import csv
    from io import StringIO
    from tools.sports_paper_handoff.fixture_predictions.export_csv import export

    game = {"fixture_id": "football-refused", "sport": "football", "revision": 1, "league": "epl",
            "scope": "reference", "home": "Home", "away": "Away", "kickoff": "2026-12-06T14:00:00+00:00",
            "forecast": {"basis": "unavailable", "probabilities": {}, "reason": "calendar_source_paused"},
            "decision": {"status": "blocked", "reason": "calendar_source_paused",
                         "stage": "team_model", "coverage": "blocked"}}
    stream = StringIO()

    export({"as_of": "2026-12-06T12:00:00+00:00", "fixtures": [game]}, stream)

    row, = csv.DictReader(StringIO(stream.getvalue()))
    assert row["正式结论"] == "流程阻塞"
    assert row["决策阶段"] == "球队模型输入"
    assert row["评估覆盖"] == "阻塞"
    assert row["正式原因"] == "赛历来源已暂停"


def test_report_and_csv_correct_legacy_research_discovery_without_changing_stored_evidence(db, monkeypatch):
    import csv
    from io import StringIO

    from polymarket_alpha_lab.papersim import euro_soccer_prediction_reference as study
    from tools.sports_paper_handoff.fixture_predictions.export_csv import export

    leagues = ("por", "scop", "bel1", "nor", "tur", "bra", "uru1", "uzb1", "col2", "aseanc")
    monkeypatch.setattr(study, "read_references", lambda *_: {"by_fixture": {}})
    legacy_review = {"reason": "unsupported_league", "outcome": "unsupported_league", "stage": "t30",
                     "coverage": "source_gap", "reviewed": NOW - timedelta(minutes=1)}
    monkeypatch.setattr(coverage, "_decisions", lambda *_: ({("uru1", 1): legacy_review}, {}))
    connect, _ = db
    with connect() as connection:
        for code in (*leagues, "bel2"):
            item = fixture(code, watch=False)
            item["info"].update(league=code, reason="重点比赛，联赛未纳入模型" if code == "uru1" else "联赛未纳入模型，仅观察")
            connection.execute("""INSERT INTO football_notify.fixture
                (id,revision,kickoff,fixture_state,info,watch,highlight,first_seen,last_seen)
                VALUES (%(id)s,1,%(kickoff)s,'scheduled',%(info)s,false,false,%(first_seen)s,%(last_seen)s)""",
                               {**item, "info": jsonb(item["info"])})
        report = coverage.report(connection, NOW)
        snapshots = connection.execute("SELECT DISTINCT info->>'reason' AS reason FROM football_notify.fixture").fetchall()
    assert {r["reason"] for r in snapshots} == {"重点比赛，联赛未纳入模型", "联赛未纳入模型，仅观察"}
    stream = StringIO()
    export(report, stream)
    exported = {row["比赛编号"]: row for row in csv.DictReader(StringIO(stream.getvalue()))}
    games = {game["fixture_id"]: game for game in report["fixtures"]}
    for code in leagues:
        assert games[code]["discovery_reason"] == exported[code]["发现或采集说明"] == "联赛已登记研究模型"
        assert games[code]["scope"] == "reference" and exported[code]["正式结论"] in {"数据不足", "流程阻塞"}
    assert games["uru1"]["decision"]["reason"] == "formal_model_unavailable"
    assert exported["uru1"]["正式原因"] == "本次正式复核缺可用球队模型"
    assert games["bel2"]["scope"] == "discovery"
    assert exported["bel2"]["发现或采集说明"] == "联赛未纳入模型，仅观察"
    assert exported["bel2"]["正式原因"] == "仅发现赛程，尚无登记模型"


def test_published_model_survives_later_scans_in_as_of_and_postgame_reports(db):
    from tests.test_sports_paper_football_prediction_report import START, TIME, attached

    connect, _ = db
    info = attached()
    key = info["id"]
    next_scan = TIME + timedelta(minutes=40)
    with connect() as connection:
        connection.execute("""INSERT INTO football_notify.fixture
            (id,revision,kickoff,fixture_state,info,watch,highlight,first_seen,last_seen)
            VALUES (%s,1,%s,'scheduled',%s,true,false,%s,%s)""",
            (key, START, jsonb(info), TIME - timedelta(hours=1), TIME))
        coverage.reconcile(connection, TIME)
        original, = coverage.report(connection, TIME, hours=72)["fixtures"]
        assert len(original["forecast"]["probabilities"]) == 5
        connection.execute("UPDATE football_notify.fixture SET info=info-'model',last_seen=%s WHERE id=%s",
                           (next_scan, key))
        coverage.reconcile(connection, next_scan)
        assert coverage.report(connection, TIME, hours=72)["fixtures"] == [original]
        for cutoff in (TIME - timedelta(minutes=1), TIME + timedelta(minutes=26), next_scan):
            report, = coverage.report(connection, cutoff, hours=72)["fixtures"]
            assert not report["forecast"]["probabilities"]

        after = START + timedelta(minutes=30)
        historical_key = coverage.PREFIX + "history/" + key + "/1/" + original["sha256"]
        with connection.transaction(force_rollback=True):
            connection.execute("UPDATE football_notify.source_cache SET payload=payload || %s WHERE cache_key=%s",
                               (jsonb({"home": "conflicting snapshot"}), historical_key))
            assert not coverage.report(connection, TIME, hours=72)["fixtures"][0]["forecast"]["probabilities"]
            assert not coverage.report(connection, after, hours=0, past_hours=1)["fixtures"][0]["forecast"]["probabilities"]

        later_tick = START + timedelta(days=2)
        assert coverage.reconcile(connection, later_tick)["changed"] == 1
        assert coverage.reconcile(connection, later_tick)["changed"] == 0
        assert coverage.reconcile(connection, after)["changed"] == 0
        result, = coverage.report(connection, after, hours=0, past_hours=1)["fixtures"]
        forecast = result["forecast"]
        assert forecast["basis"] == "retained_pregame_model"
        assert forecast["source_assessment_sha256"] == original["sha256"]
        assert forecast["published_at"] == original["recorded_at"]
        assert forecast["models"] == original["forecast"]["models"]
        assert forecast["probabilities"] == original["forecast"]["probabilities"]
        assert result["decision"]["status"] == "not_evaluated"
        assert result["decision"]["reason"] == "no_recorded_pregame_decision"
        connection.execute("UPDATE football_notify.fixture SET revision=2 WHERE id=%s", (key,))
        revised, = coverage.report(connection, after, hours=0, past_hours=1)["fixtures"]
        assert not revised["forecast"]["probabilities"]


def test_as_of_replay_keeps_expired_market_quote_out_of_forecast(db):
    connect, _ = db
    row = fixture()
    with connect() as connection:
        connection.execute("""INSERT INTO football_notify.fixture
            (id,revision,kickoff,fixture_state,info,watch,highlight,first_seen,last_seen)
            VALUES (%(id)s,1,%(kickoff)s,'scheduled',%(info)s,true,false,%(first_seen)s,%(last_seen)s)""",
            dict(row, info=jsonb(row["info"])))
        packet = market(row)
        for suffix, doc in (("market-wire/" + packet["sha256"], {"sha256": packet["sha256"]}),
                            ("market/g1/1", packet)):
            connection.execute("INSERT INTO football_notify.source_cache VALUES (%s,%s)",
                               (coverage.PREFIX + suffix, jsonb(doc)))
        coverage.reconcile(connection, NOW)
        original, = coverage.report(connection, NOW)["fixtures"]
        later = NOW + timedelta(minutes=10)
        connection.execute("UPDATE football_notify.fixture SET last_seen=%s", (later,))
        coverage.reconcile(connection, later)
        assert coverage.report(connection, NOW)["fixtures"] == [original]
        expired, = coverage.report(connection, NOW + timedelta(minutes=5))["fixtures"]
        assert not expired["forecast"]["probabilities"]
        assert expired["last_available_forecast"]["valid_until"] == packet["valid_until"]


def test_as_of_reports_preserve_provider_names_decision_and_repeated_publication_clocks(db):
    from polymarket_alpha_lab.papersim.football_scan.service import replace_fixture
    from tests.test_sports_paper_football_prediction_report import START, TIME, attached

    ready = dict(attached(), home_id="18", away_id="27", watch=True)
    missing = {k: v for k, v in ready.items() if k != "model"}
    renamed = dict(missing, home="Home FC United")
    del renamed["fixture_id"]
    connect, _ = db
    with connect() as conn:
        conn.execute("SET search_path=football_notify,pg_catalog")
        originals = []
        for minute, info in enumerate((ready, missing, ready, renamed)):
            at = TIME + timedelta(minutes=minute)
            assert replace_fixture(conn, info, START, at)["revision"] == 1
            assert coverage.reconcile(conn, at)["changed"] == 1
            assert coverage.reconcile(conn, at)["changed"] == 0
            document, = coverage.report(conn, at, hours=72)["fixtures"]
            originals.append(document)

        for minute, original in enumerate(originals):
            returned, = coverage.report(conn, TIME + timedelta(minutes=minute), hours=72)["fixtures"]
            assert returned == original
        assert originals[0]["sha256"] == originals[2]["sha256"]
        assert originals[0]["recorded_at"] != originals[2]["recorded_at"]
        assert originals[0]["home"] != originals[3]["home"]
        assert originals[0]["decision"]["reason"] != originals[3]["decision"]["reason"]
        records = conn.execute("SELECT count(*) AS n FROM source_cache WHERE starts_with(cache_key,%s)",
                               (coverage.PREFIX + "publication/",)).fetchone()["n"]
        assert records == 4

        # On upgrade the old writer might only have retained the last recurrence in its current pointer.
        conn.execute("DELETE FROM source_cache WHERE starts_with(cache_key,%s)", (coverage.PREFIX + "publication/",))
        suffix = ready["id"] + "/1"
        conn.execute("""UPDATE source_cache AS current SET payload=jsonb_set(history.payload,'{recorded_at}',%s)
                          FROM source_cache AS history WHERE history.cache_key=%s AND current.cache_key=%s""",
                     (jsonb(originals[2]["recorded_at"]), coverage.PREFIX + "history/" + suffix + "/" + originals[2]["sha256"],
                      coverage.PREFIX + "current/" + suffix))
        assert coverage.reconcile(conn, TIME + timedelta(minutes=3))["changed"] == 1
        assert coverage.report(conn, TIME + timedelta(minutes=2), hours=72)["fixtures"] == [originals[2]]


def test_basketball_contract_expires_at_its_own_clock_in_historical_forecasts(db):
    from polymarket_alpha_lab.papersim.football_scan.service import replace_fixture
    from polymarket_alpha_lab.papersim.sports_settlement import basketball
    from tests.test_papersim_basketball_prediction_report import NOW as observed, TIP, model_fixture

    info = model_fixture("nba")
    verified = observed - basketball._MODEL_AGE + timedelta(minutes=1)
    info["basketball_contracts"] = [{"market_id": "123", "condition_id": "0x" + "a" * 64, "market_kind": "total",
                                     "line": 217.5, "team_side": None, "settlement_scope": basketball.EXPLICIT_OT,
                                     "contract_digest": "b" * 64, "fixture_key": info["id"], "kickoff": info["kickoff"],
                                     "direct_contract_verified": True, "direct_contract_observed_at": verified.isoformat()}]
    connect, _ = db
    with connect() as conn:
        conn.execute("SET search_path=football_notify,pg_catalog")
        replace_fixture(conn, info, TIP, observed)
        coverage.reconcile(conn, observed)
        first, = coverage.report(conn, observed)["fixtures"]
        after = observed + timedelta(minutes=2)
        expected, = coverage.report(conn, after)["fixtures"]
        replace_fixture(conn, info, TIP, after + timedelta(minutes=1))
        coverage.reconcile(conn, after + timedelta(minutes=1))
        assert coverage.report(conn, observed)["fixtures"] == [first]
        past, = coverage.report(conn, after)["fixtures"]
        assert past == expected
        assert len(past["forecast"]["probabilities"]) == 2
        assert all(not m["totals"] for m in past["forecast"]["models"])
        for model in first["forecast"]["models"]:
            assert [item["line"] for item in model["totals"]] == [217.5]
            for item in model["totals"]:
                del item["contract_valid_until"]
        assert coverage._forecast_at_cutoff(first, observed) == first["forecast"]
        assert all(not model["totals"] for model in coverage._forecast_at_cutoff(first, after)["models"])
