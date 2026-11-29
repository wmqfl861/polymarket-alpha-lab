"""Football evidence collection from the registered football_feed source."""
from __future__ import annotations

from ..basketball_study import book_archive as paper_book_archive
from ..basketball_study.public_data import _SLUG, _TEAM_TITLE, _clock, _contract_pairs, _gamma_state, _open_market, _public, clean_label, document_digest, number, numeric_id, public_budget, record, rows, stamp, utc_iso
from ..football_admission.inputs import BOOK_AGE, team_key
from collections import defaultdict
from dataclasses import dataclass
from datetime import timedelta
from polymarket_alpha_lab.papersim import fees, fotmob, gates, soccer_model
from polymarket_alpha_lab.papersim.adapters import polymarket as pm
from urllib.parse import urlencode
from urllib.request import ProxyHandler, Request, build_opener
import json
import re


CONFIRMED_BASELINE = "confirmed_review_context"
INITIAL_CONFIRMED_LINEUP = "first_confirmed_lineup"
CONFIRMED_LINEUPS = frozenset({"standard", "confirmed"})
LINEUP_BASELINE_LEAD = timedelta(minutes=75)
LINEUP_BASELINE_CUTOFF = timedelta(minutes=30)
MODELED_LEAGUES = {
    "epl": "英超", "lal": "西甲", "sea": "意甲", "bun": "德甲", "fl1": "法甲",
    "elc": "英冠", "ere": "荷甲",
}


def same_team(left, right):
    left_key, right_key = team_key(left), team_key(right)
    return bool(left_key and right_key and left_key == right_key)


def _gamma_teams(event):
    paired = defaultdict(list)
    for team in rows(event.get("teams")):
        if team.get("ordering") in ("home", "away"):
            paired[team["ordering"]].append(team)
    if len(paired["home"]) == len(paired["away"]) == 1:
        return paired["home"][0], paired["away"][0]
    title = clean_label(event.get("title"), 200).split(" - ", 1)[0]
    labels = _TEAM_TITLE.split(title, maxsplit=1)
    return tuple({"name": item} for item in labels) if len(labels) == 2 else ({}, {})


def _same_gamma_team(left, right):
    left_id, right_id = numeric_id(left.get("id")), numeric_id(right.get("id"))
    if left_id and right_id:
        return left_id == right_id
    return left.get("name") == right.get("name") or same_team(left.get("name"), right.get("name"))


_CONDITION_ID = re.compile(r"0x[0-9a-fA-F]{64}")
_REGULATION = "first 90 minutes of regular play plus stoppage time"
_HALF_BALL = r"\d{1,2}pt5"
_BATCH_SIZE = 65


@dataclass(frozen=True)
class Selection:
    label: str
    outcome: str
    token_id: str
    side: str
    reference: float | None


@dataclass(frozen=True)
class Market:
    event_slug: str
    raw: dict
    id: str
    condition_id: str
    kind: str
    line: float | None
    team_side: str | None
    options: tuple[Selection, Selection]


def _side_from_group(fixture, group):
    if re.match(r"^draw\b", group, re.I):
        return "draw"
    found = [side for side in ("home", "away")
             if any(same_team(group, item) for item in (fixture.get(side), fixture.get(f"{side}_alias")))]
    return found[0] if len(found) == 1 else None


def _market_options(fixture, market, suffix, pairs, references):
    line = number(market.get("line"))
    kind = str(market.get("sportsMarketType") or "")
    group = clean_label(market.get("groupItemTitle"))
    labels = {"home": "主队胜", "away": "客队胜", "draw": "平局"}
    outcomes = {option.casefold() for option, _ in pairs}
    sides = {}
    team_side = None
    if kind == "moneyline" and re.fullmatch(r"(?:draw|[a-z0-9]+)", suffix) and outcomes == {"yes", "no"}:
        selected = _side_from_group(fixture, group)
        if selected is None or line is not None:
            return None
        kind = "match_winner"
        sides = {"yes": (selected, labels[selected]), "no": (selected + "_no", "非" + labels[selected])}
    elif kind in {"btts", "both_teams_to_score", "soccer_both_teams_to_score"} and suffix in {"btts", "both-teams-to-score"}:
        if line is not None or outcomes != {"yes", "no"}:
            return None
        kind = "btts"
        sides = {"yes": ("yes", "双方进球"), "no": ("no", "至少一队零进球")}
    else:
        full_total = kind == "totals" and re.fullmatch(r"total-(" + _HALF_BALL + r")", suffix)
        team_total = kind in {"soccer_team_totals", "team_totals"} and re.fullmatch(
            r"team-total-(home|away)-(" + _HALF_BALL + r")", suffix)
        match = full_total or team_total
        if not match or line is None or outcomes != {"over", "under"}:
            return None
        listed = float(match.groups()[-1].replace("pt", "."))
        if line != listed or not 0.5 <= line <= 19.5:
            return None
        threshold = re.search(r"\bO/U\s+([0-9]+(?:\.[0-9]+)?)\b", group, re.I)
        if threshold is None or number(threshold[1]) != line:
            return None
        if team_total:
            kind, team_side = "team_total", team_total[1]
            if _side_from_group(fixture, group[:threshold.start()].strip()) != team_side:
                return None
            subject = "主队进球" if team_side == "home" else "客队进球"
        else:
            kind, subject = "total", "总进球"
        sides = {"over": ("over", f"{subject}大于{line:g}"), "under": ("under", f"{subject}小于{line:g}")}
    options = []
    for (outcome, token), reference in zip(pairs, references):
        side, label = sides[outcome.casefold()]
        options.append(Selection(label, outcome, token, side, reference))
    return kind, line, team_side, tuple(options)


def _event_markets(fixture, event, kickoff):
    found = []
    base = fixture["base_slug"]
    for raw in rows(event.get("markets")):
        if not _open_market(raw) or stamp(raw.get("gameStartTime")) != kickoff:
            continue
        market_id, condition = numeric_id(raw.get("id")), raw.get("conditionId")
        slug, question = raw.get("slug"), clean_label(raw.get("question"), 200)
        if (not market_id or not isinstance(condition, str) or not _CONDITION_ID.fullmatch(condition)
                or not isinstance(slug, str) or not _SLUG.fullmatch(slug) or not slug.startswith(base + "-") or not question):
            continue
        try:
            pairs = _contract_pairs(raw)
        except (ValueError, TypeError):
            continue
        try:
            prices = [number(item) for item in pm._maybe_json_list(raw.get("outcomePrices")) or []]
        except (ValueError, TypeError):
            prices = []
        references = [price if price is not None and 0 < price < 1 else None for price in prices] if len(prices) == 2 else [None, None]
        parsed = _market_options(fixture, raw, slug.removeprefix(base + "-"), pairs, references)
        if parsed:
            kind, line, team_side, options = parsed
            found.append(Market(event["slug"], raw, market_id, condition, kind, line, team_side, options))
    return found


def _gamma_event_refs(fixture, expanded):
    base = fixture.get("base_slug")
    if not isinstance(base, str) or not _SLUG.fullmatch(base):
        return []
    by_slug = {item.get("slug"): item for item in rows(fixture.get("events")) if isinstance(item.get("slug"), str)}
    main = (base, numeric_id(record(by_slug.get(base)).get("id")) or numeric_id(fixture.get("root_event_id")))
    more = (base + "-more-markets", numeric_id(record(by_slug.get(base + "-more-markets")).get("id")))
    return [main, more] if expanded or more[1] is not None else [main]


def _refresh_event(fixture, ref, clock, deadline):
    expected_slug, event_id = ref
    path = "/events/" + event_id if event_id else "/events/slug/" + expected_slug
    try:
        raw, _ = _public(pm.GAMMA_BASE_URL + path, public_budget(deadline), clock)
    except Exception:
        return None
    event = record(raw)
    if (event_id is not None and numeric_id(event.get("id")) != event_id) or event.get("slug") != expected_slug:
        return None
    actual_game_id = numeric_id(event.get("gameId"))
    if fixture.get("game_id") and actual_game_id and actual_game_id != fixture["game_id"]:
        return None
    if not all(_same_gamma_team(actual, {"id": fixture.get(f"{side}_id"), "name": fixture.get(side)})
               for actual, side in zip(_gamma_teams(event), ("home", "away"))):
        return None
    return event


def _lineup_evidence(payload, fixture, fetched, source):
    lineup = record(record(payload.get("content")).get("lineup"))
    lineup_type = lineup.get("lineupType")
    sides = []
    if numeric_id(lineup.get("matchId")) == fixture["fixture_id"]:
        for side in ("home", "away"):
            team = record(lineup.get(f"{side}Team"))
            if numeric_id(team.get("id")) != fixture[f"fotmob_{side}_id"]:
                return None
            listed = team.get("starters")
            players = rows(listed)
            starters = [numeric_id(item.get("id")) for item in players]
            keepers = [numeric_id(item.get("id")) for item in players if numeric_id(item.get("positionId")) == "11"]
            unavailable = team.get("unavailable")
            complete_absences = isinstance(unavailable, list)
            absent = {}
            for player in rows(unavailable):
                player_id = numeric_id(player.get("id"))
                status = record(player.get("unavailability"))
                updated = stamp(status.get("lastUpdated"))
                cause = status.get("type")
                if (not player_id or player_id in absent or cause not in {"injury", "suspension", "illness", "internationalDuty"}
                        or (status.get("lastUpdated") and (updated is None or updated > fetched))):
                    complete_absences = False
                if player_id and cause in {"injury", "suspension", "illness", "internationalDuty"} and (updated is None or updated <= fetched):
                    absent[player_id] = cause
            sides.append({"formation": clean_label(team.get("formation"), 20), "absences": absent,
                          "absences_complete": complete_absences and len(absent) == len(unavailable),
                          "goalkeeper": keepers[0] if len(keepers) == 1 else None,
                          "starters_unpublished": listed is None or listed == [],
                          "starters": sorted(starters) if len(starters) == 11 and None not in starters and len(set(starters)) == 11 else []})
    summary = {"fixture_id": fixture["fixture_id"], "team_ids": [fixture["fotmob_home_id"], fixture["fotmob_away_id"]],
               "kickoff": fixture["kickoff"], "observed_at": utc_iso(fetched), "source": source,
               "lineup_type": lineup_type if lineup_type in {"standard", "confirmed", "predicted"} else None,
               "lineup_provider": clean_label(lineup.get("source"), 80),
               "lineups": sides}
    return summary | {"sha256": document_digest(summary)}


def _complete_lineups(context):
    lineups = rows(context.get("lineups"))
    return (context.get("lineup_type") in {"predicted", "confirmed", "standard"} and len(lineups) == 2
            and all(isinstance(item.get("starters"), list) and len(item["starters"]) == 11
                    and all(numeric_id(player) for player in item["starters"]) and len(set(item["starters"])) == 11
                    and bool(clean_label(item.get("formation"), 20)) and isinstance(item.get("absences"), dict)
                    for item in lineups))


def confirmed_baseline(fixture, context):
    """Validate a complete, independently fetched lineup captured before T−30."""
    context = record(context)
    kickoff, observed = stamp(fixture.get("kickoff")), stamp(context.get("observed_at"))
    return (kickoff is not None and observed is not None
            and kickoff - LINEUP_BASELINE_LEAD <= observed < kickoff - LINEUP_BASELINE_CUTOFF
            and context.get("lineup_type") in CONFIRMED_LINEUPS and _complete_lineups(context)
            and _same_lineup_fixture(fixture, context))


def published_lineup_time(fixture, evidence):
    from .clubs import details_url

    evidence = record(evidence)
    if (confirmed_baseline(fixture, evidence) and evidence.get("source") == details_url(fixture["fixture_id"])
            and evidence.get("sha256") == document_digest({k: v for k, v in evidence.items() if k != "sha256"})):
        return stamp(evidence["observed_at"])
    return None


def confirmed_review_opening(fixture):
    """Return the first verified lineup time for this domestic fixture revision."""
    if fixture.get("sport", "football") != "football" or fixture.get("league") not in MODELED_LEAGUES:
        return None
    latest = published_lineup_time(fixture, fixture.get(CONFIRMED_BASELINE))
    if latest is None:
        return None
    initial = published_lineup_time(fixture, fixture.get(INITIAL_CONFIRMED_LINEUP))
    if initial is not None:
        return initial if initial <= latest else None
    return latest


def _same_lineup_fixture(fixture, context):
    teams = [fixture.get("fotmob_home_id"), fixture.get("fotmob_away_id")]
    return bool(fixture.get("fixture_id") and all(teams) and context.get("fixture_id") == fixture["fixture_id"]
                and context.get("team_ids") == teams and context.get("kickoff") == fixture.get("kickoff"))


def _availability_snapshot(context):
    sides = rows(context.get("lineups"))
    return len(sides) == 2 and all(side.get("absences_complete") is True for side in sides)


def _news_baseline(fixture, expected, opening, *, allow_absences_only=False):
    confirmed = record(fixture.get(CONFIRMED_BASELINE))
    candidates = (confirmed, record(fixture.get("review_context")))
    if not confirmed_baseline(fixture, confirmed):
        candidates = candidates[1:]
    for before in candidates:
        at = stamp(before.get("observed_at"))
        if (at and opening and timedelta(0) < opening - at <= timedelta(hours=7)
                and _same_lineup_fixture(fixture, before) and before.get("source") == expected.get("source")
                and before.get("sha256") == document_digest({key: value for key, value in before.items() if key != "sha256"})
                and (_complete_lineups(before) or allow_absences_only and _availability_snapshot(before))):
            return before
    return {}


def _lineup_changes(before, current):
    changes = []
    for side, left, right in zip(("home", "away"), before["lineups"], current["lineups"], strict=True):
        changes.extend(f"{side}_{field}_changed" for field in ("starters", "formation", "absences")
                       if left[field] != right[field])
        if left.get("goalkeeper") and right.get("goalkeeper") and left["goalkeeper"] != right["goalkeeper"]:
            changes.append(f"{side}_goalkeeper_changed")
        if set(right["starters"]) & right["absences"].keys():
            changes.append(f"{side}_listed_starter_unavailable")
    return changes


def _news(fixture, context, opening, clock, *, audit=None):
    state, changes = "news_baseline_missing", []
    expected = record(context)
    at, kickoff = stamp(expected.get("observed_at")), stamp(fixture.get("kickoff"))
    now = clock()
    publication_window = (opening and at and kickoff and opening < kickoff - LINEUP_BASELINE_CUTOFF
                          and kickoff - LINEUP_BASELINE_LEAD <= at < kickoff - LINEUP_BASELINE_CUTOFF)
    # During the additional window, a second download of the newly published XI
    # cannot establish that its personnel are consistent with the team xG model.
    source_fixture = fixture
    reference_cutoff = opening
    if publication_window:
        source_fixture = dict(fixture, **{CONFIRMED_BASELINE: None})
        reference_cutoff = confirmed_review_opening(fixture) or at
    before = _news_baseline(source_fixture, expected, reference_cutoff)
    current_confirmed = (at is not None and opening and opening <= at and timedelta(0) <= now - at <= BOOK_AGE
                         and expected.get("lineup_type") in CONFIRMED_LINEUPS and _complete_lineups(expected)
                         and _same_lineup_fixture(fixture, expected))
    if before:
        state = "lineups_unconfirmed"
        if current_confirmed:
            changes = _lineup_changes(before, expected)
            state = "news_changed" if changes else "verified"
    initial = record(fixture.get(INITIAL_CONFIRMED_LINEUP)) or record(fixture.get(CONFIRMED_BASELINE))
    official_change = []
    if (current_confirmed and confirmed_baseline(fixture, initial) and initial.get("source") == expected.get("source")
            and initial.get("sha256") == document_digest({k: v for k, v in initial.items() if k != "sha256"})
            and stamp(initial["observed_at"]) <= at):
        official_change = _lineup_changes(initial, expected)
        if official_change:
            state, changes = "news_changed", official_change
    proof = {"basis": state, "current_digest": expected.get("sha256"), "current_at": expected.get("observed_at"),
             "baseline_digest": before.get("sha256"), "baseline_at": before.get("observed_at")}
    history_applies = (state != "verified" and current_confirmed and kickoff and at >= kickoff - LINEUP_BASELINE_LEAD
                       and fixture.get("league") in MODELED_LEAGUES and fixture.get("lineup_history")
                       and not official_change and before.get("lineup_type") not in CONFIRMED_LINEUPS)
    if history_applies:
        from .lineups import evaluate

        availability = _news_baseline(source_fixture, expected, reference_cutoff, allow_absences_only=True)
        accepted, code, details = evaluate(fixture, expected, availability, now)
        proof.update(history_reason=code, history=details, baseline_digest=availability.get("sha256"),
                     baseline_at=availability.get("observed_at"))
        if accepted:
            state = "verified_team_history"
            changes.clear()
        elif code:
            changes.append(code)
    if initial:
        proof["first_confirmed_digest"] = initial.get("sha256")
    proof["basis"] = state
    if audit is not None:
        audit.update(proof)
    concordant = state in {"verified", "verified_team_history"}
    check = gates.check_news(fixture["id"], "赛前首发复核", news_delta=gates.NEWS_UNCHANGED if concordant else gates.NEWS_UNKNOWN,
                             blockers=() if concordant else (state, *changes),
                             sources=(expected["source"],) if expected.get("source") else ())
    return check, state


@dataclass(frozen=True)
class _BooksRequest:
    tokens: tuple[str, ...]

    def open(self, url, *, timeout_seconds):
        body = json.dumps([{"token_id": token} for token in self.tokens], separators=(",", ":")).encode()
        headers = {"Accept": "application/json", "Accept-Encoding": "identity", "Content-Type": "application/json",
                   "User-Agent": "polymarket-alpha-lab/0.1"}
        request = Request(url, method="POST", data=body, headers=headers)
        return build_opener(ProxyHandler({}), pm._NoRedirect()).open(request, timeout=timeout_seconds)


def _book_batch(tokens, clock, deadline):
    try:
        data, fetched = _public(pm.CLOB_BASE_URL + "/books", public_budget(deadline), clock, _BooksRequest(tuple(tokens)))
    except Exception:
        return {}
    requested = set(tokens)
    received, duplicate = {}, set()
    for item in rows(data):
        token = item.get("asset_id")
        if isinstance(token, str) and token in requested:
            if token in received:
                duplicate.add(token)
            else:
                received[token] = item, fetched
    return {key: value for key, value in received.items() if key not in duplicate}


def _book_single(token, clock, deadline):
    try:
        path = "?" + urlencode({"token_id": token})
        data, fetched = _public(pm.CLOB_BOOK_URL + path, public_budget(deadline), clock)
        return token, (data, fetched)
    except Exception:
        return token, (None, None)


def _contract_order(market):
    kind_score = {"match_winner": 0, "total": 1, "btts": 2, "team_total": 3}
    return kind_score[market.kind], abs(market.line - 2.5) if market.line is not None else 0, market.id


def _model_projection(fixture, now):
    from .clubs import MODEL_AGE

    data = record(fixture.get("model"))
    observed = stamp(data.get("observed_at"))
    identity = (data.get("fixture_id"), data.get("kickoff"), data.get("team_ids"))
    expected = (fixture.get("fixture_id"), fixture.get("kickoff"), [fixture.get("fotmob_home_id"), fixture.get("fotmob_away_id")])
    if (identity != expected or observed is None or not timedelta(0) <= now - observed <= MODEL_AGE
            or not isinstance(data.get("sha256"), str) or data.get("variant_names") != list(soccer_model.SWEEP_NAMES)):
        return None
    lambdas = data.get("lambdas")
    if not isinstance(lambdas, list) or len(lambdas) != 10:
        return None
    converted = [tuple(number(x) for x in pair) for pair in lambdas if isinstance(pair, list) and len(pair) == 2]
    if len(converted) != 10 or any(rate is None or not 0 <= rate <= 20 for pair in converted for rate in pair):
        return None
    outputs = [soccer_model.variant_outputs(*pair, rho=spec.rho) for pair, spec in zip(converted, soccer_model.SWEEPS)]
    means = tuple(soccer_model.median([pair[side] for pair in converted]) for side in (0, 1))
    return data, outputs, means


def _model_quote(market, selection, outputs):
    if market.kind == "total":
        values = [soccer_model.over_probability(value, market.line) for value in outputs]
    elif market.kind == "team_total":
        values = [soccer_model.team_total_over(value, market.team_side, market.line) for value in outputs]
    elif market.kind == "btts":
        values = [soccer_model.both_teams_to_score(value) for value in outputs]
    else:
        attribute = {"home": "home_win", "away": "away_win", "draw": "draw"}[selection.side.removesuffix("_no")]
        values = [getattr(value, attribute) for value in outputs]
    if selection.side in {"under", "no"} or selection.side.endswith("_no"):
        values = [1.0 - value for value in values]
    if not all(0 <= value <= 1 for value in values):
        return None
    return {"model_median": soccer_model.median(values), "qs_variants": tuple(values)}


def _fee_rate(market):
    schedule = record(market.get("feeSchedule"))
    paid_rate = number(schedule.get("rate"))
    if market.get("feesEnabled") is not True or schedule.get("takerOnly") is not True or number(schedule.get("exponent")) != 1 or paid_rate is None:
        return None
    try:
        return fees.resolve_taker_fee_rate("sports", market_rate=paid_rate)
    except ValueError:
        return None


def _regulation(market):
    description = market.get("description")
    return isinstance(description, str) and _REGULATION in " ".join(description.casefold().split())


def _under_risk(market, selection, projection):
    model, _, (home, away) = projection
    check_form = (market.kind, selection.side) in (("total", "over"), ("btts", "yes"))
    hits = model.get("over_2_5_hits")
    if check_form and (type(hits) is not int or not 0 <= hits <= 10):
        return None
    under_risk, _ = gates.under_risk_check(kind=market.kind, side=selection.side, o25_hits=hits or 0,
                                          lambda_home=home, lambda_away=away, lambda_total=home + away,
                                          line=market.line if market.line is not None else 2.5)
    return under_risk
