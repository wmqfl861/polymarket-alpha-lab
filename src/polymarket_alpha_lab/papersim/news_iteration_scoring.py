"""Zero-stake, prequential Bayesian averaging of the two frozen European 1X2 experts."""

from __future__ import annotations

from collections import Counter, defaultdict
from datetime import UTC
from hashlib import sha256
import math
import re
from statistics import fmean

from . import euro_soccer_outcomes as outcomes
from .euro_soccer_markets import (MARKET_PROBABILITY_KEYS, MODEL_PROBABILITY_KEYS, capture_slot,
                                  news_scenario_issue, probability_vector, valid_source_hashes)
from .euro_soccer_model import MIN_TEAM_GAMES, MODEL_VERSION
from .euro_soccer_sources import LEAGUES, Fixture, match_url, seasons_for
from .euro_soccer_store import document_bytes
from .optimize.metrics import multiclass_brier, multiclass_log_loss

VERSION = "euro-forward-bma-1x2-v1"
DIRECTIONS = MARKET_PROBABILITY_KEYS["match_winner"]
EXPERTS = ("baseline", "context")
_ABSENCES = {"injury", "illness", "suspension", "internationalDuty"}
_TEAM_STATES = {"lineup_weighted", "no_current_lineup_or_reported_absence", "insufficient_historical_lineups",
                "insufficient_comparable_lineups", "no_historical_lineup_contrast"}
_IDENTITY = ("league", "season", "phase", "fixture_id", "home_id", "away_id")


def _iso(value):
    return value.astimezone(UTC).isoformat().replace("+00:00", "Z")


def _id(value):
    return isinstance(value, str) and re.fullmatch(r"[1-9][0-9]*", value) is not None


def _fixture(doc, observed):
    league, kickoff = doc.get("league"), outcomes._time(doc.get("kickoff"))
    if not isinstance(league, str) or league not in LEAGUES or kickoff is None or doc.get("phase") != "regular":
        return None
    if (doc.get("season") != seasons_for(league, kickoff)[1]
            or not all(_id(doc.get(k)) for k in ("home_id", "away_id", "fixture_id"))
            or doc["home_id"] == doc["away_id"]
            or not all(isinstance(doc.get(k), str) and doc[k].strip() for k in ("home_name", "away_name"))):
        return None
    return Fixture(**{k: doc[k] for k in _IDENTITY}, home_name=doc["home_name"], away_name=doc["away_name"],
                   kickoff=kickoff, status="scheduled", score=None, observed_at=observed,
                   source_sha256=doc.get("calendar_sha256"))


def _key(fixture, slot):
    kickoff = fixture.kickoff.strftime("%Y%m%dT%H%M%SZ")
    return (f"{MODEL_VERSION}/{fixture.league}/{fixture.fixture_id}/{fixture.season.replace('/', '-')}/"
            f"regular/{fixture.home_id}-{fixture.away_id}/{kickoff}/{slot}")


def _bound(identity, fixture):
    return (isinstance(identity, dict) and all(identity.get(k) == getattr(fixture, k) for k in _IDENTITY)
            and outcomes._time(identity.get("kickoff")) == fixture.kickoff)


def _team_inputs(doc, forecast, cutoff):
    calendars, histories = doc.get("calendar_receipts"), doc.get("history_detail_receipts")
    if not isinstance(calendars, list) or not isinstance(histories, dict):
        return False
    if not any(isinstance(c, dict) and c.get("season") == doc["season"]
               and c.get("sha256") == doc["calendar_sha256"] for c in calendars):
        return False
    retained = set()
    for entry in [*calendars, *histories.values()]:
        if not isinstance(entry, dict) or not valid_source_hashes([entry.get("sha256")]):
            return False
        received = outcomes._time(entry.get("received_at"))
        if received is None or received > cutoff:
            return False
        retained.add(entry["sha256"])
    # Forecast.source_refs may include just one additional body: this fixture's news.
    current = forecast.get("news")
    news_refs = current.get("source_refs") if isinstance(current, dict) else None
    if valid_source_hashes(news_refs):
        retained.update(news_refs)
    return set(forecast["source_refs"]) <= retained


def _distribution(values, keys):
    vector = probability_vector(values, keys)
    # Positive Poisson goal rates in the frozen model give each 1X2 result positive mass.
    if vector is None or min(vector) <= 0:
        return None
    return dict(zip(DIRECTIONS, vector, strict=True))


def _news(forecast, fixture):
    news = forecast.get("news")
    mode = news.get("lineup_mode") if isinstance(news, dict) else None
    reason = news_scenario_issue(dict(forecast, status="team_news_scenario"))
    facts = {"source_url": match_url(fixture.fixture_id), "lineup_mode": None, "sides": {}}
    if reason:
        return facts, reason
    if not isinstance(mode, str) or mode not in {"confirmed", "predicted", "previous", "unpublished"}:
        return facts, "unknown_news_status"
    facts.update(lineup_mode=mode, received_at_utc=_iso(outcomes._time(news["fetched_at"])),
                 body_sha256=list(news["source_refs"]))
    teams = forecast.get("teams")
    weighted = False
    all_players = set()
    for side in ("home", "away"):
        team = news.get(side)
        basis = teams.get(side) if isinstance(teams, dict) else None
        if (not isinstance(team, dict) or team.get("team_id") != getattr(fixture, side + "_id")
                or not isinstance(basis, dict) or not isinstance(basis.get("status"), str)
                or basis["status"] not in _TEAM_STATES):
            return facts, "news_team_or_status_mismatch"
        starters = team.get("starters")
        if mode in {"confirmed", "predicted"}:
            if (not isinstance(starters, list) or len(starters) != 11 or not all(_id(x) for x in starters)
                    or len(set(starters)) != 11):
                return facts, "invalid_current_starting_eleven"
        elif starters is not None:
            return facts, "previous_or_unpublished_lineup_used_as_current"
        starting_players = set(starters or ())
        status_players = set()
        fields = {}
        for field in ("unavailable", "uncertain"):
            items = team.get(field)
            if not isinstance(items, list):
                return facts, "unknown_availability"
            for item in items:
                if (not isinstance(item, (tuple, list)) or len(item) != 2 or not _id(item[0])
                        or not isinstance(item[1], str) or item[1] not in _ABSENCES or item[0] in status_players
                        or (field == "unavailable" and item[0] in starting_players)):
                    return facts, "invalid_or_conflicting_player_status"
                status_players.add(item[0])
            fields[field] = [list(item) for item in items]
        if fields["unavailable"] and team.get("absences_known") is not True:
            return facts, "unconfirmed_availability_list"
        # The registered parser allows a doubtful player in a projected XI.
        players = starting_players | status_players
        if players & all_players:
            return facts, "cross_team_player_conflict"
        all_players |= players
        if basis["status"] == "lineup_weighted":
            expected = "starting_eleven_overlap" if starters else "available_historical_starters"
            covered, total, overlap = basis.get("matches_with_lineups"), basis.get("matches"), basis.get("overlap_range")
            if (basis.get("basis") != expected or not (starters or fields["unavailable"])
                    or type(covered) is not int or type(total) is not int or not MIN_TEAM_GAMES <= covered <= total
                    or not isinstance(overlap, list) or len(overlap) != 2 or not all(type(v) is int for v in overlap)
                    or not 0 <= overlap[0] < overlap[1] <= 11):
                return facts, "unsupported_news_basis"
            weighted = True
        facts["sides"][side] = {"team_id": team["team_id"], "starters": starters, **fields,
                                "availability_list_reported": team.get("absences_known") is True,
                                "model_status": basis["status"], "basis": basis.get("basis")}
    if weighted:
        return facts, None
    states = {team["model_status"] for team in facts["sides"].values()}
    return facts, next(iter(states)) if len(states) == 1 else "no_usable_historical_contrast"


def _forecast(key, doc, digest, fixture, observed):
    identity = doc.get("fixture")
    if (not _bound(identity, fixture) or identity.get("home_name") != fixture.home_name
            or identity.get("away_name") != fixture.away_name or doc.get("observation_id") != key
            or capture_slot(fixture.kickoff, observed) != "forward"):
        return None
    forecast = doc.get("forecast")
    reason = outcomes._model_reason(forecast, fixture, observed, doc, "forward")
    row = {"kind": "forecast", "prediction_key": key, "league": fixture.league, "fixture_id": fixture.fixture_id,
           "home": fixture.home_name, "away": fixture.away_name, "kickoff_utc": _iso(fixture.kickoff),
           "observed_at_utc": _iso(observed), "observation_sha256": digest,
           "document_id": outcomes.observation_id(doc)}
    if reason:
        return dict(row, kind="gap", reason=reason)
    decision = outcomes._time(forecast["as_of"])
    baseline = _distribution(forecast.get("baseline"), MODEL_PROBABILITY_KEYS["match_winner"])
    if baseline is None or not _team_inputs(doc, forecast, decision):
        return dict(row, kind="gap", reason="invalid_baseline_or_input_receipts")
    news, news_gap = _news(forecast, fixture)
    context = None
    if news_gap is None and forecast["status"] == "team_news_scenario":
        context = _distribution(forecast.get("context"), MODEL_PROBABILITY_KEYS["match_winner"])
    markets = doc.get("markets")
    mreason = outcomes._market_reason(markets, fixture, observed, doc, "forward", decision)
    if not mreason and markets["fixture"].get("fixture_id") != fixture.fixture_id:
        mreason = "market_fixture_mismatch"
    mvec, mreason = outcomes._market_distribution(markets, "match_winner", mreason)
    market = dict(zip(DIRECTIONS, mvec, strict=True)) if mvec is not None else None
    sources = {"observation_sha256": digest, "calendar_sha256": doc["calendar_sha256"],
               "forecast_input_sha256": sorted(set(forecast["source_refs"])),
               "market_book_sha256": markets.get("book_snapshot_sha256") if market else None,
               "market_observed_at_utc": _iso(outcomes._time(markets["observed_at"])) if market else None}
    return dict(row, decision_at_utc=_iso(decision), baseline=baseline, context=context, market=market,
                news=news, sources=sources, context_gap=None if context else news_gap or "context_unavailable",
                market_gap=None if market else mreason or "invalid_market_distribution")


def _final(key, doc, digest, fixture, observed):
    scored = doc.get("forward")
    if not isinstance(scored, dict) or not _bound(scored.get("fixture"), fixture):
        return None
    receipt, score = scored.get("receipt"), doc.get("score")
    if (not isinstance(receipt, dict) or receipt.get("source") != "fotmob_regulation_full_time"
            or not isinstance(score, list) or len(score) != 2 or any(type(g) is not int or g < 0 for g in score)
            or score != scored.get("score") or scored.get("window") != "forward" or not outcomes._research_only(scored)
            or not valid_source_hashes([scored.get("observation_id"), fixture.source_sha256])
            or receipt.get("managed_observation_id") != _key(fixture, "forward")
            or receipt.get("forecast_version") != MODEL_VERSION or receipt.get("result_source_sha256") != fixture.source_sha256):
        return None
    received = outcomes._time(receipt.get("result_observed_at"))
    decision, sealed = map(outcomes._time, (receipt.get("forecast_as_of"), receipt.get("observed_at")))
    if (received is None or decision is None or sealed is None or not decision <= sealed < fixture.kickoff < received <= observed
            or capture_slot(fixture.kickoff, decision) != "forward" or capture_slot(fixture.kickoff, sealed) != "forward"):
        return None
    winner = "home" if score[0] > score[1] else "away" if score[0] < score[1] else "draw"
    result = scored.get("result")
    if (not isinstance(result, dict) or result.get("home_goals") != score[0] or result.get("away_goals") != score[1]
            or result.get("match_winner") != winner):
        return None
    return {"kind": "result", "league": fixture.league, "fixture_id": fixture.fixture_id,
            "prediction_key": _key(fixture, "forward"), "document_id": scored["observation_id"],
            "forecast_sealed_at_utc": _iso(sealed), "decision_at_utc": _iso(decision),
            "observed_at_utc": _iso(observed), "result": {"label": winner, "score": score,
            "received_at_utc": _iso(received), "available_at_utc": _iso(observed), "source_sha256": fixture.source_sha256,
            "document_sha256": digest, "result_key": key}}


def build_europe_rows(records):
    """Normalize StudyStore.records(MODEL_VERSION + '/', with_sha256=True) without I/O.

    A result is its own timestamped event. Exact repeated envelopes are idempotent.
    Incompatible inputs fail closed. Other registered league/model/window families are skipped.
    """
    rows = []
    seen = set()
    for key, doc, digest in records:
        if (not isinstance(doc, dict) or doc.get("model_version") != MODEL_VERSION
                or not outcomes._research_only(doc) or doc.get("kind") not in ("observation", "result")):
            continue
        kind = doc["kind"]
        expected_status = "scheduled" if kind == "observation" else "finished"
        if doc.get("status", expected_status) != expected_status:
            continue
        if kind == "observation" and doc.get("slot") != "forward":
            continue
        if not isinstance(key, str) or not valid_source_hashes([digest]):
            raise ValueError("invalid study document key or SHA-256")
        if sha256(document_bytes(key, doc)).hexdigest() != digest:
            raise ValueError("study document SHA-256 mismatch")
        if digest in seen:
            continue
        seen.add(digest)
        observed = outcomes._time(doc.get("observed_at"))
        fixture = _fixture(doc, observed)
        if observed is None or fixture is None or key != _key(fixture, "forward" if kind == "observation" else "result"):
            continue
        row = (_forecast if kind == "observation" else _final)(key, doc, digest, fixture, observed)
        if row is not None:
            rows.append(row)
    return sorted(rows, key=lambda r: (r["observed_at_utc"], r["prediction_key"], r["kind"]))


def _weights(log_mass):
    maximum = max(log_mass)
    scaled = [math.exp(value - maximum) for value in log_mass]
    total = sum(scaled)
    return {key: n / total for key, n in zip(EXPERTS, scaled, strict=True)}


def _scores(rows, methods):
    values = {name: {"brier": [], "log_loss": []} for name in methods}
    for row in rows:
        index = DIRECTIONS.index(row["result"]["label"])
        for method in methods:
            forecast = row["outcome_probabilities"] if method == "bayesian_average" else row[method]
            vector = tuple(forecast[k] for k in DIRECTIONS)
            values[method]["brier"].append(multiclass_brier(vector, index))
            values[method]["log_loss"].append(multiclass_log_loss(vector, index, floor=1e-15))
    return {"n": len(rows), "scores": {name: {k: fmean(v) if v else None for k, v in measures.items()}
                                        for name, measures in values.items()}}


def _schedule_events(rows, cutoff):
    """Give each event its first forward forecast and only the separate FT seal bound to it.

    A second incompatible seal quarantines that fixture from its disclosure time onwards.
    If its earlier label already contributed, undo that contribution for subsequent predictions.
    """
    groups = defaultdict(list)
    gaps = Counter()
    for row in rows:
        if outcomes._time(row["observed_at_utc"]) <= cutoff:
            groups[(row["league"], row["fixture_id"])].append(row)
    events = []
    for group in groups.values():
        forecasts = sorted((r for r in group if r["kind"] in ("forecast", "gap")),
                           key=lambda r: (outcomes._time(r["observed_at_utc"]), r["document_id"]))
        results = [r for r in group if r["kind"] == "result"]
        if not forecasts:
            gaps["result_without_forward"] += 1
            continue
        source = forecasts[0]
        if source["kind"] == "gap":
            gaps[source["reason"]] += 1
            continue
        unique_forward = {r["document_id"]: r for r in forecasts}
        conflicts = [outcomes._time(r["observed_at_utc"]) for h, r in unique_forward.items() if h != source["document_id"]]
        matches = []
        for label in results:
            if (label["prediction_key"] == source["prediction_key"] and label["document_id"] == source["document_id"]
                    and label["forecast_sealed_at_utc"] == source["observed_at_utc"] and label["decision_at_utc"] == source["decision_at_utc"]):
                matches.append(label)
            else:
                gaps["unbound_or_superseded_result"] += 1
        matches.sort(key=lambda r: (outcomes._time(r["observed_at_utc"]), r["result"]["document_sha256"]))
        final = matches[0] if matches else None
        if final:
            conflicts.extend(outcomes._time(r["observed_at_utc"]) for r in matches[1:]
                             if r["result"]["score"] != final["result"]["score"])
        conflict = min(conflicts, default=None)
        if conflict:
            gaps["conflicting_fixture_seals"] += 1
        ref = source["prediction_key"]
        events.append((outcomes._time(source["decision_at_utc"]), 0, ref, source))
        if conflict:
            events.append((conflict, 2, ref, None))
        if final and (conflict is None or outcomes._time(final["observed_at_utc"]) < conflict):
            events.append((outcomes._time(final["observed_at_utc"]), 1, ref, final["result"]))
    return sorted(events, key=lambda x: x[:3]), gaps


def evaluate(rows, *, as_of):
    """Replay with equal expert priors; a final first affects predictions strictly after its seal.

    This is a pooled five-league shadow estimate. An unavailable context expert falls back
    to the baseline for that forecast and supplies no relative likelihood update.
    """
    cutoff = outcomes._time(as_of)
    if cutoff is None:
        raise ValueError("as_of must be a timezone-aware UTC instant or an ISO timestamp with offset")
    events, gaps = _schedule_events(rows, cutoff)
    mass = [0.0, 0.0]
    active = {}
    predictions = {}
    updates = []
    for at, event, key, payload in events:
        weights = _weights(mass)
        if event == 0:
            source = payload
            baseline, context = source["baseline"], source["context"]
            avg = ({k: weights["baseline"] * baseline[k] + weights["context"] * context[k] for k in DIRECTIONS}
                   if context is not None else baseline.copy())
            public = {k: v for k, v in source.items() if k not in ("kind", "document_id")}
            predictions[key] = dict(public, status="upcoming" if cutoff < outcomes._time(source["kickoff_utc"]) else "awaiting_result",
                                    result=None, weights_before=weights, prior_settled_pairs=len(active),
                                    outcome_probabilities=avg, variant_probabilities={"baseline": baseline, "context": context,
                                                                                    "bayesian_average": avg})
            continue
        row = predictions[key]
        if event == 1:
            row.update(result=payload, status="settled")
            if row["context"] is None:
                continue
            increments = [math.log(row[method][payload["label"]]) for method in EXPERTS]
            active[key] = increments
            action = "settled_pair"
        else:
            row.update(result=None, status="conflicting_source_records")
            if key not in active:
                continue
            increments = [-value for value in active.pop(key)]
            action = "retracted_conflicting_pair"
        mass = [value + increment for value, increment in zip(mass, increments, strict=True)]
        updates.append({"at_utc": _iso(at), "prediction_key": key, "action": action,
                        "result_document_sha256": payload["document_sha256"] if event == 1 else None,
                        "weights_before": weights, "weights_after": _weights(mass), "settled_pairs_after": len(active)})
    ordered = list(predictions.values())
    settled = [r for r in ordered if r["status"] == "settled"]
    paired = [r for r in settled if r["context"] is not None]
    with_market = [r for r in paired if r["market"] is not None]
    base_market = [r for r in settled if r["market"] is not None]
    counts = {s: sum(r["status"] == s for r in ordered) for s in ("upcoming", "awaiting_result", "settled", "conflicting_source_records")}
    counts.update(predictions=len(ordered), settled_pairs=len(paired), context_available=sum(r["context"] is not None for r in ordered),
                  market_available=sum(r["market"] is not None for r in ordered), gaps=dict(sorted(gaps.items())),
                  context_gaps=dict(sorted(Counter(r["context_gap"] for r in ordered if r["context_gap"]).items())),
                  market_gaps=dict(sorted(Counter(r["market_gap"] for r in ordered if r["market_gap"]).items())))
    return {"version": VERSION, "model_version": MODEL_VERSION, "as_of_utc": _iso(cutoff),
            "research_only": True, "amount_cny": 0, "counts": counts, "expert_weights": _weights(mass),
            "metrics": {"all_settled": _scores(settled, ("baseline", "bayesian_average")),
                        "paired_experts": _scores(paired, (*EXPERTS, "bayesian_average")),
                        "paired_market": _scores(with_market, (*EXPERTS, "bayesian_average", "market")),
                        "baseline_market": _scores(base_market, ("baseline", "bayesian_average", "market"))},
            "predictions": ordered, "updates": updates}
