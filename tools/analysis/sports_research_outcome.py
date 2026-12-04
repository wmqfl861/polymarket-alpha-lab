"""Grade one-share sports research entries from retained evidence without making source requests."""

from collections import defaultdict
from datetime import datetime, timedelta
from decimal import Decimal, InvalidOperation
import re
from types import SimpleNamespace

from polymarket_alpha_lab.papersim import fixture_results
from polymarket_alpha_lab.papersim.adapters import polymarket as pm
from polymarket_alpha_lab.papersim.basketball_study import public_data as common
from polymarket_alpha_lab.papersim.basketball_study import research
from polymarket_alpha_lab.papersim.operating_sports_capture import MarketStore
from polymarket_alpha_lab.papersim.sports_settlement import college, forward
from . import handicap_paper_outcome


RULE = {"football": fixture_results.FULL_TIME, "basketball": fixture_results.BASKETBALL_TIME}
PAYOUTS = {"WIN": Decimal(1), "LOSS": Decimal(0), "SPLIT": Decimal("0.5")}


def _time(value):
    if isinstance(value, datetime):
        return value if value.utcoffset() is not None else None
    return common.stamp(value)


def _number(value):
    if isinstance(value, bool) or value is None:
        return None
    try:
        number = Decimal(str(value))
    except (ValueError, InvalidOperation):
        return None
    return number if number.is_finite() else None


def _scope(scope):
    return fixture_results.FULL_TIME if scope == "90_minutes_plus_stoppage" else scope


def terms_digest(raw):
    """Fingerprint fixed Gamma market terms, independent of terminal prices and token order."""
    kickoff = _time(raw.get("gameStartTime"))
    fields = ("id", "conditionId", "slug", "sportsMarketType", "question", "description")
    if not kickoff or not all(isinstance(raw.get(k), str) and raw[k].strip() for k in fields):
        raise ValueError("incomplete Gamma contract terms")
    document = {k: raw[k] for k in (*fields, "resolutionSource", "line") if k in raw}
    document["gameStartTime"] = common.utc_iso(kickoff)
    document["pairs"] = sorted(common._contract_pairs(raw))
    return common.document_digest(document)


def _valid_position(position, now):
    position = common.record(position)
    fixture, market, entry = (common.record(position.get(k)) for k in ("fixture", "market", "entry"))
    sport, kind, side = fixture.get("sport"), market.get("kind"), market.get("direction")
    if (sport not in ("football", "basketball")
            or not all(isinstance(fixture.get(k), str) and fixture[k] for k in ("league", "fixture_key", "home", "away"))
            or fixture["home"] == fixture["away"] or not common.numeric_id(market.get("market_id"))
            or not common.numeric_id(market.get("token_id"))
            or not isinstance(market.get("condition_id"), str)
            or not research.CONDITION_ID.fullmatch(market["condition_id"])):
        return "entry_identity_unverified"
    revision = fixture.get("revision")
    if revision is not None and (type(revision) is not int or revision < 1):
        return "entry_fixture_revision_unverified"
    if _scope(market.get("scope")) != RULE[sport]:
        return "settlement_scope_unverified"
    line = _number(market.get("line"))
    if kind == "match_winner":
        sides = {"home", "away"} if sport == "basketball" else {
            "home", "draw", "away", "home_no", "draw_no", "away_no",
        }
        if not isinstance(side, str) or side not in sides or market.get("line") is not None:
            return "winner_direction_unverified"
    elif kind == "total":
        if side not in ("over", "under") or line is None or line <= 0 or line % 1 != Decimal("0.5"):
            return "total_direction_or_line_unverified"
    elif kind == "spread":
        handicap = _number(market.get("handicap"))
        if (side not in ("home", "away") or line is None or handicap is None or abs(handicap) != abs(line)
                or abs(handicap) % 1 != Decimal("0.5")):
            return "signed_spread_unverified"
    else:
        return "market_rule_unverified"
    tip = _time(fixture.get("kickoff"))
    quote, entered, expiry = (_time(entry.get(k)) for k in ("quoted_at", "entered_at", "valid_until"))
    if (None in (tip, quote, entered, expiry) or not quote <= entered < expiry
            or entered >= tip or entered > now):
        return "pregame_entry_clock_unverified"
    price, fee = (_number(entry.get(k)) for k in ("price", "fee_per_share"))
    if (price is None or not 0 < price < 1 or fee is None or not 0 <= fee < 1
            or _number(entry.get("quantity_shares")) != 1 or _number(entry.get("amount_cny")) != 0):
        return "one_share_entry_or_cost_unverified"
    return None


def _fixture_matches(fixture, proof):
    revision = fixture.get("revision")
    return (all(proof.get(k) == fixture[k] for k in ("fixture_key", "league", "sport"))
            and type(proof.get("revision")) is int
            and (proof["revision"] == revision if revision is not None else proof["revision"] == 1)
            and _time(proof.get("kickoff")) == _time(fixture["kickoff"]))


def _score(position, official, now):
    if not official or not _fixture_matches(position["fixture"], official):
        return None, "independent_result_pending"
    if official.get("state") == "conflict":
        return None, "independent_results_conflict"
    if official.get("verified") is not True:
        return None, "independent_result_unverified"
    fixture, market = position["fixture"], position["market"]
    seen, tip = _time(official.get("observed_at")), _time(fixture["kickoff"])
    ids = (("official_id", "official_id"), ("official_home_id", "home_id"), ("official_away_id", "away_id"))
    primary = official
    if (official.get("basis") == "espn_research_final" and official.get("source") == "sealed_espn_scoreboard_and_summary"):
        primary = common.record(official.get("operating_fixture_ids")) or official
    if (not seen or seen > now or not official.get("official_id")
            or not official.get("home_id") or not official.get("away_id")
            or official["home_id"] == official["away_id"]
            or any(fixture.get(k) is not None and fixture[k] != primary.get(v) for k, v in ids)
            or any(official.get(k) and (not _time(official[k]) or _time(official[k]) > now)
                   for k in ("recorded_at", "final_observed_at"))):
        return None, "independent_result_identity_or_clock_unverified"
    if official.get("state") in ("cancelled", "postponed"):
        return None, "independent_" + official["state"]
    if (official.get("state") != "final" or seen <= tip or official.get("result_scope") != RULE[fixture["sport"]]):
        return None, "independent_final_or_scope_pending"
    home, away = official.get("home_score"), official.get("away_score")
    if (type(home) is not int or type(away) is not int or min(home, away) < 0
            or fixture["sport"] == "basketball" and (home == away or min(home, away) == 0)):
        return None, "independent_score_invalid"
    side = market["direction"]
    if market["kind"] == "match_winner":
        result = "home" if home > away else "away" if away > home else "draw"
        won = result != side[:-3] if side.endswith("_no") else result == side
    elif market["kind"] == "total":
        won = home + away > _number(market["line"]) if side == "over" else home + away < _number(market["line"])
    else:
        margin = home - away if side == "home" else away - home
        won = margin + _number(market["handicap"]) > 0
    return "WIN" if won else "LOSS", None


def _terminal_status(position, proof, now):
    fixture, market, entry = (position[k] for k in ("fixture", "market", "entry"))
    if not _fixture_matches(fixture, proof):
        return None
    if ((proof.get("source") == "football_forward_result" and fixture["sport"] != "football")
            or (proof.get("source") in ("basketball_forward_result", "college_basketball_forecast.market_terminal")
                and fixture["sport"] != "basketball")):
        return None
    if (proof.get("source") not in ("football_forward_result", "basketball_forward_result",
                                    "college_basketball_forecast.market_terminal", "retained_gamma_event")
            or any(proof.get(k) != market[k] for k in ("market_id", "condition_id", "token_id", "kind", "direction"))
            or _scope(proof.get("scope")) != _scope(market["scope"])
            or _number(proof.get("line")) != _number(market.get("line"))
            or market.get("outcome") and proof.get("outcome") != market["outcome"]
            or any(market.get(k) and proof.get(k) and market[k] != proof[k] for k in (
                "event_id", "event_slug", "market_slug", "terms_sha256", "contract_digest"))):
        return None
    closed, seen = _time(proof.get("resolved_at")), _time(proof.get("observed_at"))
    if not closed or not seen or not _time(entry["entered_at"]) < closed <= seen <= now:
        return None
    options = market.get("options")
    tokens, labels = proof.get("token_order"), proof.get("outcome_order")
    if options is not None:
        if (not isinstance(options, dict) or len(options) != 2
                or not all(isinstance(label, str) and isinstance(token, str) and common.numeric_id(token)
                           for label, token in options.items()) or len(set(options.values())) != 2
                or options.get(market.get("outcome")) != market["token_id"]
                or not isinstance(tokens, list) or not all(isinstance(token, str) for token in tokens)
                or sorted(tokens) != sorted(options.values())):
            return None
        if labels is not None and (not isinstance(labels, list) or len(labels) != 2
                                   or any(not isinstance(label, str) or options.get(label) != token
                                          for label, token in zip(labels, tokens))):
            return None
    if (proof.get("source") == "football_forward_result" and
            (proof.get("state"), proof.get("source_status")) != ("void", "resolved_50_50")):
        return None
    prices = proof.get("payouts")
    if (not isinstance(tokens, list) or not isinstance(prices, list) or len(tokens) != 2 or len(prices) != 2
            or not all(isinstance(token, str) and common.numeric_id(token) for token in tokens)
            or len(set(tokens)) != 2 or market["token_id"] not in tokens):
        return None
    values = [_number(p) for p in prices]
    if values == [Decimal("0.5"), Decimal("0.5")]:
        return "SPLIT"
    if values not in ([0, 1], [1, 0]) or closed <= _time(fixture["kickoff"]):
        return None
    return "WIN" if values[tokens.index(market["token_id"])] == 1 else "LOSS"


def grade(position, *, official=None, terminal=None, as_of):
    """Grade normalized, fixture-bound evidence. Use settle_positions to load retained database proof."""
    now = _time(as_of)
    if now is None:
        raise ValueError("as_of must be timezone-aware")
    base = {"status": "PENDING", "reason": None, "score_outcome": None, "won": None, "payout_per_share": None,
            "net_pnl_per_share": None, "amount_cny": 0, "as_of": common.utc_iso(now)}
    reason = _valid_position(position, now)
    if reason:
        return base | {"reason": reason}
    expected, issue = _score(position, official, now)
    base["score_outcome"] = expected
    if official:
        base["independent_result"] = official
    if issue == "independent_results_conflict":
        return base | {"reason": issue}
    if not terminal:
        return base | {"reason": "exact_contract_result_pending" if expected else issue}
    status = _terminal_status(position, terminal, now)
    if not status:
        return base | {"reason": "contract_result_identity_rule_or_clock_unverified"}
    base["contract_result"] = terminal
    if status == "SPLIT":
        if expected:
            return base | {"reason": "independent_score_and_contract_disagree"}
        if (issue not in ("independent_cancelled", "independent_postponed") or not _allows_split(
                terminal.get("description"), official, _time(terminal["resolved_at"]), position["market"]["kind"])):
            return base | {"reason": "split_contract_and_independent_state_unverified"}
    elif expected != status:
        return base | {"reason": "independent_score_and_contract_disagree" if expected else issue}
    elif ("home_score" in terminal and
          (official.get("home_score"), official.get("away_score")) != (terminal["home_score"], terminal.get("away_score"))):
        return base | {"reason": "independent_score_and_contract_disagree"}
    entry = position["entry"]
    paid = PAYOUTS[status]
    return base | {"status": status, "reason": None, "won": None if status == "SPLIT" else status == "WIN",
                   "payout_per_share": float(paid),
                   "net_pnl_per_share": float(paid - _number(entry["price"]) - _number(entry["fee_per_share"]))}


def _binding(row):
    return {"fixture_key": row["id"], "revision": row["revision"], "kickoff": common.utc_iso(row["kickoff"]),
            "sport": row["info"].get("sport", "football"), "league": row["info"]["league"]}


def _football_proofs(connection, fixtures, markets, now):
    if not fixtures:
        return
    for row in connection.execute("""
        SELECT r.fixture_key, r.fixture_revision, r.kickoff, c.league, c.fixture_id, c.team_ids,
               c.provider_league_id, c.market_id, c.condition_id, c.token_id, c.market_kind, c.side, c.line,
               c.rule, c.outcome, c.evidence AS contract, r.observed_at, r.state, r.won, r.source_url,
               r.evidence, r.home_goals, r.away_goals
        FROM football_notify.football_forward_result r JOIN football_notify.football_forward_contract c
             USING (fixture_key, fixture_revision, kickoff, market_id, outcome)
        WHERE r.fixture_key=ANY(%s) AND r.market_id=ANY(%s) AND r.observed_at<=%s
          AND r.state='void' AND r.won IS NULL AND r.evidence->>'source_status'='resolved_50_50'
          AND c.rule=%s AND r.evidence->>'rule'=c.rule AND r.evidence->>'token_id'=c.token_id
          AND r.evidence->>'condition_id'=c.condition_id AND r.evidence->>'fixture_id'=c.fixture_id
          AND r.evidence->'team_ids'=to_jsonb(c.team_ids) AND c.evidence->>'regulation_verified'='true'
    """, (list(fixtures), list(markets), now, fixture_results.FULL_TIME)):
        fixture = fixtures[row["fixture_key"]]
        info = fixture["info"]
        if (row["kickoff"] != fixture["kickoff"] or row["fixture_revision"] != fixture["revision"]
                or row["league"] != info.get("league") or row["fixture_id"] != info.get("fixture_id")
                or row["provider_league_id"] != info.get("fotmob_league_id")
                or row["team_ids"] != [info.get("fotmob_home_id"), info.get("fotmob_away_id")]):
            continue
        contract, evidence = row["contract"], row["evidence"]
        pairs = contract.get("pairs")
        if (not isinstance(pairs, list) or len(pairs) != 2
                or not all(isinstance(pair, list) and len(pair) == 2 for pair in pairs)
                or [row["outcome"], row["token_id"]] not in pairs):
            continue
        source = row["source_url"]
        proof = _binding(fixture) | {
            "market_id": row["market_id"], "condition_id": row["condition_id"], "token_id": row["token_id"],
            "kind": row["market_kind"], "scope": row["rule"], "line": row["line"], "direction": row["side"],
            "outcome": row["outcome"], "state": row["state"], "source": "football_forward_result",
            "source_url": source, "resolved_at": common.utc_iso(row["observed_at"]),
            "observed_at": common.utc_iso(row["observed_at"]), "token_order": [pair[1] for pair in pairs],
            "outcome_order": [pair[0] for pair in pairs],
            "market_slug": contract.get("market_slug"), "event_slug": contract.get("event_slug"),
        }
        if source == f"{pm.GAMMA_BASE_URL}/markets/{row['market_id']}":
            # Ordinary FT/won rows derive only from the score. This status specifically seals both Gamma payouts.
            yield proof | {"payouts": [0.5, 0.5], "source_status": evidence["source_status"],
                           "description": contract.get("description")}


def _basketball_cancelled(fixture, saved, game, checked):
    saved, game = common.record(saved), common.record(game)
    before, after = _time(saved.get("schedule_observed_at")), _time(game.get("schedule_observed_at"))
    if (game.get("state") not in ("cancelled", "postponed") or saved.get("state") != "scheduled"
            or not before or not after or not checked or not before < fixture["kickoff"] or not before < after <= checked
            or _time(game.get("kickoff")) != fixture["kickoff"] or _time(saved.get("kickoff")) != fixture["kickoff"]
            or not game.get("schedule_source") or game.get("provider") != fixture_results.PROFESSIONAL_PROVIDERS.get(fixture["info"]["league"])
            or any(not saved.get(k) or saved[k] != game.get(k) for k in ("provider", "id", "home_id", "away_id"))
            or type(saved.get("neutral")) is not bool or game.get("neutral") is not saved["neutral"]):
        return None
    return _binding(fixture) | {"state": game["state"], "verified": True, "official_id": game["id"],
                                "home_id": game["home_id"], "away_id": game["away_id"], "source": game["schedule_source"],
                                "observed_at": common.utc_iso(after), "recorded_at": common.utc_iso(checked)}


def _basketball_proofs(connection, fixtures, markets, now):
    if not fixtures:
        return
    for row in connection.execute("""
        SELECT r.fixture_key, r.fixture_revision, s.kickoff, r.market_id, r.token_id, r.league, r.observed_at,
               r.contract_digest, r.result, r.evidence, item AS signal
        FROM football_notify.basketball_forward_result r JOIN football_notify.basketball_forward_snapshot s
          USING (study_key, sample_id, fixture_key, fixture_revision, league)
        CROSS JOIN LATERAL jsonb_array_elements(s.observations) item
        WHERE r.study_key=%s AND r.fixture_key=ANY(%s) AND r.market_id=ANY(%s) AND r.observed_at<=%s
          AND item->>'market_id'=r.market_id AND item->>'token_id'=r.token_id
          AND item->>'contract_digest'=r.contract_digest AND item->>'direct_contract_verified'='true'
    """, (forward.STUDY, list(fixtures), list(markets), now)):
        fixture = fixtures[row["fixture_key"]]
        signal, evidence = row["signal"], row["evidence"]
        if (fixture["revision"] != row["fixture_revision"] or fixture["kickoff"] != row["kickoff"]
                or fixture["info"]["league"] != row["league"] or _time(evidence.get("entry_market_kickoff")) != row["kickoff"]
                or row["contract_digest"] != evidence.get("contract_digest")
                or evidence.get("selected_token") != row["token_id"] or evidence.get("market_id") != row["market_id"]
                or evidence.get("condition_id") != signal.get("condition_id")
                or evidence.get("selected_payout") != {"win": 1, "loss": 0, "split": 0.5}.get(row["result"])
                or evidence.get("source_url") != f"{pm.GAMMA_BASE_URL}/markets/{row['market_id']}"
                or _time(evidence.get("market_closed_at")) != row["observed_at"]):
            continue
        status = _basketball_cancelled(fixture, signal.get("independent_fixture"), evidence.get("official_fixture"),
                                       _time(evidence.get("verified_at")))
        yield _binding(fixture) | {
            "market_id": row["market_id"], "condition_id": evidence["condition_id"], "token_id": row["token_id"],
            "kind": evidence.get("market_kind"), "scope": evidence.get("settlement_scope"), "line": evidence.get("line"),
            "direction": signal.get("side"), "outcome": signal.get("outcome"), "event_id": signal.get("event_id"),
            "contract_digest": row["contract_digest"], "source": "basketball_forward_result",
            "source_url": evidence["source_url"], "observed_at": evidence.get("verified_at"),
            "resolved_at": evidence["market_closed_at"], "payouts": evidence.get("gamma_terminal_prices"),
            "token_order": evidence.get("token_order"), "outcome_order": evidence.get("outcome_order"),
            "_independent_status": status,
        }


def _college_proofs(connection, fixtures, markets, now):
    if not fixtures:
        return
    for row in connection.execute("""
        SELECT fixture_key, revision, league, kickoff, observed_at, official_id, home_id, away_id, neutral, market, result
        FROM football_notify.college_basketball_forecast
        WHERE model_version=%s AND fixture_key=ANY(%s) AND kickoff<%s
          AND result#>>'{market_terminal,market_id}'=ANY(%s)
    """, (college.VERSION, list(fixtures), now, list(markets))):
        fixture = fixtures[row["fixture_key"]]
        frozen, result = common.record(row["market"]), common.record(row["result"])
        settled = common.record(result.get("market_terminal"))
        if (fixture["revision"] != row["revision"] or fixture["kickoff"] != row["kickoff"]
                or fixture["info"]["league"] != row["league"] or settled.get("state") not in ("verified", "void")
                or settled.get("source") != f"{pm.GAMMA_BASE_URL}/markets/slug/{settled.get('event_slug')}"):
            continue
        contract = common.record(frozen.get("contract"))
        status = None
        seen = _time(result.get("observed_at"))
        if (result.get("state") in ("cancelled", "postponed") and seen and row["observed_at"] < seen <= now
                and row["observed_at"] < row["kickoff"] and result.get("id") == row["official_id"]
                and all(result.get(k) == row[k] for k in ("home_id", "away_id"))
                and result.get("provider_home_id") in ((row["home_id"], row["away_id"]) if row["neutral"] else (row["home_id"],))
                and str(result.get("source", "")).startswith(fixture_results.ESPN_BASKETBALL +
                    college.LEAGUES[row["league"]][0] + "-college-basketball/scoreboard?")):
            status = _binding(fixture) | {"state": result["state"], "verified": True, "official_id": row["official_id"],
                                          "home_id": row["home_id"], "away_id": row["away_id"],
                                          "source": result["source"], "observed_at": common.utc_iso(seen)}
        for direction, signal in common.record(frozen.get("sides")).items():
            if (direction not in ("home", "away") or signal.get("side") != direction
                    or any(signal.get(k) != settled.get(k) for k in (
                        "market_id", "condition_id", "contract_digest", "market_kind", "line",
                        "settlement_scope", "event_id", "event_slug"))):
                continue
            yield _binding(fixture) | {
                "market_id": settled["market_id"], "condition_id": settled["condition_id"], "token_id": signal.get("token_id"),
                "kind": settled["market_kind"], "scope": settled["settlement_scope"], "line": settled.get("line"),
                "direction": direction, "outcome": signal.get("outcome"), "event_id": settled["event_id"],
                "contract_digest": settled["contract_digest"], "source": "college_basketball_forecast.market_terminal",
                "source_url": settled["source"], "observed_at": settled.get("observed_at"),
                "resolved_at": settled.get("closed_at"), "token_order": settled.get("token_order"),
                "outcome_order": settled.get("outcome_order"), "payouts": settled.get("payouts"),
                "description": contract.get("description"), "_independent_status": status,
            }


def _allows_split(description, official, resolved, kind):
    if not isinstance(description, str) or not official:
        return False
    if (official.get("league") in ("nba", "cbb", "cwbb")
            and official.get("raw_status") not in ("STATUS_CANCELED", "STATUS_CANCELLED", "STATUS_POSTPONED")):
        # ESPN's general fixture parser groups abandonment with cancellation, and suspension with postponement.
        return False
    if official.get("state") == "cancelled":
        if ((kind == "spread" or official.get("league") in ("nba", "cbb", "cwbb"))
                and official.get("cancelled_before_play") is not True):
            return False
        return bool(re.search(r"If the game is cancel(?:l)?ed(?:, [^.\n]*?)?, this market will resolve 50-50\.",
                              description, re.I))
    if official.get("state") == "postponed" and resolved:
        seen = _time(official.get("observed_at"))
        if official.get("postponed_before_play") is not True or not seen:
            return False
        for clause in description.splitlines():
            for sentence in re.split(r"(?<=[.!?])\s+", clause):
                deadline = research._no_result_deadline(sentence)
                if deadline and min(resolved, seen) >= deadline and re.search(
                        r"does not start by [^.]*?will resolve 50-50\.", sentence, re.I):
                    return True
    return False


def _entry_description(originals, position):
    market = position["market"]
    evidence = common.record(position.get("evidence"))
    event_id = common.numeric_id(market.get("event_id"))
    required = ("event_sha256", "event_receipt_sha256", "market_received_at")
    if not originals or not event_id or not all(evidence.get(k) for k in required) or not market.get("terms_sha256"):
        return None
    ref = {"sha256": evidence["event_sha256"], "receipt_sha256": evidence["event_receipt_sha256"],
           "received_at": evidence["market_received_at"]}
    receipt, event = originals.response(ref)
    at = _time(receipt.get("received_at"))
    if (not at or at > _time(position["entry"]["entered_at"]) or not isinstance(event, dict)
            or receipt.get("request") != MarketStore.validate_request(f"{pm.GAMMA_EVENTS_URL}/{event_id}", None)
            or event.get("id") != event_id or _time(event.get("startTime")) != _time(position["fixture"]["kickoff"])):
        return None
    markets = [m for m in common.rows(event.get("markets")) if m.get("id") == market["market_id"]]
    if len(markets) == 1 and terms_digest(markets[0]) == market["terms_sha256"]:
        return markets[0]["description"]
    return None


def _espn_special(originals, position, row, now, cache):
    """Recover the exact upstream status of canceled/postponed college or NBA games from ordinary receipts."""
    frozen = position["fixture"]
    league = frozen["league"]
    provider_id = common.numeric_id(frozen.get("official_id"))
    if not originals or league not in ("nba", "cbb", "cwbb") or not provider_id:
        return
    slug = "nba" if league == "nba" else college.LEAGUES[league][0] + "-college-basketball"
    base = fixture_results.ESPN_BASKETBALL + slug
    if league == "nba":
        urls = (f"{base}/summary?event={provider_id}",)
    else:
        day = college.season_day(row["kickoff"])
        urls = [f"{base}/scoreboard?dates={d:%Y%m%d}&limit=1000&groups=50" for d in (day, day - timedelta(days=1))]
    start = _time(position["entry"]["entered_at"])
    for url in urls:
        request = MarketStore.validate_request(url, None)
        key = ("espn", url, start)
        if key not in cache:
            cache[key] = originals.by_request(request, start, now + timedelta(microseconds=1))
        for ref, receipt in cache[key]:
            checked, payload = originals.response(ref)
            seen = _time(checked.get("received_at"))
            if checked != receipt or checked.get("request") != request or not seen or not start < seen <= now:
                continue
            events = [common.record(payload).get("header")] if league == "nba" else common.rows(common.record(payload).get("events"))
            matches = [e for e in events if common.record(e).get("id") == provider_id]
            if len(matches) != 1:
                continue
            event = matches[0]
            game = research._espn_fixture(event, "espn:" + slug, summary=league == "nba")
            if (not game or _time(game["kickoff"]) != row["kickoff"] or
                    (game["home_id"], game["away_id"]) != (frozen.get("official_home_id"), frozen.get("official_away_id"))):
                continue
            comp, = event["competitions"]
            state = common.record(comp.get("status"))
            code = common.record(state.get("type")).get("name")
            status = None
            if code in ("STATUS_CANCELED", "STATUS_CANCELLED") and handicap_paper_outcome._nba_cancelled_before_play(
                    payload if league == "nba" else dict(event, header=event)):
                status = {"state": "cancelled", "cancelled_before_play": True}
            elif (code == "STATUS_POSTPONED" and type(state.get("period")) is int and state["period"] == 0
                  and not any(payload.get(k) or event.get(k) or comp.get(k) for k in ("plays", "scoringPlays", "keyEvents"))
                  and all(team.get("linescores") in (None, []) and team.get("score") in (None, "0", 0)
                          and not isinstance(team.get("score"), bool) and not team.get("winner")
                          for team in comp["competitors"])):
                status = {"state": "postponed", "postponed_before_play": True}
            if status:
                yield _binding(row) | status | {"verified": True, "official_id": provider_id, "home_id": game["home_id"],
                    "away_id": game["away_id"], "observed_at": common.utc_iso(seen), "source": url, "raw_status": code,
                    "body_sha256": ref["sha256"], "receipt_sha256": ref["receipt_sha256"]}


def _retained_detail(originals, position, row, now, cache):
    """Reuse the existing independent full-time parsers on retained FotMob and professional basketball originals."""
    if not originals:
        return
    info, frozen = row["info"], position["fixture"]
    if frozen["sport"] == "football":
        ids = [info.get(k) for k in ("fixture_id", "fotmob_home_id", "fotmob_away_id")]
        if not all(common.numeric_id(v) for v in ids):
            return
    else:
        if frozen["league"] not in fixture_results.PROFESSIONAL_PROVIDERS:
            return
        official = common.record(info.get("basketball_official"))
        ids = [official.get(k) for k in ("id", "home_id", "away_id")]
        if not all(ids) or not official.get("provider"):
            return
    start = _time(position["entry"]["entered_at"])
    for url in handicap_paper_outcome._official_urls(info):
        request = MarketStore.validate_request(url, None)
        key = ("detail", url, start)
        if key not in cache:
            cache[key] = originals.by_request(request, start, now + timedelta(microseconds=1))
        for ref, receipt in cache[key]:
            if request.get("response_media_type") == "text/html":
                checked = originals.receipt(ref)
                payload = handicap_paper_outcome.bbl_calendar._page(SimpleNamespace(raw=originals.raw(ref["sha256"])))
            else:
                checked, payload = originals.response(ref)
            seen = _time(checked.get("received_at"))
            if checked != receipt or checked.get("request") != request or not seen or not start < seen <= now:
                continue
            result = handicap_paper_outcome._official_result(info, payload, seen, url)
            if result:
                proof = _binding(row) | result | {"verified": True, "result_scope": RULE[frozen["sport"]],
                    "official_id": ids[0], "home_id": ids[1], "away_id": ids[2], "observed_at": common.utc_iso(seen),
                    "source": url, "body_sha256": ref["sha256"], "receipt_sha256": ref["receipt_sha256"]}
                if result["state"] == "cancelled":
                    proof["cancelled_before_play"] = True
                    if frozen["league"] == "nba":
                        proof["raw_status"] = payload["header"]["competitions"][0]["status"]["type"]["name"]
                yield proof


def _archive_proofs(originals, position, fixture, now, cache):
    market = position["market"]
    event_id = common.numeric_id(market.get("event_id"))
    if not originals or not event_id or not market.get("terms_sha256") or not market.get("outcome"):
        return
    start = _time(position["entry"]["entered_at"])
    request = MarketStore.validate_request(f"{pm.GAMMA_EVENTS_URL}/{event_id}", None)
    if event_id not in cache:
        # The archive uses an exclusive end; receipts timestamped exactly at the cutoff are visible.
        cache[event_id] = originals.by_request(request, cache.get(("start", event_id), start),
                                               now + timedelta(microseconds=1))
    for ref, receipt in cache[event_id]:
        if receipt.get("request") != request:
            continue
        checked, event = originals.response(ref)
        seen = _time(checked.get("received_at"))
        if (not isinstance(event, dict) or checked != receipt or not seen or not start < seen <= now or event.get("id") != event_id
                or _time(event.get("startTime")) != fixture["kickoff"]
                or market.get("event_slug") and event.get("slug") != market["event_slug"]):
            continue
        matches = [raw for raw in common.rows(event.get("markets")) if raw.get("id") == market["market_id"]]
        if len(matches) != 1:
            continue
        raw = matches[0]
        try:
            if (raw.get("conditionId") != market["condition_id"] or terms_digest(raw) != market["terms_sha256"]
                    or (market["outcome"], market["token_id"]) not in common._contract_pairs(raw)):
                continue
            terminal = research._terminal(raw, seen)
        except (ValueError, KeyError, TypeError):
            continue
        if terminal:
            payouts, closed = terminal
            yield _binding(fixture) | {
                **{k: market[k] for k in ("market_id", "condition_id", "token_id", "kind", "direction", "scope", "outcome")},
                "line": market.get("line"), "event_id": event_id, "terms_sha256": market["terms_sha256"],
                "source": "retained_gamma_event", "source_url": request["url"], "payouts": payouts,
                "token_order": [p[1] for p in common._contract_pairs(raw)],
                "outcome_order": [p[0] for p in common._contract_pairs(raw)], "description": raw["description"],
                "resolved_at": common.utc_iso(closed), "observed_at": common.utc_iso(seen),
                "body_sha256": ref["sha256"], "receipt_sha256": ref["receipt_sha256"],
            }


def _fixture_rows(connection, ids, now):
    rows = connection.execute("""
        SELECT f.id, f.revision, f.kickoff, f.info, f.first_seen, f.last_seen,
               alias.source_id AS registered_source_id
          FROM football_notify.fixture f
          LEFT JOIN football_notify.fixture_alias alias ON alias.fixture_key=f.id AND alias.source_id=f.info->>'id'
         WHERE f.id=ANY(%s) AND f.first_seen<=%s AND f.last_seen<=%s
    """, (list(ids), now, now))
    result = {}
    for row in rows:
        info = row["info"]
        if info.get("id") != row["id"]:
            if not info.get("id") or info["id"] != row["registered_source_id"]:
                continue
            # Source and stable operating-register IDs are linked by this exact alias row.
            info = dict(info, id=row["id"])
        if _time(info.get("kickoff")) == row["kickoff"]:
            result[row["id"]] = dict(row, info=info)
    return result


def _registered_fixture(position, row):
    frozen = position["fixture"]
    return (row is not None and _fixture_matches(frozen, _binding(row))
            and row["info"].get("home") == frozen["home"] and row["info"].get("away") == frozen["away"])


def _visible_scores(connection, matched, now):
    scores = fixture_results.retained_results(connection, list(matched.values()), now)
    professional = {k for k, s in scores.items() if s.get("basis") == "basketball_forward_final"}
    if professional:
        # The upstream result row has the exchange close time. Its public-source read can happen later.
        visible = {}
        for r in connection.execute("""
            SELECT fixture_key, fixture_revision, evidence->'official_fixture' AS game,
                   evidence->>'verified_at' AS verified_at FROM football_notify.basketball_forward_result
            WHERE fixture_key=ANY(%s) AND observed_at<=%s
        """, ([k[0] for k in professional], now)):
            key = (r["fixture_key"], r["fixture_revision"])
            if key not in professional:
                continue
            game, score = common.record(r["game"]), scores[key]
            seen, filed = _time(game.get("schedule_observed_at")), _time(r["verified_at"])
            if (not seen or not filed or not matched[key[0]]["kickoff"] < seen <= filed <= now
                    or game.get("state") != "final" or _time(game.get("kickoff")) != matched[key[0]]["kickoff"]
                    or any(game.get(a) != score[b] for a, b in (
                        ("id", "official_id"), ("home_id", "home_id"), ("away_id", "away_id"),
                        ("home_score", "home_score"), ("away_score", "away_score")))):
                continue
            if key not in visible or filed < _time(visible[key]["recorded_at"]):
                visible[key] = score | {"observed_at": common.utc_iso(seen), "recorded_at": common.utc_iso(filed)}
        for key in professional:
            scores.pop(key)
        scores.update(visible)
    for key, score in scores.items():
        if score.get("basis") == "espn_research_final" and score.get("source") == "sealed_espn_scoreboard_and_summary":
            # ESPN and FotMob number the same match differently. retained_results checked the ESPN
            # pregame and final on this exact operating revision. Keep both systems' identifiers.
            info = matched[key[0]]["info"]
            score["operating_fixture_ids"] = {"official_id": info.get("fixture_id"),
                                              "home_id": info.get("fotmob_home_id"), "away_id": info.get("fotmob_away_id")}
    return scores


def _combine_official(fixture, existing, derived):
    if not derived:
        return existing
    if not existing or existing.get("verified") is not True and existing.get("state") != "conflict":
        return derived
    if existing.get("state") != derived.get("state") or (existing.get("state") == "final" and
            (existing.get("home_score"), existing.get("away_score")) != (derived.get("home_score"), derived.get("away_score"))):
        return _binding(fixture) | {"state": "conflict", "verified": False,
                                    "sources": [existing.get("source"), derived.get("source")]}
    if derived.get("cancelled_before_play") or derived.get("postponed_before_play"):
        return derived
    return existing


def settle_positions(connection, positions, *, as_of, originals=None):
    """Read existing result rows and optional study Originals. Results preserve input order.

    Pass a read-only operating connection with mapping rows. The optional Originals object wraps
    a read-only managed study connection. Neither connection is used to fetch or write evidence.
    """
    now = _time(as_of)
    if not now:
        raise ValueError("as_of must be timezone-aware")
    positions = list(positions)
    results = [grade(position, as_of=now) for position in positions]
    due = [(i, p) for i, p in enumerate(positions)
           if results[i]["reason"] == "independent_result_pending" and _time(p["fixture"]["kickoff"]) <= now]
    if not due:
        return results
    rows = _fixture_rows(connection, {p["fixture"]["fixture_key"] for _, p in due}, now)
    active = []
    for index, position in due:
        row = rows.get(position["fixture"]["fixture_key"])
        if _registered_fixture(position, row):
            active.append((index, position, row))
        else:
            results[index]["reason"] = "frozen_fixture_revision_or_teams_unverified"
    if not active:
        return results
    matched = {row["id"]: row for _, _, row in active}
    scores = _visible_scores(connection, matched, now)
    markets = {p["market"]["market_id"] for _, p, _ in active}
    football = {k: r for k, r in matched.items() if r["info"].get("sport", "football") == "football"}
    college_rows = {k: r for k, r in matched.items() if r["info"].get("league") in college.LEAGUES}
    professional = {k: r for k, r in matched.items() if k not in football and k not in college_rows}
    by_token = defaultdict(list)
    for reader, group in ((_football_proofs, football), (_basketball_proofs, professional), (_college_proofs, college_rows)):
        for proof in reader(connection, group, markets, now):
            by_token[proof["fixture_key"], proof["market_id"], proof["token_id"]].append(proof)
    cache = {}
    for _, position, _ in active:
        event_id = common.numeric_id(position["market"].get("event_id"))
        entered = _time(position["entry"]["entered_at"])
        cache["start", event_id] = min(entered, cache.get(("start", event_id), entered))
    for index, position, row in active:
        market = position["market"]
        score = scores.get((row["id"], row["revision"]))
        official = (_binding(row) | score) if score else None
        frozen = by_token[row["id"], market["market_id"], market["token_id"]]
        try:
            proofs = list(_archive_proofs(originals, position, row, now, cache))
        except (ValueError, TypeError, KeyError, UnicodeError):
            results[index] = grade(position, official=official, as_of=now) | {"reason": "terminal_archive_unverified"}
            continue
        settled, problems = [], []
        for source in frozen:
            official = _combine_official(row, official, source.get("_independent_status"))
        if frozen or proofs:
            try:
                for detail in _retained_detail(originals, position, row, now, cache):
                    official = _combine_official(row, official, detail)
                if any(proof.get("payouts") == [0.5, 0.5] for proof in (*frozen, *proofs)):
                    for detail in _espn_special(originals, position, row, now, cache):
                        official = _combine_official(row, official, detail)
            except (ValueError, TypeError, KeyError, UnicodeError):
                results[index] = grade(position, official=official, as_of=now) | {"reason": "independent_archive_unverified"}
                continue
        for proof in (*frozen, *proofs):
            terminal = {k: v for k, v in proof.items() if k != "_independent_status"}
            if not terminal.get("description") and proof.get("payouts") == [0.5, 0.5]:
                try:
                    terminal["description"] = _entry_description(originals, position)
                except (ValueError, TypeError, KeyError, UnicodeError):
                    terminal["description"] = None
            assessed = grade(position, official=official, terminal=terminal, as_of=now)
            if assessed["status"] != "PENDING":
                settled.append(assessed)
            else:
                problems.append(assessed)
        disagreements = [p for p in problems if p["reason"] == "independent_score_and_contract_disagree"]
        states = {p["status"] for p in settled}
        if len(states) > 1 or settled and disagreements:
            results[index] = grade(position, official=official, as_of=now) | {"reason": "conflicting_contract_results"}
        elif settled:
            results[index] = min(settled, key=lambda p: _time(p["contract_result"]["observed_at"]))
        elif problems:
            results[index] = (disagreements or problems)[0]
        else:
            results[index] = grade(position, official=official, as_of=now)
    return results


def settle_position(connection, position, *, as_of, originals=None):
    return settle_positions(connection, [position], as_of=as_of, originals=originals)[0]
