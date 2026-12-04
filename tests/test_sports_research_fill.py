"""Offline contract, pricing and raw-receipt checks for prospective one-share entries."""

from datetime import UTC, datetime, timedelta
from hashlib import sha256
import json

import pytest

from polymarket_alpha_lab.papersim import soccer_model
from polymarket_alpha_lab.papersim.basketball_scan.models import model_document
from polymarket_alpha_lab.papersim.euro_soccer_store import ArchivedResponse
from tools.analysis import sports_research_fill as fills


NOW = datetime(2026, 12, 4, 18, tzinfo=UTC)
TIP = NOW + timedelta(hours=2)
CONDITION = "0x" + "1" * 64


def iso(at):
    return fills.common.utc_iso(at)


def envelope(payload, request, received, key="payload"):
    raw = json.dumps(payload, separators=(",", ":")).encode()
    digest = sha256(raw).hexdigest()
    rc = {"body_sha256": digest, "namespace": fills._NAMESPACE, "receipt_id": "test-receipt",
          "received_at": iso(received), "requested_at": iso(received - timedelta(seconds=1)),
          "request": request, "request_key": fills._NAMESPACE + "/requests/" + fills.common.document_digest(request)}
    receipt = json.dumps(rc, separators=(",", ":")).encode()
    return {key: payload, "received_at": received, "sha256": digest, "receipt_sha256": sha256(receipt).hexdigest(),
            "raw": raw, "receipt_raw": receipt}


def event_envelope(event):
    request = {"method": "GET", "url": fills.pm.GAMMA_EVENTS_URL + "/" + event["id"], "body": None}
    return dict(envelope(event, request, NOW - timedelta(seconds=8), "event"), market_id="321")


def batch_envelope(body, *, url=None, tokens=None):
    request = {"method": "POST", "url": url or fills.pm.CLOB_BASE_URL + "/books",
               "body": [{"token_id": t} for t in (tokens if tokens is not None else [b["asset_id"] for b in body])]}
    return envelope(body, request, NOW - timedelta(seconds=2))


def book(token, bid, ask, *, seconds=3, depth=2, condition=CONDITION):
    return {"asset_id": token, "market": condition, "timestamp": str(int((NOW - timedelta(seconds=seconds)).timestamp() * 1000)),
            "bids": [{"price": str(bid), "size": "3"}], "asks": [{"price": str(ask), "size": str(depth)}]}


def scenario(league="cbb"):
    football = league == "epl"
    sport = "football" if football else "basketball"
    slug = league + "-owl-cat-2026-12-04"
    rules = ("If Owls wins, this market will resolve to \"Yes\". Otherwise, this market will resolve to \"No\". "
             "This market refers to the first 90 minutes of regular play plus stoppage time.") if football else (
        'If the Owls win, the market will resolve to "Owls".\n'
        'If the Cats win, the market will resolve to "Cats".\nThe final score includes overtime.')
    raw = {"id": "321", "slug": slug + "-owl" if football else slug, "conditionId": CONDITION,
           "question": "Will Owls win?" if football else "Owls vs. Cats", "groupItemTitle": "Owls",
           "description": rules, "sportsMarketType": "moneyline", "line": None, "active": True, "archived": False,
           "closed": False, "acceptingOrders": True, "enableOrderBook": True, "gameStartTime": iso(TIP),
           "resolutionSource": {"nba": "https://www.nba.com/", "euroleague": "https://www.euroleaguebasketball.net/",
                                "bkbbl": "https://www.easycredit-bbl.de/"}.get(league, "https://www.ncaa.com/"),
           "feesEnabled": True, "feeSchedule": {"takerOnly": True, "rate": 0.05, "exponent": 1},
           "outcomes": '["No","Yes"]' if football else '["Cats","Owls"]', "clobTokenIds": '["302","301"]'}
    event = {"id": "123", "slug": slug, "sport": {"sport": league}, "gameId": "901", "active": True, "closed": False,
             "startTime": iso(TIP), "teams": [{"ordering": "away", "id": "2", "name": "Cats"},
                                               {"ordering": "home", "id": "1", "name": "Owls"}], "markets": [raw]}
    key = sport + ":game:901"
    info = {"id": key, "league": league, "sport": sport, "state": "scheduled", "kickoff": iso(TIP),
            "home": "Owls", "away": "Cats", "home_id": "1", "away_id": "2", "game_id": "901",
            "base_slug": slug, "events": [{"slug": slug, "id": "123"}]}
    fixture = {k: info[k] for k in ("sport", "league", "kickoff", "home", "away")}
    fixture.update(info=info, fixture_key=key, revision=3)
    forecast = None
    if football:
        info.update(fixture_id="55", fotmob_home_id="44", fotmob_away_id="33", fotmob_league_id="47")
        info["model"] = {"fixture_id": "55", "kickoff": iso(TIP), "league": "EPL", "team_ids": ["44", "33"],
                         "observed_at": iso(NOW - timedelta(minutes=1)), "sha256": "5" * 64,
                         "variant_names": list(soccer_model.SWEEP_NAMES), "lambdas": [[2.3, 0.9]] * 10}
    elif league in fills.college.LEAGUES:
        forecast = {"college_forecast": {"fixture_key": key, "revision": 3, "league": league, "kickoff": TIP,
                    "official_id": "42", "home_id": "400", "away_id": "500", "neutral": False,
                    "home_probability": .60, "model_version": fills.college.VERSION, "observed_at": NOW - timedelta(hours=1),
                    "ratings_through": fills.college.season_day(NOW) - timedelta(days=2)}}
    else:
        official = {"provider": {"nba": "espn:nba", "bkbbl": "easycredit-bbl"}.get(league, "euroleague"),
                    "state": "scheduled", "neutral": False, "kickoff": iso(TIP), "id": "42", "home_id": "400", "away_id": "500"}
        info["basketball_official"] = official
        versions = [(fills.models.EURO_VERSION, ["baseline", "registered-candidate"], "model")]
        if league == "nba":
            versions = [(fills.models.NBA_VERSION, list(fills.models.nba_model.VARIANT_NAMES), "model"),
                        (fills.models.NBA_RATINGS_VERSION, list(fills.models.ratings.VARIANT_NAMES), "nba_ratings_model")]
        for version, names, role in versions:
            values = {"variant_names": names, "distributions": [[3, 12, 220, 12]] * len(names)}
            if role == "nba_ratings_model":
                values.update(input_cutoff=iso(NOW - timedelta(hours=3)), input_sha256="6" * 64)
            info[role] = model_document(info, official, version, values, NOW - timedelta(minutes=1))
    others = [book(str(t), .35, .65, condition="0x" + str(t % 5 + 2) * 64) for t in range(600, 606)]
    return fixture, event, [*others, book("302", .50, .53, seconds=6), book("301", .47, .50)], forecast


def evaluate(inputs, *, now=NOW):
    fixture, event, books, forecast = inputs
    return fills.evaluate_market(fixture, event_envelope(event), batch_envelope(books), forecast, as_of=now)


@pytest.mark.parametrize("neutral", [True, None])
def test_nba_skips_neutral_and_unverified_venues(neutral):
    inputs = scenario("nba")
    inputs[0]["info"]["basketball_official"]["neutral"] = neutral
    result = evaluate(inputs)
    assert result["positions"] == [] and "nba_non_neutral_venue_unverified" in result["reasons"]


@pytest.mark.parametrize("league", ["epl", "cbb", "cwbb", "nba", "euroleague", "bkbbl"])
def test_eligible_position_has_preexisting_model_actual_price_fee_both_books_and_revision(league):
    fixture, event, books, forecast = inputs = scenario(league)
    result = evaluate(inputs)
    assert result["status"] == "eligible", result["reasons"]
    position, = result["positions"]
    assert position["fixture"]["revision"] == 3
    assert position["fixture"]["official_id"] == ("55" if league == "epl" else "42")
    assert position["market"]["direction"] == "home" and position["market"]["token_id"] == "301"
    assert position["market"]["event_id"] == "123" and position["market"]["kind"] == "match_winner"
    assert position["market"]["terms_sha256"] == fills.terms_digest(event["markets"][0])
    entry = position["entry"]
    assert entry["price"] == .50 and entry["fee_per_share"] == pytest.approx(.0125)
    assert entry["quantity_shares"] == 1 and entry["amount_cny"] == 0 and entry["entered_at"] == iso(NOW)
    quoted = NOW - timedelta(seconds=6)
    assert entry["quoted_at"] == iso(quoted) and entry["valid_until"] == iso(quoted + fills.BOOK_AGE[fixture["sport"]])
    assert set(position["evidence"]["books"]) == {"301", "302"}
    assert position["evidence"]["batch_sha256"] == batch_envelope(books)["sha256"]
    assert bool(position["evidence"].get("single_model_sensitivity")) == (league in fills.college.LEAGUES)
    assert len(position["evidence"]["models"]) == (2 if league == "nba" else 1)
    assert json.loads(json.dumps(result, allow_nan=False)) == result


@pytest.mark.parametrize(("damage", "reason"), [
    ("wrong_clock", "registered_response_or_receipt_binding_invalid"),
    ("wrong_hash", "registered_response_or_receipt_digest_mismatch"),
    ("wrong_receipt_hash", "registered_response_or_receipt_digest_mismatch"),
    ("changed_payload", "registered_response_or_receipt_binding_invalid"),
    ("wrong_endpoint", "same_batch_books_required"),
    ("paired_condition", "paired_book_token_or_condition_mismatch"),
    ("duplicate_other", "paired_book_token_or_condition_mismatch"),
    ("third_token", "paired_book_token_or_condition_mismatch"),
    ("missing_other_side", "paired_book_token_or_condition_mismatch"),
    ("unrequested_other_side", "paired_book_token_or_condition_mismatch"),
    ("stale_opposite", "two_sided_book_expired"),
    ("future_book", "paired_book_unexecutable"),
    ("crossed_opposite", "paired_book_unexecutable"),
    ("reversed_identity", "fixture_gamma_event_unbound"),
    ("no_ot", "overtime_rule_unverified"),
    ("swap_rule", "basketball_moneyline_contract_unverified"),
    ("fee", "fee_schedule_unverified"),
    ("future_model", "college_forecast_time_invalid"),
    ("revision", "forecast_fixture_revision_mismatch"),
    ("handicap", "use_registered_handicap_path"),
    ("totals", "market_kind_outside_winner_registration"),
    ("expiry", "two_sided_book_expired"),
    ("kickoff", "fixture_not_current_pregame"),
])
def test_market_or_source_gap_empties_all_positions(damage, reason):
    fixture, event, books, forecast = scenario()
    selected = event["markets"][0]
    now = NOW
    if damage == "paired_condition":
        books[-2]["market"] = "0x" + "8" * 64
    elif damage == "duplicate_other":
        books.append(books[0])
    elif damage == "third_token":
        books.append(book("900", .3, .4))
    elif damage == "missing_other_side":
        del books[-2]
    elif damage == "stale_opposite":
        books[-2] = book("302", .50, .53, seconds=120)
    elif damage == "future_book":
        books[-2] = book("302", .50, .53, seconds=-1)
    elif damage == "crossed_opposite":
        books[-2] = book("302", .65, .63)
    elif damage == "reversed_identity":
        for team in event["teams"]:
            team["ordering"] = "home" if team["ordering"] == "away" else "away"
    elif damage == "no_ot":
        selected["description"] = selected["description"].replace("The final score includes overtime.", "")
    elif damage == "swap_rule":
        selected["description"] = selected["description"].replace('resolve to "Cats"', 'resolve to "Owls"')
    elif damage == "fee":
        selected["feeSchedule"]["rate"] = .04
    elif damage == "future_model":
        forecast["college_forecast"]["observed_at"] = NOW + timedelta(seconds=1)
    elif damage == "revision":
        forecast["college_forecast"]["revision"] -= 1
    elif damage in ("handicap", "totals"):
        selected["sportsMarketType"] = "spreads" if damage == "handicap" else "totals"
    elif damage == "expiry":
        now = NOW + timedelta(seconds=114)
    elif damage == "kickoff":
        now = TIP
    gamma, batch = event_envelope(event), batch_envelope(books)
    if damage == "wrong_clock":
        batch["received_at"] = NOW
    elif damage == "wrong_hash":
        batch["sha256"] = "0" * 64
    elif damage == "wrong_receipt_hash":
        gamma["receipt_sha256"] = "0" * 64
    elif damage == "changed_payload":
        batch["payload"] = []
    elif damage == "wrong_endpoint":
        batch = batch_envelope(books, url=fills.pm.CLOB_BASE_URL + "/book")
    elif damage == "unrequested_other_side":
        batch = batch_envelope(books, tokens=[b["asset_id"] for b in books if b["asset_id"] != "302"])
    result = fills.evaluate_market(fixture, gamma, batch, forecast, as_of=now)
    assert result["reasons"] == [reason] and result["positions"] == [] and result["entry"] is None


def test_minimum_depth_shared_levels_market_divergence_and_four_price_gates():
    fixture, event, books, forecast = inputs = scenario()
    books[-1] = book("301", .47, .50, depth=.6)
    assert "less_than_one_share_at_best_ask" in evaluate(inputs)["reasons"]
    books[-1]["asks"].append({"price": "0.500", "size": "0.4"})
    assert evaluate(inputs)["status"] == "eligible"
    forecast["college_forecast"]["home_probability"] = .80
    assert "model_market_gap_outside_registered_range" in evaluate(inputs)["reasons"]
    forecast["college_forecast"]["home_probability"] = .53
    result = evaluate(inputs)
    assert not result["positions"] and {"worst_edge", "exec_edge"} <= set(result["reasons"])
    fixture, event, books, forecast = inputs = scenario("euroleague")
    info = fixture["info"]
    m = info["model"]
    m["moneyline"] = [.55, .70]
    m["sha256"] = fills.common.document_digest({k: v for k, v in m.items() if k != "sha256"})
    assert "variant_spread" in evaluate(inputs)["reasons"]


def test_nba_model_expiry_and_archived_response_transport():
    fixture, event, body, forecast = scenario("nba")
    model = fixture["info"]["model"]
    model["observed_at"] = iso(NOW - fills.basketball._MODEL_AGE + timedelta(seconds=5))
    model["sha256"] = fills.common.document_digest({k: v for k, v in model.items() if k != "sha256"})
    gamma, batch = event_envelope(event), batch_envelope(body)
    gamma["books_receipt_raw"] = batch["receipt_raw"]
    archived = ArchivedResponse(body, batch["received_at"], batch["sha256"], batch["raw"], batch["receipt_sha256"])
    assert fills.evaluate_market(fixture, gamma, archived, None, as_of=NOW)["entry"]["valid_until"] == iso(NOW + timedelta(seconds=5))


def test_football_winner_no_binds_opposite_token_and_checks_the_rules():
    fixture, event, books, forecast = inputs = scenario("epl")
    books[-2:] = [book("302", .10, .12), book("301", .88, .90)]
    changed = event["markets"][0]
    position, = evaluate(inputs)["positions"]
    assert (position["market"]["direction"], position["market"]["token_id"], position["market"]["outcome"]) == ("home_no", "302", "No")
    changed["description"] = changed["description"].replace("If Owls wins", "If Cats wins")
    assert evaluate(inputs)["reasons"] == ["football_90_minute_winner_rules_unverified"]


def test_cwbb_original_no_result_only_terms_do_not_identify_a_normal_winner_or_overtime():
    # Gamma market 7190509, 4 Dec 2026. Its two normal-completion payout clauses are absent.
    fixture, event, books, forecast = inputs = scenario("cwbb")
    home, away = "St. John's Red Storm", "Providence Friars"
    fixture.update(home=home, away=away)
    fixture["info"].update(home=home, away=away)
    event["teams"][0]["name"], event["teams"][1]["name"] = away, home
    raw = event["markets"][0]
    raw.update(question="Providence Friars vs. St. John's Red Storm (W)", outcomes=json.dumps([away, home]),
               description="In the upcoming CWBB game between Providence Friars and St. John's Red Storm, "
               "originally scheduled for Friday, December 4, 2026 at 2:00 PM ET (as of creation of the first "
               "market related to the event):\n\nIf this market's outcome was definitively determined under its "
               "rules by the listed resolution sources before abandonment, that outcome will stand. Otherwise, "
               "the following no-result provisions apply. If the game is canceled, does not start by Sunday, "
               "December 6, 2026, 11:59 PM ET, or is abandoned with no official result by that time, this "
               "market will resolve 50-50.")
    assert evaluate(inputs)["reasons"] == ["normal_winner_and_overtime_terms_missing"]
    # Once a listing *itself* supplies both verified rules, the (W) in the title is immaterial.
    raw["description"] += (f'\nIf the {away} win, the market will resolve to "{away}".'
                           f'\nIf the {home} win, the market will resolve to "{home}".\nThe final score includes overtime.')
    assert evaluate(inputs)["status"] == "eligible"


def test_football_external_projection_must_equal_registered_fixture_model():
    fixture, event, books, _ = scenario("epl")
    model = fills.soccer_models.football_predictions(fixture["info"], as_of=NOW)
    forecast = dict(model, fixture_key=fixture["fixture_key"], revision=fixture["revision"], kickoff=fixture["kickoff"])
    assert evaluate((fixture, event, books, forecast))["status"] == "eligible"
    forecast["models"][0]["probabilities"]["home"] = .99
    assert evaluate((fixture, event, books, forecast))["reasons"] == ["football_forecast_disagrees_with_original_model"]
    del fixture["info"]["model"]
    assert evaluate((fixture, event, books, forecast))["reasons"] == ["independent_team_forecast_missing"]


def test_fractional_share_just_below_one_and_duplicate_wire_member_block_entries():
    fixture, event, books, forecast = inputs = scenario()
    books[-1]["asks"][0]["size"] = "0.999999999999999999"
    assert "less_than_one_share_at_best_ask" in evaluate(inputs)["reasons"]
    gamma, batch = event_envelope(event), batch_envelope(books)
    raw = batch["raw"].replace(b'"asset_id":"301"', b'"asset_id":"401","asset_id":"301"')
    batch.update(raw=raw, sha256=sha256(raw).hexdigest())
    assert fills.evaluate_market(fixture, gamma, batch, forecast, as_of=NOW)["reasons"] == ["duplicate_json_member_in_original"]


def test_college_ratings_cutoff_limits_fill_lifetime(monkeypatch):
    instant = datetime(2026, 12, 5, 4, 59, 50, tzinfo=UTC)
    monkeypatch.setitem(globals(), "NOW", instant)
    monkeypatch.setitem(globals(), "TIP", instant + timedelta(hours=2))
    fixture, event, body, forecast = scenario()
    forecast["college_forecast"]["ratings_through"] = fills.college.season_day(instant) - timedelta(days=3)
    result = evaluate((fixture, event, body, forecast), now=instant)
    assert result["entry"]["valid_until"] == iso(instant + timedelta(seconds=10))
