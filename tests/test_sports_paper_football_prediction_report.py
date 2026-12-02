from copy import deepcopy
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest

from polymarket_alpha_lab.papersim import soccer_model
from polymarket_alpha_lab.papersim.football_admission.calendar import COMPETITIONS, _calendar_url
from polymarket_alpha_lab.papersim.football_evidence import research
from polymarket_alpha_lab.papersim.football_scan import clubs
from polymarket_alpha_lab.papersim.football_scan.prediction_report import (
    archived_football_prediction, cached_research_prediction, football_predictions,
)
from tests.sports_runtime.test_football_research import AS_OF as RESEARCH_AT, FIXTURE, forecast_cache


TIME = datetime(2026, 12, 1, 9, tzinfo=UTC)
START = TIME + timedelta(days=2)


def fixture():
    return {"id": "gamma:epl:82", "state": "scheduled", "league": "epl", "home": "Home FC", "away": "Away FC",
            "kickoff": clubs.utc_iso(START), "fixture_id": "300", "fotmob_league_id": "47",
            "fotmob_home_id": "18", "fotmob_away_id": "27"}


def attached():
    f = fixture()
    f["model"] = {"fixture_id": f["fixture_id"], "kickoff": f["kickoff"], "team_ids": ["18", "27"],
                  "observed_at": clubs.utc_iso(TIME), "sha256": "a"*64, "league": "EPL",
                  "variant_names": list(soccer_model.SWEEP_NAMES),
                  "lambdas": [[1.55 + i / 40, .95 + i / 80] for i in range(10)]}
    return f


def calendar_row(kickoff, *, state="finished"):
    return {"home": "Home FC", "away": "Away FC", "home_short": "Home", "away_short": "Away",
            "home_id": "18", "away_id": "27", "kickoff": clubs.utc_iso(kickoff),
            "state": state, "round": 1, "score": [2, 1] if state == "finished" else []}


def season_inputs():
    def block(year, at, n, offset):
        keys = [str(offset+i) for i in range(n)]
        return {"calendar_at": clubs.utc_iso(at), "calendar_sha256": "d"*64,
                "source": _calendar_url(COMPETITIONS["epl"], year),
                "calendar": {key:calendar_row(at - timedelta(hours=i+24)) for i,key in enumerate(keys)},
                "results": {key:[1.75,.8,2,1] for key in keys}}

    previous = block(2025, TIME - timedelta(days=180), 380, 1000)
    current = block(2026, TIME, 8, 200)
    current["calendar"]["300"] = calendar_row(START, state="scheduled")
    return {"epl:2025": previous, "epl:2026": current}


def test_domestic_reports_the_existing_outcome_medians_and_keeps_distinct_variants():
    f = attached()
    r = football_predictions(f, as_of=TIME)
    assert r["basis"] == "attached_team_model"
    model = r["models"][0]
    assert model["sha256"] == f["model"]["sha256"] and model["observed_at"] == clubs.utc_iso(TIME)
    actual = [soccer_model.variant_outputs(*pair, rho=spec.rho)
              for pair, spec in zip(f["model"]["lambdas"], soccer_model.SWEEPS, strict=True)]
    home = [x.home_win for x in actual]
    under = [1.0 - soccer_model.over_probability(x, 2.5) for x in actual]
    assert model["variant_probabilities"]["home"] == home
    assert model["variant_probabilities"]["under_2_5"] == under
    assert r["probabilities"]["home"] == soccer_model.median(home)
    assert r["probabilities"]["under_2_5"] == soccer_model.median(under)


def test_wrong_teams_stale_unsigned_or_postkickoff_models_remain_unavailable():
    f = attached()
    for f2, clock, code in (
        (f | {"fotmob_home_id":"29"}, TIME, "team_model_unverified"),
        (f | {"fotmob_league_id":"87"}, TIME, "team_model_identity"),
        (f, TIME + timedelta(minutes=26), "team_model_stale"),
        (f, TIME - timedelta(seconds=1), "team_model_clock"),
        (f | {"model":f["model"] | {"sha256":"x"}}, TIME, "team_model_digest"),
        (f, START, "fixture_not_prematch"),
        (f | {"state":"postponed"}, TIME, "fixture_not_prematch"),
    ):
        result = football_predictions(f2, as_of=clock)
        assert not result["models"] and result["probabilities"] == {} and result["reason_code"] == code


def test_registered_attached_research_uses_its_original_per_market_quote():
    saved, = research.available_forecasts(FIXTURE, RESEARCH_AT, forecast_cache())
    r = football_predictions(saved.fixture, as_of=RESEARCH_AT)
    assert r["basis"] == "registered_research_forecast"
    assert r["models"][0]["role"] == "registered_reference"
    assert r["models"][0]["sha256"] == saved.evidence["sha256"]
    over = saved.market_quote(SimpleNamespace(kind="total", line=2.5), SimpleNamespace(side="over"))
    assert r["models"][0]["variant_probabilities"]["over_2_5"] == list(over["qs_variants"])
    changed = deepcopy(saved.fixture)
    changed["research"]["variant_rates"]["1x2"][0][0] += .1
    assert football_predictions(changed, as_of=RESEARCH_AT)["probabilities"] == {}
    assert football_predictions(saved.fixture, as_of=RESEARCH_AT+timedelta(minutes=26))["probabilities"] == {}
    assert football_predictions(FIXTURE, as_of=RESEARCH_AT)["reason_code"] == "research_forecast_missing"


def test_aged_attached_research_versions_replay_at_their_observation_and_keep_the_current_clock_gate():
    saved, = research.available_forecasts(FIXTURE, RESEARCH_AT, forecast_cache())
    later = RESEARCH_AT + timedelta(hours=2)
    old = archived_football_prediction(saved.fixture, as_of=later, seasons={})
    fresh = football_predictions(saved.fixture, as_of=RESEARCH_AT)
    assert old["report_only"] and old["basis"] == "archived_registered_research_forecast"
    assert old["probabilities"] == fresh["probabilities"]
    assert old["models"][0]["observed_at"] == clubs.utc_iso(RESEARCH_AT)
    assert football_predictions(saved.fixture, as_of=later)["probabilities"] == {}
    assert archived_football_prediction(saved.fixture, as_of=RESEARCH_AT-timedelta(seconds=1), seasons={})["models"] == []
    assert archived_football_prediction(saved.fixture | {"home": "Other FC"}, as_of=later, seasons={})["models"] == []


def test_unattached_registered_team_forecast_rebuilds_using_only_the_original_calendar_at():
    cache = forecast_cache()
    original, = research.available_forecasts(FIXTURE, RESEARCH_AT, cache)
    later = RESEARCH_AT + timedelta(hours=2)
    r = cached_research_prediction(FIXTURE, as_of=later, research_cache=cache)
    assert r["report_only"] and r["basis"] == "reconstructed_registered_research_forecast"
    assert r["models"][0]["observed_at"] == clubs.utc_iso(RESEARCH_AT)
    assert r["models"][0]["sha256"] == original.evidence["sha256"]
    assert r["models"][0]["archive"]["team_ids"] == ["9863", "975619"]
    assert r["probabilities"] == football_predictions(original.fixture, as_of=RESEARCH_AT)["probabilities"]
    assert cached_research_prediction(FIXTURE, as_of=later+timedelta(minutes=1), research_cache=cache) == r
    assert cached_research_prediction(FIXTURE, as_of=RESEARCH_AT-timedelta(seconds=1), research_cache=cache)["models"] == []
    assert cached_research_prediction(FIXTURE | {"fotmob_home_id":"27"}, as_of=later, research_cache=cache)["models"] == []
    assert cached_research_prediction(FIXTURE | {"home":"Other"}, as_of=later, research_cache=cache)["models"] == []
    block = cache["research"]["seasons"]["bra:2026"]
    block["matches"].append(["5301111", clubs.utc_iso(RESEARCH_AT+timedelta(minutes=15)),
                             "9863", "975660", "fluminense", "other"])
    assert cached_research_prediction(FIXTURE, as_of=later, research_cache=cache)["reason_code"] == "research_archive_intervening_fixture"


def test_archive_rebuilds_at_original_clock_and_never_overwrites_a_freshness_check():
    f, seasons = fixture(), season_inputs()
    f = {k:v for k,v in f.items() if not k.startswith("fotmob_") and k != "fixture_id"}
    now = TIME + timedelta(hours=9)
    r = archived_football_prediction(f, as_of=now, seasons=seasons)
    assert r["basis"] == "archived_team_model" and r["report_only"]
    model = r["models"][0]
    assert model["archive"]["team_ids"] == ["18", "27"] and model["archive"]["match_id"] == "300"
    assert model["observed_at"] == clubs.utc_iso(TIME)
    assert model["archive"]["history_count"] == [8, 380]
    with_future = deepcopy(seasons)
    with_future["epl:2026"]["calendar"]["499"] = calendar_row(START + timedelta(days=1))
    with_future["epl:2026"]["results"]["499"] = [16.8,14.5,9,7]
    assert archived_football_prediction(f, as_of=now, seasons=with_future) == r
    assert archived_football_prediction(f, as_of=now + timedelta(minutes=1), seasons=seasons) == r
    assert football_predictions(f, as_of=now)["probabilities"] == {}


@pytest.mark.parametrize("problem,code", [
    ("unplayed","archive_intervening_fixture"), ("incomplete","archive_previous_season_incomplete"),
    ("score","archive_unsigned_result"), ("duplicate","archive_fixture_unmatched"),
    ("timezone","archive_clock_invalid"), ("prior_late","archive_previous_later_than_cutoff"),
    ("reversed","archive_fixture_conflict"), ("foreign","archive_inputs_missing"),
])
def test_unverified_archive_is_reported_with_the_real_gap(problem, code):
    f, seasons = fixture(), season_inputs()
    old, new = seasons["epl:2025"], seasons["epl:2026"]
    now = TIME + timedelta(days=1)
    if problem == "unplayed":
        new["calendar"]["501"] = calendar_row(TIME + timedelta(minutes=20), state="scheduled")
    elif problem == "incomplete":
        old["calendar"].pop("1000")
    elif problem == "score":
        new["results"]["200"] = [1, .5, 0, 0]
    elif problem == "duplicate":
        new["calendar"]["501"] = new["calendar"]["300"]
    elif problem == "timezone":
        new["calendar_at"] = "2026-12-01T09:30:00"
    elif problem == "prior_late":
        old["calendar_at"] = clubs.utc_iso(TIME + timedelta(hours=1))
    elif problem == "reversed":
        f["fotmob_home_id"] = "27"
    elif problem == "foreign":
        old["source"] = new["source"]
    r = archived_football_prediction(f, as_of=now, seasons=seasons)
    assert r["probabilities"] == {} and r["reason_code"] == code
