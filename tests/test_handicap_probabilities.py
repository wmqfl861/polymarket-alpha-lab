from datetime import UTC, datetime, timedelta
import gzip
import json
from pathlib import Path

import pytest

from polymarket_alpha_lab.papersim import nba_model, soccer_model
from polymarket_alpha_lab.papersim.basketball_scan.models import model_document
from polymarket_alpha_lab.papersim.sports_settlement import models as basketball
from tools.analysis.handicap_probabilities import fixture_probabilities


ARCHIVE = Path(__file__).resolve().parents[1] / "docs/paper-sim/research/handicap-markets-20261130"
CUTOFF = datetime(2026, 11, 30, 6, 52, tzinfo=UTC)


def fixture_market(sport, giver="home"):
    league = "epl" if sport == "football" else "nba"
    event = json.loads(gzip.decompress((ARCHIVE / f"gamma-{league}.json.gz").read_bytes()))
    base = event["slug"].removesuffix("-more-markets")
    market = next(m for m in event["markets"] if m["slug"] == f"{base}-spread-{giver}-1pt5")
    fixture = {"id": f"test:{sport}:{event['gameId']}", "sport": sport, "league": league,
               "state": "scheduled", "base_slug": base, "game_id": str(event["gameId"]),
               "events": [{"id": event["id"], "slug": event["slug"]}], "kickoff": event["startTime"]}
    for team in event["teams"]:
        fixture[team["ordering"]] = team["name"]
        fixture[f"{team['ordering']}_id"] = str(team["id"])
    if sport == "football":
        fixture.update(fixture_id="5795539", fotmob_home_id="8669", fotmob_away_id="9902", fotmob_league_id="47")
        fixture["model"] = {"fixture_id": fixture["fixture_id"], "kickoff": fixture["kickoff"], "league": "EPL",
                            "team_ids": ["8669", "9902"], "observed_at": CUTOFF.isoformat(), "sha256": "1" * 64,
                            "variant_names": list(soccer_model.SWEEP_NAMES), "lambdas": [[3., 0.5]] * 10}
    else:
        official = {"provider": "espn:nba", "id": "401", "home_id": "30", "away_id": "27",
                    "state": "scheduled", "kickoff": fixture["kickoff"]}
        fixture["basketball_official"] = official
        values = {"variant_names": list(nba_model.VARIANT_NAMES), "distributions": [[0., 5., 200., 11.]] * 6}
        fixture["model"] = model_document(fixture, official, basketball.NBA_VERSION, values, CUTOFF)
    return fixture, event, market


@pytest.mark.parametrize("giver", ["home", "away"])
def test_football_half_line_respects_giver_and_outcome_token_order(giver):
    fixture, event, market = fixture_market("football", giver)
    market["outcomes"] = json.loads(market["outcomes"])[::-1]
    market["clobTokenIds"] = json.loads(market["clobTokenIds"])[::-1]
    result = fixture_probabilities(fixture, event, market, as_of=CUTOFF)
    sides = result["sides"]
    assert result["amount_cny"] == 0 and result["research_only"]
    assert (sides[giver]["handicap"], sides[giver]["team"]) == (-1.5, fixture[giver])
    assert sides[giver]["token_id"] == dict(zip(market["outcomes"], market["clobTokenIds"]))[fixture[giver]]
    assert len(sides[giver]["qs_variants"]) == 10
    assert sides["home"]["model_median"] > 0.5
    assert [x + y for x, y in zip(sides["home"]["qs_variants"], sides["away"]["qs_variants"])] == pytest.approx([1] * 10)
    assert sides[giver]["qs_variants"][0] == pytest.approx(
        soccer_model.cover_probability(soccer_model.variant_outputs(3., 0.5, rho=0.), giver, -1.5))


@pytest.mark.parametrize("giver", ["home", "away"])
def test_nba_half_line_giver_covers_less_often_than_receiver_for_even_teams(giver):
    fixture, event, market = fixture_market("basketball", giver)
    market["description"] += "\nThe result will be determined based on the final score including any overtime periods."
    result = fixture_probabilities(fixture, event, market, as_of=CUTOFF)
    sides = result["sides"]
    other = "away" if giver == "home" else "home"
    assert result["model_version"] == basketball.NBA_VERSION
    assert (sides[giver]["handicap"], sides[other]["handicap"]) == (-1.5, 1.5)
    assert sides[giver]["model_median"] == pytest.approx(0.3820885778)
    assert sides[giver]["model_median"] + sides[other]["model_median"] == pytest.approx(1)


def test_nba_parent_overtime_terms_do_not_authorize_a_spread_projection():
    fixture, event, market = fixture_market("basketball")
    with pytest.raises(ValueError, match="overtime_unverified"):
        fixture_probabilities(fixture, event, market, as_of=CUTOFF)


def test_regulation_only_basketball_contract_cannot_inherit_a_full_game_estimate():
    fixture, event, market = fixture_market("basketball")
    market["description"] += "\nThis market uses the regulation score only, without overtime."
    with pytest.raises(ValueError, match="overtime_unverified"):
        fixture_probabilities(fixture, event, market, as_of=CUTOFF, include_conditional=True)


def test_euroleague_alphanumeric_official_ids_and_registered_challenger():
    # Constructed league contract and distributions using the archived NBA shape.
    fixture, event, market = fixture_market("basketball")
    names = {"Hornets": "Real Madrid", "Wizards": "Olympiacos"}
    base = "euroleague-oly-mad-2026-11-30"
    event.update(slug=base, sport={"sport": "euroleague"}, markets=[market])
    fixture.update(id="test:euroleague:1", league="euroleague", base_slug=base, events=[{"id": event["id"], "slug": base}])
    for team in event["teams"]:
        team.update(name=names[team["name"]], league="euroleague")
        fixture[team["ordering"]] = team["name"]
    market["slug"] = f"{base}-spread-home-1pt5"
    for key in ("question", "description", "outcomes"):
        for previous, current in names.items():
            market[key] = market[key].replace(previous, current)
    market["description"] += "\nThe result will be determined based on the final score including any overtime periods."
    official = fixture["basketball_official"]
    official.update(provider="euroleague", id="E2026_123", home_id="MAD", away_id="OLY")
    values = {"variant_names": ["baseline", "registered-candidate"],
              "distributions": [[-3., 5., 156., 11.], [3., 5., 155., 12.]]}
    fixture["model"] = model_document(fixture, official, basketball.EURO_VERSION, values, CUTOFF)
    result = fixture_probabilities(fixture, event, market, as_of=CUTOFF)
    home = result["sides"]["home"]
    assert result["model_version"] == basketball.EURO_VERSION
    assert home["qs_variants"][0] < 0.5 < home["qs_variants"][1]
    assert home["model_median"] == home["qs_variants"][1]


@pytest.mark.parametrize(("target", "field"), [
    ("event", "createdAt"), ("event", "updatedAt"), ("market", "createdAt"),
    ("market", "updatedAt"), ("market", "acceptingOrdersTimestamp"),
])
def test_gamma_terms_modified_after_cutoff_cannot_be_replayed(target, field):
    fixture, event, market = fixture_market("football")
    (event if target == "event" else market)[field] = (CUTOFF + timedelta(seconds=1)).isoformat()
    with pytest.raises(ValueError, match="market_terms_unavailable_at_cutoff"):
        fixture_probabilities(fixture, event, market, as_of=CUTOFF)


@pytest.mark.parametrize("line", [1., 1.25, 1.75])
def test_unsupported_integer_and_quarter_handicaps_are_rejected(line):
    fixture, event, market = fixture_market("football")
    market["line"] = -line
    market["question"] = market["question"].replace("1.5", str(line))
    with pytest.raises(ValueError):
        fixture_probabilities(fixture, event, market, as_of=CUTOFF)


@pytest.mark.parametrize("damage", [
    "kickoff", "game_id", "missing_game_ids", "event", "counterpart", "fotmob", "future_model", "expired_model",
])
def test_forecast_requires_same_fixture_current_inputs_and_exact_market(damage):
    fixture, event, market = fixture_market("football")
    if damage == "kickoff":
        event["startTime"] = CUTOFF.isoformat()
    elif damage == "game_id":
        fixture["game_id"] = "1234567"
    elif damage == "missing_game_ids":
        del fixture["game_id"], event["gameId"]
    elif damage == "event":
        fixture["events"][0]["id"] = "1234567"
    elif damage == "counterpart":
        market = market | {"conditionId": "0x" + "f" * 64}
    elif damage == "fotmob":
        fixture["model"]["team_ids"].reverse()
    elif damage == "future_model":
        fixture["model"]["observed_at"] = (CUTOFF + timedelta(seconds=1)).isoformat()
    elif damage == "expired_model":
        fixture["model"]["observed_at"] = (CUTOFF - timedelta(minutes=26)).isoformat()
    with pytest.raises(ValueError):
        fixture_probabilities(fixture, event, market, as_of=CUTOFF)


@pytest.mark.parametrize("damage", ["ratings_only", "tampered", "unverified_official", "wrong_provider", "league", "late"])
def test_nba_spreads_require_eligible_original_model_with_verified_pregame_evidence(damage):
    fixture, event, market = fixture_market("basketball")
    market["description"] += "\nThe result will be determined based on the final score including any overtime periods."
    cutoff = CUTOFF
    if damage == "ratings_only":
        fixture["nba_ratings_model"] = fixture.pop("model") | {"model_version": basketball.NBA_RATINGS_VERSION}
    elif damage == "tampered":
        fixture["model"]["distributions"][0][0] = 87.0
    elif damage == "unverified_official":
        fixture["basketball_official"]["home_id"] = "25"
    elif damage == "wrong_provider":
        official = fixture["basketball_official"]
        official["provider"] = "euroleague"
        values = {k: fixture["model"][k] for k in ("variant_names", "distributions")}
        fixture["model"] = model_document(fixture, official, basketball.NBA_VERSION, values, CUTOFF)
    elif damage == "league":
        event["sport"]["sport"] = "euroleague"
    else:
        cutoff = datetime.fromisoformat(fixture["kickoff"])
    with pytest.raises(ValueError):
        fixture_probabilities(fixture, event, market, as_of=cutoff)
