"""Replay registered team models against the full-game spread terms known before kickoff."""
from datetime import datetime
import re

from polymarket_alpha_lab.papersim import soccer_model
from polymarket_alpha_lab.papersim.basketball_study.bbl import PROVIDER as BBL_PROVIDER
from polymarket_alpha_lab.papersim.basketball_study.models import EURO_CODES
from polymarket_alpha_lab.papersim.basketball_study import public_data as common
from polymarket_alpha_lab.papersim.basketball_study.research import AMBIGUOUS_OT, EXPLICIT_OT
from polymarket_alpha_lab.papersim.football_admission.calendar import COMPETITIONS
from polymarket_alpha_lab.papersim.football_evidence import public_data as soccer
from polymarket_alpha_lab.papersim.football_evidence.database import is_hex
from polymarket_alpha_lab.papersim.pipeline import MODEL_VERSION_SOCCER
from polymarket_alpha_lab.papersim.sports_settlement import basketball
from polymarket_alpha_lab.papersim.sports_settlement import models as basketball_models

from .sports_handicap_quotes import handicap


_OFFICIAL_PROVIDERS = {
    "nba": "espn:nba", "bkvtb": "vtb", "bkbbl": BBL_PROVIDER,
    **dict.fromkeys(EURO_CODES, "euroleague"),
}


def _pregame_fixture(fixture, event, market, as_of):
    kickoff = common.stamp(fixture.get("kickoff"))
    if (not isinstance(as_of, datetime) or as_of.utcoffset() is None or not kickoff or as_of >= kickoff
            or fixture.get("state") != "scheduled" or common._gamma_state(event) != "scheduled"
            or event.get("active") is not True or event.get("closed") is not False or event.get("archived")
            or any(time != kickoff for time in (common.stamp(event.get("startTime")),
                                                 common.stamp(market.get("gameStartTime"))))):
        raise ValueError("fixture_not_verified_pregame")
    for body in (event, market):
        for field in ("createdAt", "updatedAt", "acceptingOrdersTimestamp"):
            if body.get(field) is not None:
                observed = common.stamp(body[field])
                if observed is None or observed > as_of:
                    raise ValueError("market_terms_unavailable_at_cutoff")

    refs = {(common.numeric_id(ref.get("id")), ref.get("slug")) for ref in common.rows(fixture.get("events"))}
    slug = event.get("slug")
    league = fixture.get("league")
    event_id = common.numeric_id(event.get("id"))
    market_id = common.numeric_id(market.get("id"))
    game_id = common.numeric_id(fixture.get("game_id"))
    if (not fixture.get("id") or not isinstance(slug, str) or not event_id or not market_id
            or slug.removesuffix("-more-markets") != fixture.get("base_slug") or (event_id, slug) not in refs
            or slug.partition("-")[0] != league or common.record(event.get("sport")).get("sport", league) != league
            or not game_id or game_id != common.numeric_id(event.get("gameId"))
            or [m for m in common.rows(event.get("markets")) if common.numeric_id(m.get("id")) == market_id] != [market]):
        raise ValueError("market_fixture_identity_mismatch")
    team_rows = common.rows(event.get("teams"))
    if (len(team_rows) != 2 or team_rows != event.get("teams")
            or not all(isinstance(team.get("name"), str) and team["name"] for team in team_rows)
            or {team.get("ordering") for team in team_rows} != {"home", "away"}
            or not all(isinstance(market.get(key), str) and market[key]
                       for key in ("conditionId", "slug", "question", "description"))):
        raise ValueError("spread_contract_fields_unverified")
    return {team["ordering"]: team for team in team_rows}


def _soccer_probabilities(fixture, giving_side, amount, as_of):
    league = COMPETITIONS.get(fixture.get("league"))
    data = common.record(fixture.get("model"))
    team_ids = [common.numeric_id(fixture.get(key)) for key in ("fotmob_home_id", "fotmob_away_id")]
    if (not league or common.numeric_id(fixture.get("fotmob_league_id")) != str(league.fotmob_id)
            or not common.numeric_id(fixture.get("fixture_id")) or not all(team_ids) or team_ids[0] == team_ids[1]
            or data.get("league") != league.model_league or not is_hex(data.get("sha256"))):
        raise ValueError("football_model_identity_or_source_missing")
    projection = soccer._model_projection(fixture, as_of)
    if not projection:
        raise ValueError("football_model_stale_or_unverified")
    document, outputs, _ = projection
    covers = [soccer_model.cover_probability(output, giving_side, -amount) for output in outputs]
    if not all(0 <= probability <= 1 for probability in covers):
        raise ValueError("football_spread_probability_out_of_range")
    receiver = "away" if giving_side == "home" else "home"
    probabilities = {giving_side: covers, receiver: [1.0 - prob for prob in covers]}
    quotes = {side: {"qs_variants": values, "model_median": soccer_model.median(values)}
              for side, values in probabilities.items()}
    return MODEL_VERSION_SOCCER, document, quotes


def _basketball_probabilities(fixture, giving_side, amount, as_of):
    official = common.record(fixture.get("basketball_official"))
    league = fixture.get("league")
    provider = _OFFICIAL_PROVIDERS.get(league)
    if provider is None:
        raise ValueError("basketball_spread_model_not_registered")
    official_ids = [official.get(field) for field in ("id", "home_id", "away_id")]
    if league == "nba":
        official_ids = [common.numeric_id(value) for value in official_ids]
    if (official.get("state") != "scheduled" or official.get("provider") != provider
            or not all(isinstance(value, str) and value.strip() for value in official_ids)
            or official_ids[1] == official_ids[2]
            or common.stamp(official.get("kickoff")) != common.stamp(fixture["kickoff"])):
        raise ValueError("basketball_official_fixture_unverified")
    version = basketball_models.NBA_VERSION if league == "nba" else basketball_models.EURO_VERSION
    document = basketball._verified_model(fixture, official, as_of)
    if not document or document.get("model_version") != version:
        raise ValueError("basketball_spread_model_stale_or_unverified")
    # The registered quote expects the score margin the home team must exceed.
    home_margin = amount if giving_side == "home" else -amount
    quotes = {side: basketball_models.quote(document, "spread", home_margin, side) for side in ("home", "away")}
    if not all(quotes.values()):
        raise ValueError("basketball_spread_quote_unavailable")
    return version, document, quotes


def fixture_probabilities(fixture, event, market, *, as_of, include_conditional=False):
    """Price both sides of one pregame, two-team half-line from attached model inputs.

    Callers supply the fixture revision and Gamma response available at the cutoff.
    The NBA ratings challenger has no registered spread quote. The original NBA
    model and the registered European models supply their own variant aggregation.
    """
    teams = _pregame_fixture(fixture, event, market, as_of)
    sport = fixture.get("sport", "football")
    giver, amount, tokens, _, scope = handicap(event, market, sport)
    required_scope = "90_minutes_plus_stoppage" if sport == "football" else EXPLICIT_OT
    if scope != required_scope:
        if (not include_conditional or sport != "basketball" or scope != AMBIGUOUS_OT
                or re.search(r"\b(?:overtime|regulation|extra (?:time|periods?))\b", market["description"], re.I)):
            raise ValueError(scope)
    for side, team in teams.items():
        if not soccer._same_gamma_team({"name": fixture.get(side), "id": fixture.get(f"{side}_id")}, team):
            raise ValueError("event_team_mismatch")
    giving_side = "home" if teams["home"]["name"] == giver else "away"
    project = _soccer_probabilities if sport == "football" else _basketball_probabilities
    version, document, quotes = project(fixture, giving_side, amount, as_of)
    sides = {}
    for side, quote in quotes.items():
        name = teams[side]["name"]
        sides[side] = {"team": name, "token_id": tokens[name],
                       "handicap": -amount if side == giving_side else amount, **quote}
    forecast = {"fixture_id": fixture["id"], "market_id": market["id"], "condition_id": market["conditionId"],
                "settlement_scope": scope, "as_of": common.utc_iso(as_of), "model_version": version,
                "model_observed_at": document["observed_at"], "model_sha256": document["sha256"],
                "variant_names": document["variant_names"], "sides": sides, "research_only": True, "amount_cny": 0}
    if scope != required_scope:
        forecast["assumed_score_scope"] = required_scope
    return forecast
