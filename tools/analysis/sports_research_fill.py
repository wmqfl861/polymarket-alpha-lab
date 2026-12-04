"""Evaluate an executable one-share, zero-CNY research entry from sealed pregame inputs.

The fixture contains sport, league, fixture_key, kickoff, home, away, its original scan
info, and revision when the source has one. The market envelope contains the original
Gamma event under event, plus market_id. Both event and books envelopes contain raw
response bytes, sha256, receipt_raw, receipt_sha256 and received_at. The batch payload
is the complete list returned by one CLOB /books request. An ArchivedResponse can be
used for books with books_receipt_raw supplied in the market envelope.

Football replays the original attached team evidence with football_predictions. A supplied
projection must bind fixture_key, kickoff and any revision and agree with that replay. NCAA uses
the actual college_forecast row, including its independent identity and ratings_through.
Professional basketball reads the signed model documents attached to the original
fixture. The model registry can load its pinned package data. The caller registers all
runtime inputs, supplies the actual decision clock, and enforces uniqueness at insertion.
"""

from datetime import UTC, date, datetime
from decimal import Decimal
from hashlib import sha256
import json
from math import isfinite
import re

from polymarket_alpha_lab.papersim import euro_soccer_markets, fees, fixture_results, gates, sports_paper_pricing
from polymarket_alpha_lab.papersim.adapters import polymarket as pm
from polymarket_alpha_lab.papersim.basketball_scan.prediction_report import basketball_predictions
from polymarket_alpha_lab.papersim.basketball_study import public_data as common
from polymarket_alpha_lab.papersim.basketball_study import research as contracts
from polymarket_alpha_lab.papersim.basketball_study.bbl import PROVIDER as BBL_PROVIDER
from polymarket_alpha_lab.papersim.euro_soccer_store import _NAMESPACE
from polymarket_alpha_lab.papersim.football_evidence import public_data as football
from polymarket_alpha_lab.papersim.football_scan import prediction_report as soccer_models
from polymarket_alpha_lab.papersim.sports_settlement import basketball, college, models

from .handicap_discovery import check_fixture_event
from .handicap_review import BOOK_AGE
from .sports_handicap_quotes import quote
from .sports_research_outcome import terms_digest


# These three thresholds are the existing installed basketball_focus price screen.
COLLEGE_PROBABILITY_STRESS = 0.03
COLLEGE_MAX_MARKET_GAP = 0.15
MIN_WORST_NET_EDGE = 0.02


class EvidenceGap(ValueError):
    pass


def _time(value):
    if isinstance(value, datetime):
        return value.astimezone(UTC) if value.utcoffset() is not None else None
    return common.stamp(value)


def _document(value):
    """Canonicalize native database dates for an evidence digest, preserving numeric types."""
    if isinstance(value, datetime) and _time(value):
        return common.utc_iso(value)
    if type(value) is date:
        return value.isoformat()
    if isinstance(value, dict):
        return {k: _document(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_document(v) for v in value]
    return value


def _unique_members(pairs):
    document = dict(pairs)
    if len(document) != len(pairs):
        raise EvidenceGap("duplicate_json_member_in_original")
    return document


def _source(data, now, *, body_key, receipt_raw=None):
    get = data.get if isinstance(data, dict) else lambda key: getattr(data, key, None)
    raw, digest = get("raw"), get("sha256")
    receipt_raw = get("receipt_raw") if receipt_raw is None else receipt_raw
    if (not isinstance(raw, bytes) or sha256(raw).hexdigest() != digest
            or not isinstance(receipt_raw, bytes) or sha256(receipt_raw).hexdigest() != get("receipt_sha256")):
        raise EvidenceGap("registered_response_or_receipt_digest_mismatch")
    payload, receipt = (json.loads(wire, object_pairs_hook=_unique_members) for wire in (raw, receipt_raw))
    received = _time(get("received_at"))
    request = receipt.get("request")
    requested = _time(receipt.get("requested_at"))
    if (get(body_key) != payload or not received or not requested or not requested <= received <= now
            or _time(receipt.get("received_at")) != received or receipt.get("body_sha256") != digest
            or receipt.get("namespace") != _NAMESPACE or not isinstance(request, dict)
            or receipt.get("request_key") != _NAMESPACE + "/requests/" + common.document_digest(request)):
        raise EvidenceGap("registered_response_or_receipt_binding_invalid")
    return payload, request, received, {"sha256": digest, "receipt_sha256": get("receipt_sha256"),
                                        "received_at": common.utc_iso(received)}


def _bound_forecast(row, fixture):
    return (isinstance(row, dict) and row.get("fixture_key") == fixture["fixture_key"]
            and _time(row.get("kickoff")) == _time(fixture["kickoff"])
            and ("revision" not in fixture or type(row.get("revision")) is int and row["revision"] == fixture["revision"])
            and all(row.get(k, fixture[k]) == fixture[k] for k in ("league", "sport")))


def _fixture(fixture, now):
    keys = ("sport", "league", "fixture_key", "kickoff", "home", "away")
    row = {k: fixture.get(k) for k in keys}
    if "revision" in fixture and fixture["revision"] is not None:
        row["revision"] = fixture["revision"]
        if type(row["revision"]) is not int or row["revision"] < 1:
            raise EvidenceGap("fixture_revision_invalid")
    tip = _time(row["kickoff"])
    if (not all(isinstance(row[k], str) and row[k] for k in keys if k != "kickoff")
            or not tip or not now or row["sport"] not in BOOK_AGE or row["home"] == row["away"]):
        raise EvidenceGap("fixture_identity_invalid")
    info = fixture.get("info", fixture)
    if (now >= tip or info.get("state") != "scheduled" or _time(info.get("kickoff")) != tip
            or any(info.get(k) != row[k] for k in ("league", "home", "away"))
            or info.get("sport", "football") != row["sport"]):
        raise EvidenceGap("fixture_not_current_pregame")
    if info.get("id") and info["id"] != row["fixture_key"]:
        if fixture.get("registered_source_id") != info["id"]:
            raise EvidenceGap("fixture_source_alias_unverified")
        row["source_fixture_id"] = info["id"]
    row["kickoff"] = common.utc_iso(tip)
    return row, info, tip


def _contract(info, event, market_id, event_received):
    event_id, slug = common.numeric_id(event.get("id")), event.get("slug")
    refs = [r for r in common.rows(info.get("events")) if common.numeric_id(r.get("id")) == event_id and r.get("slug") == slug]
    if not refs and event_id and event_id == common.numeric_id(info.get("root_event_id")) and slug == info.get("base_slug"):
        refs = [{"id": event_id, "slug": slug}]
    if len(refs) != 1:
        raise EvidenceGap("fixture_gamma_event_unbound")
    try:
        check_fixture_event(info, refs[0], event)
    except ValueError:
        raise EvidenceGap("fixture_gamma_event_unbound") from None
    matching = [r for r in common.rows(event.get("markets")) if common.numeric_id(r.get("id")) == market_id]
    if not market_id or len(matching) != 1:
        raise EvidenceGap("gamma_market_missing_or_ambiguous")
    raw = matching[0]
    if raw.get("sportsMarketType") != "moneyline":
        raise EvidenceGap("use_registered_handicap_path" if raw.get("sportsMarketType") == "spreads" else
                          "market_kind_outside_winner_registration")
    if (not common._open_market(raw) or raw.get("tradingEligible") is False
            or _time(raw.get("gameStartTime")) != _time(info["kickoff"])
            or any(not (at := _time(doc[key])) or at > event_received for doc in (event, raw)
                   for key in ("createdAt", "updatedAt", "acceptingOrdersTimestamp") if doc.get(key) is not None)):
        raise EvidenceGap("market_not_open_at_evidence_time")
    if sum(m.get("conditionId") == raw.get("conditionId") for m in common.rows(event.get("markets"))) != 1:
        raise EvidenceGap("gamma_market_condition_ambiguous")
    if info.get("sport", "football") == "basketball":
        market = contracts._contract(info, raw, event_id, slug)
        if not market or market.kind != "match_winner":
            rules = raw.get("description")
            if (isinstance(rules, str) and contracts._market_scope(rules) != contracts.EXPLICIT_OT
                    and "will resolve 50-50" in rules.casefold()
                    and not any('will resolve to "' in clause.casefold().replace("“", '"') for clause in rules.splitlines())):
                raise EvidenceGap("normal_winner_and_overtime_terms_missing")
            raise EvidenceGap("basketball_moneyline_contract_unverified")
        if market.scope != contracts.EXPLICIT_OT:
            raise EvidenceGap("overtime_rule_unverified")
    else:
        parsed = football._event_markets(info, event, _time(info["kickoff"]))
        match = [m for m in parsed if m.id == market_id and m.kind == "match_winner"]
        if len(match) != 1:
            raise EvidenceGap("football_moneyline_contract_unverified")
        market = match[0]
        yes = next(op.side for op in market.options if op.outcome.casefold() == "yes")
        team_names = {team["ordering"]: team["name"] for team in event["teams"]}
        base = re.fullmatch(r"[a-z0-9]+-([a-z0-9]+)-([a-z0-9]+)-\d{4}-\d{2}-\d{2}", str(info.get("base_slug")))
        if not base or raw["slug"] != f"{info['base_slug']}-" + {"home": base[1], "away": base[2], "draw": "draw"}[yes]:
            raise EvidenceGap("football_moneyline_team_slug_unverified")
        # The same Gamma description parser used for the European football research archive.
        rules = " ".join((raw.get("description") or "").casefold().split())
        if (not euro_soccer_markets._matches_rules(rules, team_names["home"], team_names["away"], yes)
                or any(rules.count(f'this market will resolve to "{label}"') != 1 for label in ("yes", "no"))):
            raise EvidenceGap("football_90_minute_winner_rules_unverified")
    return market


def _books(batch, request, market, received, now, sport):
    if (request.get("method") != "POST" or request.get("url") != pm.CLOB_BASE_URL + "/books"
            or not isinstance(request.get("body"), list) or not isinstance(batch, list)):
        raise EvidenceGap("same_batch_books_required")
    requested = [x["token_id"] for x in request["body"] if isinstance(x, dict) and set(x) == {"token_id"}]
    token_rows = {r["asset_id"]: r for r in batch if isinstance(r, dict) and isinstance(r.get("asset_id"), str)}
    wanted = {op.token_id for op in market.options}
    if (len(requested) != len(request["body"]) or len(requested) != len(set(requested))
            or len(token_rows) != len(batch) or not set(token_rows) <= set(requested)
            or {t for t, r in token_rows.items() if r.get("market") == market.condition_id} != wanted
            or len(wanted) != 2):
        raise EvidenceGap("paired_book_token_or_condition_mismatch")
    try:
        pair = {t: quote(token_rows[t], t, market.condition_id, received) for t in wanted}
        for token, book in pair.items():
            # Retain decimal shares at the best price so a fraction just below one
            # cannot be rounded to one by the float convenience fields in quote().
            _, exact_depth = sports_paper_pricing.best_ask_details(token_rows[token]["asks"])
            book["best_ask_size"] = format(exact_depth, "f")
    except (KeyError, TypeError, ValueError, pm._MarketRejected):
        raise EvidenceGap("paired_book_unexecutable") from None
    if any(not 0 < book["bid"] < book["ask"] < 1 for book in pair.values()):
        raise EvidenceGap("paired_book_unexecutable")
    oldest = min(_time(book["exchange_time"]) for book in pair.values())
    if not oldest <= received <= now < oldest + BOOK_AGE[sport]:
        raise EvidenceGap("two_sided_book_expired")
    if sport == "football" and (sum(b["bid"] for b in pair.values()) > 1 + gates.GATE_EPSILON
                               or sum(b["ask"] for b in pair.values()) < 1 - gates.GATE_EPSILON):
        raise EvidenceGap("inconsistent_complementary_books")
    return pair, oldest


def _official(row, source, keys):
    ids = [source.get(k) for k in keys]
    if not all(type(v) in (str, int) and str(v).strip() for v in ids) or str(ids[1]) == str(ids[2]):
        raise EvidenceGap("independent_fixture_identity_missing")
    row.update(zip(("official_id", "official_home_id", "official_away_id"), map(str, ids), strict=True))


def _model_row(probabilities, variants, version, digest, observed, expiry):
    if (not isinstance(version, str) or not version or not isinstance(digest, str) or not re.fullmatch("[a-f0-9]{64}", digest)
            or not observed or not expiry):
        raise EvidenceGap("model_evidence_unverified")
    return {"probabilities": probabilities, "variants": variants, "version": version, "sha256": digest,
            "observed": observed, "expiry": expiry}


def _soccer_model(info, fixture, forecast, now):
    if info["league"] not in (soccer_models.COMPETITIONS.keys() | soccer_models.research.COMPETITIONS.keys()):
        raise EvidenceGap("registered_football_model_adapter_unavailable")
    source = soccer_models.football_predictions(info, as_of=now)
    if not source.get("models"):
        raise EvidenceGap("independent_team_forecast_missing")
    if forecast is not None:
        if not _bound_forecast(forecast, fixture):
            raise EvidenceGap("forecast_fixture_revision_mismatch")
        if (forecast.get("basis") == "market_reference" or forecast.get("reconstructed_after_kickoff")
                or forecast.get("models") != source["models"] or forecast.get("model_version") != source.get("model_version")):
            raise EvidenceGap("football_forecast_disagrees_with_original_model")
    selected = [m for m in source["models"] if m.get("model_version") == source.get("model_version")]
    if len(selected) != 1:
        raise EvidenceGap("registered_primary_model_missing")
    model = selected[0]
    _official(fixture, info, ("fixture_id", "fotmob_home_id", "fotmob_away_id"))
    observed = _time(model.get("observed_at"))
    if not observed or not observed <= now < observed + soccer_models.MODEL_AGE:
        raise EvidenceGap("model_expired_or_future")
    probabilities, variants = model.get("probabilities"), model.get("variant_probabilities")
    if not isinstance(variants, dict) or not isinstance(probabilities, dict):
        raise EvidenceGap("football_registered_variants_missing")
    return [_model_row(probabilities, variants, model["model_version"], model.get("sha256"), observed,
                       observed + soccer_models.MODEL_AGE)]


def _basketball_models(info, fixture, forecast, now):
    if info["league"] in college.LEAGUES:
        saved = (forecast or {}).get("college_forecast", forecast)
        if not saved:
            raise EvidenceGap("college_forecast_missing")
        if ((forecast.get("fixture_key") is not None and not _bound_forecast(forecast, fixture))
                or not _bound_forecast(saved, fixture)):
            raise EvidenceGap("forecast_fixture_revision_mismatch")
        # The current DB key can differ from the verified identifier in the raw scan.
        forecast_info = {**info, "id": fixture["fixture_key"]}
        result = basketball_predictions(forecast_info, as_of=now, college_forecast=saved)
        if not result["models"]:
            raise EvidenceGap(result["reason"])
        m = result["models"][0]
        _official(fixture, saved, ("official_id", "home_id", "away_id"))
        probabilities = m["probabilities"]
        stressed = {side: [p, p - COLLEGE_PROBABILITY_STRESS] for side, p in probabilities.items()}
        return [_model_row(probabilities, stressed, m["model_version"], common.document_digest(_document(saved)),
                           _time(m["observed_at"]), _time(m["valid_until"]))]
    official = common.record(info.get("basketball_official"))
    if info["league"] == "nba" and official.get("neutral") is not False:
        raise EvidenceGap("nba_non_neutral_venue_unverified")
    expected_provider = {"nba": "espn:nba", "bkbbl": BBL_PROVIDER, "bkvtb": "vtb",
                         **dict.fromkeys(contracts.models.EURO_CODES, "euroleague")}.get(info["league"])
    if (not expected_provider or official.get("provider") != expected_provider or official.get("state") != "scheduled"
            or _time(official.get("kickoff")) != _time(fixture["kickoff"])):
        raise EvidenceGap("independent_fixture_identity_missing")
    _official(fixture, official, ("id", "home_id", "away_id"))
    versions = (models.NBA_VERSION, models.NBA_RATINGS_VERSION) if info["league"] == "nba" else (models.EURO_VERSION,)
    output = []
    for version in versions:
        m = basketball._verified_model(info, official, now, ratings=version == models.NBA_RATINGS_VERSION)
        if not m or m["model_version"] != version:
            raise EvidenceGap("registered_basketball_model_missing_or_expired")
        if "moneyline" in m and (not isinstance(m["moneyline"], list) or len(m["moneyline"]) != len(m["distributions"])
                or any(type(p) not in (float, int) or not 0 <= p <= 1 for p in m["moneyline"])):
            raise EvidenceGap("registered_basketball_model_invalid")
        sides = {side: models.quote(m, "match_winner", None, side) for side in ("home", "away")}
        if not all(sides.values()):
            raise EvidenceGap("registered_basketball_model_invalid")
        observed = _time(m["observed_at"])
        output.append(_model_row({s: q["model_median"] for s, q in sides.items()},
                                 {s: q["qs_variants"] for s, q in sides.items()},
                                 version, m["sha256"], observed, observed + basketball._MODEL_AGE))
    return output


def _side_models(sources, direction):
    base = direction.removesuffix("_no")
    centres, variants = [], []
    for source in sources:
        p, values = source["probabilities"].get(base), source["variants"].get(base)
        if not isinstance(values, (list, tuple)) or not values or not all(
                type(n) in (int, float) and isfinite(n) and 0 <= n <= 1 for n in (p, *values)):
            raise EvidenceGap("direction_model_variants_unavailable")
        inverted = base != direction
        centres.append(1 - p if inverted else p)
        variants.extend(1 - n if inverted else n for n in values)
    return centres, variants


def evaluate_market(fixture, market, books, forecast, *, as_of):
    """Return eligible positions or machine-readable gaps. The result is JSON serializable."""
    result = {"status": "blocked", "reasons": [], "positions": [], "sides": [], "entry": None, "research_only": True}
    now = _time(as_of)
    try:
        row, info, tip = _fixture(fixture, now)
        result["fixture"] = row
        event, request, event_at, gamma = _source(market, now, body_key="event")
        event_id = common.numeric_id(event.get("id"))
        if not event_id or request != {"method": "GET", "body": None, "url": pm.GAMMA_EVENTS_URL + "/" + event_id}:
            raise EvidenceGap("gamma_event_request_unverified")
        contract = _contract(info, event, common.numeric_id(market.get("market_id")), event_at)
        rate = football._fee_rate(contract.raw)
        if rate is None:
            raise EvidenceGap("fee_schedule_unverified")
        if books is None:
            raise EvidenceGap("same_batch_books_required")
        batch, request, received, batch_ref = _source(books, now, body_key="payload", receipt_raw=market.get("books_receipt_raw"))
        if not event_at <= received:
            raise EvidenceGap("event_acquired_after_quote")
        sport, league = row["sport"], row["league"]
        age = BOOK_AGE[sport]
        pair, quoted_at = _books(batch, request, contract, received, now, sport)
        sources = (_basketball_models if sport == "basketball" else _soccer_model)(info, row, forecast, now)
        expiry = min(tip, quoted_at + age, *(s["expiry"] for s in sources))
        if not now < expiry:
            raise EvidenceGap("entry_expired")
        evidence = {"event_sha256": gamma["sha256"], "event_receipt_sha256": gamma["receipt_sha256"],
                    "batch_sha256": batch_ref["sha256"], "batch_receipt_sha256": batch_ref["receipt_sha256"],
                    "market_received_at": gamma["received_at"], "batch_received_at": batch_ref["received_at"],
                    "models": [{"version": s["version"], "sha256": s["sha256"], "observed_at": common.utc_iso(s["observed"]),
                                "valid_until": common.utc_iso(s["expiry"])} for s in sources],
                    "books": pair, "fee_rate": rate, "news_check": "not_assessed", "news_checked_at": None,
                    "lineup_check": "not_assessed", "lineup_checked_at": None}
        if league in college.LEAGUES:
            evidence["single_model_sensitivity"] = {"downside_probability_shift": COLLEGE_PROBABILITY_STRESS}
        frozen_market = {"market_id": contract.id, "condition_id": contract.condition_id, "kind": "match_winner",
                         "line": None, "event_id": event_id, "event_slug": event["slug"], "market_slug": contract.raw["slug"],
                         "scope": fixture_results.BASKETBALL_TIME if sport == "basketball" else fixture_results.FULL_TIME,
                         "terms_sha256": terms_digest(contract.raw), "options": dict(common._contract_pairs(contract.raw))}
        if sport == "basketball":
            frozen_market["contract_digest"] = contract.terms
        result.update(market=frozen_market, evidence=evidence)
        total_mid = sum((b["bid"] + b["ask"]) / 2 for b in pair.values())
        if sport == "basketball" and not 0.90 <= total_mid <= 1.10:
            raise EvidenceGap("paired_market_probability_unverified")
        for option in contract.options:
            book = pair[option.token_id]
            centres, variants = _side_models(sources, option.side)
            evaluated = sports_paper_pricing.evaluate_candidate(
                {"model_median": centres[-1], "qs_variants": variants}, [(book["ask"], book["ask_size"])],
                news=None, fee_rate=rate)
            if evaluated is None:
                raise EvidenceGap("direction_model_or_quote_invalid")
            failures = [g for g in evaluated.decision.failed if g != "news_concordant"]
            price, fee = evaluated.entry_price, fees.fee_per_share(evaluated.entry_price, rate)
            if Decimal(book["best_ask_size"]) < 1:
                failures.append("less_than_one_share_at_best_ask")
            implied = (book["bid"] + book["ask"]) / (2 * total_mid)
            if league == "nba" or league in college.LEAGUES:
                gap = min(centres) - implied
                if gap <= 0 or (league in college.LEAGUES and gap > COLLEGE_MAX_MARKET_GAP):
                    failures.append("model_market_gap_outside_registered_range")
                if (min(variants) - price - fee + gates.GATE_EPSILON < MIN_WORST_NET_EDGE or
                        min(gates.haircut_edge(p - price - fee, p) for p in centres) < gates.GATES["exec_edge_min"]):
                    failures.append("basketball_worst_net_edge_or_haircut")
            side = {"direction": option.side, "token_id": option.token_id, "model_probability": centres[-1],
                    "market_probability": implied, "variant_spread": evaluated.variant_spread,
                    "adjusted_net_edge": evaluated.exec_edge_haircut, "worst_edge": evaluated.worst_variant_edge,
                    "best_ask": price, "fee_per_share": fee, "reasons": failures}
            result["sides"].append(side)
            if not failures:
                entry = {"price": price, "fee_per_share": fee, "quantity_shares": 1, "amount_cny": 0,
                         "entered_at": common.utc_iso(now), "quoted_at": common.utc_iso(quoted_at),
                         "valid_until": common.utc_iso(expiry)}
                position = {"fixture": row, "market": dict(frozen_market, direction=option.side, token_id=option.token_id,
                                                          outcome=option.outcome), "entry": entry,
                            "evidence": dict(evidence, price_screen=side)}
                result["positions"].append(position)
        if result["positions"]:
            result.update(status="eligible", entry=result["positions"][0]["entry"])
        else:
            result["reasons"] = sorted({r for side in result["sides"] for r in side["reasons"]})
    except EvidenceGap as gap:
        result.update(status="blocked", positions=[], entry=None, reasons=[str(gap)])
    except (KeyError, TypeError, ValueError, AttributeError, ArithmeticError, StopIteration, pm._MarketRejected):
        result.update(status="blocked", positions=[], entry=None, reasons=["invalid_or_incomplete_evidence"])
    return result
