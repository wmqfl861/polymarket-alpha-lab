"""Registered basketball contract, result and observation rules."""
from __future__ import annotations
import math
import re
import time
from . import bbl, models, public_data as common
from .. import sports_paper_pricing as paper_pricing
from ..sports_fixture_events import basketball_market_references
from ..basketball_study.research import (
    CONDITION_ID,
    ESPN,
    EUROLEAGUE,
    EXPLICIT_OT,
    GAMMA,
    INDEPENDENT_LEAGUES,
    NBA_REPORT_KEYS,
    _TIP_TOLERANCE,
    _aliases,
    _contract,
    _espn_fixture,
    _fixture_side_aliases,
    _get_safe,
    _market_scope,
    _name,
    _nba_names,
    _payout,
    _provider_board,
    _side_matches,
    _terminal,
)
from .public_data import clean_label, document_digest, number, numeric_id, record, rows, stamp, utc_iso
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from polymarket_alpha_lab.papersim import espn_nba, gates
from urllib.parse import urlencode


SPORT_TAG = "28"


LEAGUES = {
    "nba": "NBA", "wnba": "WNBA", "cbb": "NCAA 男篮", "cwbb": "NCAA 女篮", "nbasl": "NBA 夏季联赛",
    "euroleague": "欧洲篮球联赛", "bkeurocup": "欧洲篮球杯", "bkcl": "篮球冠军联赛", "bkligend": "西班牙 ACB",
    "bkbbl": "德国 BBL", "bkseriea": "意大利篮甲", "bkfr1": "法国篮甲", "bkfr2": "法国篮乙", "bkvtb": "VTB 联赛",
}


RESEARCH_LEAGUES = frozenset({"nba", *models.EURO_LEAGUES})


MANAGED_EURO_TOTALS = frozenset({"bkbbl", "bkeurocup"})


GAME_BASE = re.compile(r"^([a-z0-9]+(?:-[a-z0-9]+)+-\d{4}-\d{2}-\d{2})(?:-|$)")


_MODEL_AGE = timedelta(hours=2)


_MAX_REVIEW = 20


_FITNESS_RISKS = frozenset({"out", "doubtful", "questionable", "day-to-day", "day to day", "game time decision"})


def _eq(label, value):
    return bool(_name(label) and _name(label) == _name(value))


def _event_identity(event, tagged, registry):
    slug = event.get("slug")
    kickoff = stamp(event.get("startTime"))
    event_id = numeric_id(event.get("id"))
    if not isinstance(slug, str) or not common._SLUG.fullmatch(slug) or kickoff is None or event_id is None:
        return None
    base_match = GAME_BASE.match(slug)
    game_id, parent_id = numeric_id(event.get("gameId")), numeric_id(event.get("parentEventId"))
    embedded = record(event.get("sport"))
    league = embedded.get("sport") or slug.split("-", 1)[0]
    if not isinstance(league, str) or not common._SLUG.fullmatch(league):
        return None
    in_registry = league in registry or league in LEAGUES
    sport_tags = common._tags(event.get("tags"))
    is_basketball = SPORT_TAG in sport_tags or SPORT_TAG in tagged or in_registry
    if (not is_basketball or (base_match is None and game_id is None and parent_id is None)
            or not slug.startswith(league + "-")):
        return None
    team_rows = rows(event.get("teams"))
    home, away = common._gamma_teams(event)
    if not clean_label(home.get("name")) or not clean_label(away.get("name")) or _eq(home["name"], away["name"]):
        return None
    if team_rows and (len(team_rows) != 2 or home.get("ordering") != "home" or away.get("ordering") != "away"):
        return None
    if not team_rows and (embedded.get("ordering") or record(registry.get(league)).get("ordering")) == "away":
        home, away = away, home
    return {"id": event_id, "game_id": game_id, "parent_id": parent_id, "league": league,
            "base_slug": base_match[1] if base_match else slug, "slug": slug,
            "league_name": LEAGUES.get(league, clean_label(embedded.get("name")) or league),
            "kickoff": utc_iso(kickoff), "state": common._gamma_state(event), "home": home, "away": away,
            "featured": event.get("featured") is True}


def _match(info, available, *, kickoff=None):
    kickoff = kickoff or stamp(info.get("kickoff"))
    if kickoff is None:
        return None
    matches = []
    for entry in available:
        official_tip = stamp(entry.get("kickoff"))
        if official_tip is None or abs(official_tip - kickoff) > _TIP_TOLERANCE:
            continue
        matched = []
        for side in ("home", "away"):
            code, names = entry.get(f"{side}_code"), entry.get(f"{side}_names", [])
            labels = _nba_names(code, espn_nba.NBA_TEAMS[code][1]) if info["league"] == "nba" and code in espn_nba.NBA_TEAMS else _aliases(names, info["league"])
            ours = _fixture_side_aliases(info, side)
            paths = [_fixture_side_aliases(info, team) & labels for team in ("home", "away")]
            matched.append(bool(ours & labels) and sum(bool(path) for path in paths) == 1)
        if all(matched):
            matches.append(entry)
    return matches[0] if len(matches) == 1 else None


def _gamma_event(info, ref, clock, deadline):
    event_id = numeric_id(ref.get("id"))
    if event_id is None:
        return None
    raw, _ = _get_safe(f"{GAMMA}/events/{event_id}", deadline, clock)
    if not isinstance(raw, dict):
        return None
    event = _event_identity(raw, {SPORT_TAG}, {info["league"]: {}})
    if event is None or any(event.get(key) != value for key, value in (("id", event_id), ("slug", ref["slug"]),
                              ("league", info["league"]), ("base_slug", info["base_slug"]))):
        return None
    if info.get("game_id") and info["game_id"] != event["game_id"]:
        return None
    for side in ("home", "away"):
        team = event[side]
        stored_id = info.get(f"{side}_id")
        if stored_id and numeric_id(team.get("id")) != stored_id or not _side_matches(info, side, team.get("name")):
            return None
    return raw


def _fixture_markets(info, clock, deadline):
    try:
        references = basketball_market_references(info)
    except ValueError:
        return "independent_fixture_missing", None, (), True
    if not references:
        return "independent_fixture_missing", None, (), True
    with ThreadPoolExecutor(max_workers=2) as pool:
        fetched = list(pool.map(lambda ref: _gamma_event(info, ref, clock, deadline), references))
    main = fetched[0]
    if not main:
        return "event_unavailable", None, (), True
    state = common._gamma_state(main)
    if state != "scheduled":
        return state, None, (), False
    new_time = stamp(main.get("startTime"))
    if new_time != stamp(info["kickoff"]):
        return "postponed", utc_iso(new_time) if new_time and new_time > clock() else None, (), False
    if main.get("closed") is not False or main.get("active") is not True or main.get("archived") is True:
        return "event_unavailable", None, (), True
    contracts = {}
    conflicts = set()
    partial = False
    for event in fetched:
        if (not event or stamp(event.get("startTime")) != new_time or common._gamma_state(event) != "scheduled"
                or not isinstance(event.get("markets"), list)):
            partial = True
            continue
        for raw in rows(event.get("markets")):
            market = _contract(info, raw, str(event["id"]), event["slug"])
            if market:
                previous = contracts.get(market.condition_id)
                if previous and previous.terms != market.terms:
                    conflicts.add(market.condition_id)
                contracts[market.condition_id] = market
    markets = tuple(market for key, market in contracts.items() if key not in conflicts)
    return "scheduled", None, markets, partial or bool(conflicts)


def _official_id(item):
    return tuple(item.get(key) for key in ("provider", "id", "home_id", "away_id"))


def _official_summary(info, saved, clock, deadline):
    if saved.get("provider") == "espn:nba" and numeric_id(saved.get("id")):
        url = ESPN + "/nba/summary?" + urlencode({"event": saved["id"]})
        raw, observed = _get_safe(url, deadline, clock)
        exact = _espn_fixture(record(record(raw).get("header")), summary=True) if raw else None
    elif info["league"] == "bkbbl" and saved.get("provider") == bbl.PROVIDER and numeric_id(saved.get("id")):
        exact, proof = bbl.bbl_summary(saved["id"], clock, deadline)
        url, observed = (proof["source_url"], stamp(proof["observed_at"])) if proof else (None, None)
        raw = _bbl_lineup(record(record(proof).get("pre_match_stats")), exact, url, observed) if exact else None
    elif info["league"] == "bkeurocup" and (url := _eurocup_game_url(saved)):
        payload, observed = _get_safe(url, deadline, clock)
        exact, raw = models.eurocl_fixture(payload), None
        if exact and exact["state"] == "scheduled" and _official_id(exact) == _official_id(saved) and clock() < stamp(exact["kickoff"]):
            stats, checked = _get_safe(url + "/stats", deadline, clock)
            raw = _eurocup_lineup(record(stats), exact, url + "/stats", checked)
    elif info["league"] in INDEPENDENT_LEAGUES - {"nba"} and type(saved.get("season_year")) is int:
        board = _provider_board(info["league"], saved["season_year"], clock, deadline)
        candidates = [item for item in board["fixtures"] if _official_id(item) == _official_id(saved)] if board else []
        exact = candidates[0] if len(candidates) == 1 else None
        url, observed, raw = (board["url"], stamp(board["observed_at"]), None) if board else (None, None, None)
    else:
        return None, None
    if exact is None or _official_id(exact) != _official_id(saved):
        return None, None
    return exact | {"schedule_source": url, "schedule_observed_at": utc_iso(observed)}, raw


def _eurocup_game_url(official):
    identity = official.get("id")
    match = re.fullmatch(r"U(\d{4})_([1-9]\d{0,3})", identity) if isinstance(identity, str) else None
    if match and official.get("provider") == "euroleague" and int(match[1]) == official.get("season_year"):
        return f"{EUROLEAGUE}/U/seasons/U{match[1]}/games/{match[2]}"
    return None


def _official_rosters(evidence, official, url, checked, player):
    tip = stamp(official["kickoff"])
    if official["state"] != "scheduled" or tip is None or checked is None or checked >= tip or len(evidence) != 2:
        return None
    secured = {}
    for team, group in evidence:
        entries = rows(group)
        if not 5 <= len(entries) <= 20 or len(entries) != len(group):
            return None
        details = [player(value, team) for value in entries]
        if any(value is None for value in details) or len({value[0] for value in details}) != len(details):
            return None
        confirmed = sorted(key for key, starts in details if starts)
        # Some official feeds publish the registered players before marking starters.
        if len(confirmed) not in {0, 5}:
            return None
        secured[team] = {"available": sorted(key for key, _ in details), "starters": confirmed}
    return {"source": url, "observed_at": utc_iso(checked), "registered_players": secured}


def _bbl_lineup(stats, official, url, checked):
    # The stats transport can say LIVE while the game page is still PRE.
    # The exact fixture must have a zero-time stat sheet and no game actions.
    if (numeric_id(stats.get("gameId")) != official["id"] or stamp(stats.get("scheduledTime")) != stamp(official["kickoff"])
            or stats.get("actions") != []):
        return None
    groups = []
    for side, key in (("home", "homeTeam"), ("away", "guestTeam")):
        group, team = record(stats.get(key)), official[f"{side}_id"]
        line = record(group.get("gameStat"))
        team_record = record(line.get("seasonTeam"))
        if (numeric_id(group.get("id")) != team or numeric_id(team_record.get("teamId")) != team
                or team_record.get("seasonId") != official["season_year"] or numeric_id(line.get("gameId")) != official["id"]
                or not _bbl_pregame_stats(line)):
            return None
        groups.append((team, group.get("playerStats")))

    def player(item, reference_team):
        key = numeric_id(record(item.get("seasonPlayer")).get("playerId"))
        team = numeric_id(record(item.get("seasonTeam")).get("teamId"))
        starter = item.get("isStartingFive")
        if (key is not None and team == reference_team and numeric_id(item.get("gameId")) == official["id"]
                and type(starter) is bool and _bbl_pregame_stats(item)):
            return key, starter
        return None

    return _official_rosters(groups, official, url, checked, player)


def _bbl_pregame_stats(entry):
    seconds = entry.get("secondsPlayed")
    return (seconds is None or number(seconds) == 0) and number(entry.get("points")) == 0


def _eurocup_lineup(stats, official, url, checked):
    groups = [(official[f"{side}_id"], record(stats.get(key)).get("players"))
              for side, key in (("home", "local"), ("away", "road"))]
    expected_season = f"U{official['season_year']}"

    def player(entry, team):
        person, result = record(entry.get("player")), record(entry.get("stats"))
        key = record(person.get("person")).get("code")
        starter = result.get("startFive")
        if (isinstance(key, str) and re.fullmatch(r"[A-Z0-9]{1,12}", key) and person.get("active") is True
                and record(person.get("club")).get("code") == team and record(person.get("season")).get("code") == expected_season
                and type(starter) is bool and result.get("timePlayed") == 0 and result.get("points") == 0):
            return key, starter
        return None

    return _official_rosters(groups, official, url, checked, player)


def _news_snapshot(payload, official, info):
    source = _news_source(info, official)
    if source is None or not isinstance(payload, dict):
        return None
    signed = {"fixture_key": info["id"], "kickoff": info["kickoff"], "source": source,
              "provider": official["provider"], "source_fixture_id": official["id"],
              "team_ids": [official["home_id"], official["away_id"]]}
    if info["league"] in MANAGED_EURO_TOTALS:
        observed = stamp(payload.get("observed_at"))
        tip = stamp(official["kickoff"])
        if (payload.get("source") != source or observed is None or tip is None or observed >= tip
                or not _valid_registered_players(payload.get("registered_players"), signed["team_ids"])):
            return None
        signed.update({"observed_at": payload["observed_at"], "registered_players": payload["registered_players"]})
        return signed | {"sha256": document_digest(signed)}
    if not isinstance(payload.get("injuries"), list):
        return None
    team_ids = {official["home_id"], official["away_id"]}
    reported = set()
    statuses = {}
    for group in rows(payload.get("injuries")):
        team_id = numeric_id(record(group.get("team")).get("id"))
        if team_id not in team_ids or team_id in reported or not isinstance(group.get("injuries"), list):
            return None
        reported.add(team_id)
        for item in rows(group.get("injuries")):
            status = clean_label(item.get("status")).casefold()
            athlete_id = numeric_id(record(item.get("athlete")).get("id"))
            reported_at = stamp(item.get("date"))
            if (athlete_id is None or not status or reported_at is None or reported_at > stamp(official["schedule_observed_at"])
                    or (team_id, athlete_id) in statuses):
                return None
            statuses[(team_id, athlete_id)] = status, utc_iso(reported_at)
    signed.update({"observed_at": official["schedule_observed_at"],
              "reports": [[team, athlete, status, reported_at] for (team, athlete), (status, reported_at) in sorted(statuses.items())]})
    return signed | {"sha256": document_digest(signed)}


def _news_source(info, official):
    league, provider, key = info.get("league"), official.get("provider"), official.get("id")
    if league == "nba" and provider == "espn:nba" and numeric_id(key):
        return ESPN + "/nba/summary?" + urlencode({"event": key})
    if league == "bkbbl" and provider == bbl.PROVIDER and numeric_id(key):
        return f"{bbl.ORIGIN}/spiele/{key}"
    if league == "bkeurocup" and (url := _eurocup_game_url(official)):
        return url + "/stats"
    return None


def _valid_registered_players(value, teams):
    if not isinstance(value, dict) or len(set(teams)) != 2 or set(value) != set(teams):
        return False
    for group in value.values():
        available, starters = record(group).get("available"), record(group).get("starters")
        if not isinstance(available, list) or not isinstance(starters, list) or not 5 <= len(available) <= 20 or len(starters) not in {0, 5}:
            return False
        if not all(isinstance(code, str) and re.fullmatch(r"[A-Z0-9]{1,20}", code) for code in available + starters):
            return False
        if len(set(available)) != len(available) or len(set(starters)) != len(starters) or not set(starters) <= set(available):
            return False
    return True


def validate_news_baseline(info, value):
    """Validate signed, occurrence-specific official basketball availability evidence."""
    context = record(value)
    official = record(info.get("basketball_official"))
    kickoff = stamp(info.get("kickoff"))
    observed = stamp(context.get("observed_at"))
    source = _news_source(info, official)
    if (kickoff is None or observed is None or not kickoff - timedelta(hours=8) <= observed < kickoff
            or not source or context.get("provider") != official.get("provider") or context.get("source") != source
            or context.get("source_fixture_id") != official.get("id")
            or context.get("fixture_key") != info.get("id") or context.get("kickoff") != info.get("kickoff")
            or context.get("team_ids") != [official.get("home_id"), official.get("away_id")]):
        return None
    if info.get("league") in MANAGED_EURO_TOTALS:
        if not _valid_registered_players(context.get("registered_players"), context["team_ids"]):
            return None
    else:
        reports = context.get("reports")
        if not isinstance(reports, list) or len(reports) > 80:
            return None
        seen = set()
        for row in reports:
            if (not isinstance(row, list) or len(row) != 4 or row[0] not in context["team_ids"] or numeric_id(row[1]) is None
                    or not isinstance(row[2], str) or not row[2] or len(row[2]) > 48
                    or stamp(row[3]) is None or stamp(row[3]) > observed or (row[0], row[1]) in seen):
                return None
            seen.add((row[0], row[1]))
    try:
        signed = {key: item for key, item in context.items() if key != "sha256"}
        if context.get("sha256") != document_digest(signed):
            return None
    except (TypeError, ValueError):
        return None
    return context


def _lineup_check(payload, official, info, stage, opening, live):
    source = _news_source(info, official) or official["schedule_source"]
    sources = (source,)
    if live is None:
        return gates.NewsCheck(info["id"], stage, False, ("basketball_availability_unavailable",), sources)
    baseline = validate_news_baseline(info, info.get("basketball_news_baseline"))
    comparable = bool(baseline and opening and stamp(baseline["observed_at"]) < opening < stamp(live["observed_at"]))
    if info["league"] in MANAGED_EURO_TOTALS:
        players = live["registered_players"]
        if comparable:
            earlier = baseline["registered_players"]
            changed = any(earlier[team]["available"] != roster["available"]
                          or (earlier[team]["starters"] and roster["starters"] and earlier[team]["starters"] != roster["starters"])
                          for team, roster in players.items())
            if changed:
                return gates.NewsCheck(info["id"], stage, False, ("pregame_basketball_availability_changed",), sources)
        confirmed = all(len(roster["starters"]) == 5 for roster in players.values())
        blockers = () if confirmed or comparable else ("basketball_availability_baseline_missing",)
        return gates.NewsCheck(info["id"], stage, not blockers, blockers, sources)
    teams = live["team_ids"]
    lineup = {}
    for group in rows(payload.get("rosters")):
        team = numeric_id(record(group.get("team")).get("id"))
        players = rows(group.get("roster")) or rows(group.get("athletes"))
        starters = {numeric_id(record(item.get("athlete")).get("id")) for item in players if item.get("starter") is True}
        if team in teams and len(starters) == 5 and None not in starters and team not in lineup:
            lineup[team] = starters
    confirmed = set(lineup) == set(teams)
    injuries = {(team, player): status for team, player, status, _ in live["reports"] if status in _FITNESS_RISKS}
    if comparable:
        previous = {(team, player): status for team, player, status, _ in baseline["reports"] if status in _FITNESS_RISKS}
    if comparable and previous != injuries:
        blockers = ("pregame_basketball_availability_changed",)
    elif confirmed and any(player in lineup[team] for team, player in injuries):
        blockers = ("starter_injury_status_conflict",)
    elif comparable or confirmed:
        blockers = ()
    else:
        blockers = ("basketball_availability_baseline_missing",)
    return gates.NewsCheck(info["id"], stage, not blockers, blockers, sources)


def _scope(league, kind, line, side, version):
    nba = league == "nba" and isinstance(version, str) and version in NBA_REPORT_KEYS
    euro_total = league in MANAGED_EURO_TOTALS and version == models.EURO_VERSION and kind == "total"
    if not (nba or euro_total):
        return None
    if kind == "match_winner" and line is None and side is None:
        return (league, kind, None, None, version)
    points = number(line)
    if kind == "total" and side is None and points is not None and points > 0 and points % 1 == 0.5:
        return (league, kind, points, None, version)
    return None


def _verified_model(info, official, now, *, ratings=False):
    key = "nba_ratings_model" if ratings else "model"
    model = record(info.get(key))
    observed = stamp(model.get("observed_at"))
    expected = [official.get(key) for key in ("provider", "id", "home_id", "away_id", "kickoff")]
    names, distributions = model.get("variant_names"), model.get("distributions")
    version = model.get("model_version")
    if ratings:
        cutoff = stamp(model.get("input_cutoff"))
        digest = model.get("input_sha256")
        if (info.get("league") != "nba" or not cutoff or not observed or cutoff > observed
                or not isinstance(digest, str) or not re.fullmatch(r"[0-9a-f]{64}", digest)):
            return None
        expected_variants = {models.NBA_RATINGS_VERSION: list(models.ratings.VARIANT_NAMES)}
    else:
        expected_variants = {models.NBA_VERSION: list(models.nba_model.VARIANT_NAMES),
                             models.EURO_VERSION: ["baseline", "registered-candidate"]}
    if (model.get("fixture_key") != info["id"] or model.get("kickoff") != info["kickoff"]
            or model.get("official_identity") != expected or not observed or not timedelta(0) <= now - observed <= _MODEL_AGE
            or not isinstance(names, list) or not isinstance(distributions, list) or len(names) != len(distributions)
            or not isinstance(version, str) or names != expected_variants.get(version)):
        return None
    if any(not isinstance(values, list) or len(values) != 4 or any(type(value) not in (int, float) or not math.isfinite(value) for value in values)
           or values[1] <= 0 or values[3] <= 0 for values in distributions):
        return None
    if model.get("sha256") != document_digest({key: value for key, value in model.items() if key != "sha256"}):
        return None
    return model


def _fresh_managed_contract(info, market, now):
    observed = stamp(market.get("direct_contract_observed_at"))
    condition, digest = market.get("condition_id"), market.get("contract_digest")
    return (market.get("direct_contract_verified") is True and market.get("fixture_key") == info.get("id")
            and market.get("kickoff") == info.get("kickoff") and observed is not None
            and timedelta(0) <= now - observed <= _MODEL_AGE and numeric_id(market.get("market_id")) is not None
            and isinstance(condition, str) and CONDITION_ID.fullmatch(condition) is not None
            and isinstance(digest, str) and re.fullmatch(r"[\da-f]{64}", digest) is not None)


def _books(markets, clock, deadline):
    tokens = list(dict.fromkeys(option.token_id for market in markets for option in market.options))
    with ThreadPoolExecutor(max_workers=4) as pool:
        chunks = [tokens[index:index + 60] for index in range(0, len(tokens), 60)]
        batches = pool.map(lambda chunk: common._book_batch(chunk, clock, deadline), chunks)
        response = {token: entry for batch in batches for token, entry in batch.items()}
        missing = [token for token in tokens if token not in response][:3]
        response.update(pool.map(lambda token: common._book_single(token, clock, deadline), missing))
    return response


def _parsed_book(market, option, observed):
    raw, received = observed
    if not isinstance(raw, dict) or raw.get("asset_id") != option.token_id or raw.get("market") != market.condition_id or not received:
        return None
    try:
        book = common.pm._parse_order_book(option.token_id, dict(raw))
    except (TypeError, ValueError, common.pm._MarketRejected):
        return None
    at = book.book_observed_at
    if at is None or not timedelta(0) <= received - at <= common.BOOK_AGE:
        return None
    asks = [(level.price, level.size) for level in book.asks if level.size > 0]
    bid = next((level.price for level in book.bids if level.size > 0), None)
    ask = asks[0][0] if asks else None
    if (ask is not None and not 0 < ask < 1 or bid is not None and not 0 < bid < 1
            or ask is not None and bid is not None and bid >= ask):
        return None
    midpoint = (bid + ask) / 2 if ask is not None and bid is not None else None
    snapshot = paper_pricing.book_evidence(raw, token_id=option.token_id, condition_id=market.condition_id,
                                          observed_at=at) if ask is not None else None
    if snapshot is not None:
        snapshot.update(getattr(raw, "response_reference", {"book_response_sha256": None, "book_response_index": None}))
    return {"asks": asks, "bid": bid, "ask": ask, "midpoint": midpoint, "at": at, "received": received,
            "displayed_book": snapshot}


def _two_side_price(market, parsed):
    books = [parsed.get(option.token_id) for option in market.options]
    if (any(book is None or book["midpoint"] is None for book in books)
            or abs(books[0]["at"] - books[1]["at"]) > common.BOOK_AGE):
        return {}
    probabilities = [book["midpoint"] for book in books]
    total = sum(probabilities)
    return {option.token_id: p / total for option, p in zip(market.options, probabilities)} if 0.90 <= total <= 1.10 else {}


def _ordered_markets(markets, model):
    targets = {"total": model.get("expected_total", 200), "spread": model.get("expected_margin", 0)} if model else {"total": 200, "spread": 0}
    first, remaining = [], []
    for kind in ("match_winner", "total", "spread"):
        options = sorted((market for market in markets if market.kind == kind), key=lambda market: (
            market.scope != EXPLICIT_OT, abs((market.line or 0) - targets.get(kind, 0)), int(market.id)))
        first.extend(options[:3])
        remaining.extend(options[3:])
    return first + remaining


def _liquidity(raw):
    value = number(raw.get("liquidityNum"))
    return number(raw.get("liquidity")) if value is None else value


def _candidate(info, market, option, book, model, news, now, cutoff, raw, *, paper=False):
    if book is None or not book["asks"] or not timedelta(0) <= now - book["at"] <= common.BOOK_AGE:
        return None
    fee = common._fee_rate(raw)
    prediction = models.quote(model, market.kind, market.line, option.side)
    if fee is None or prediction is None:
        return None
    if paper:
        if "displayed_book" in book and book["displayed_book"] is None:
            return None
        gate = paper_pricing.evaluate_candidate(prediction, book["asks"], news=news, fee_rate=fee)
        if gate is None:
            return None
    else:
        liquidity = _liquidity(raw)
        if liquidity is None or liquidity < 0:
            return None
        gate = gates.evaluate_candidate(prediction, book["asks"], gamma_liquidity=liquidity, news=news, fee_rate=fee)
    return gate, fee, prediction, min(cutoff, book["at"] + common.BOOK_AGE)


def _market_direct(market_id, clock, deadline):
    if numeric_id(market_id) is None:
        return None, None
    return _get_safe(f"{GAMMA}/markets/{market_id}", deadline, clock)


def _observation(info, market, option, book, model, prediction, implied, raw, reasons, *, paper=False):
    payload = market.document() | {"fixture_key": info["id"], "league": info["league"], "kickoff": info["kickoff"],
                                  "event_id": market.event_id, "event_slug": market.event_slug, "token_id": option.token_id,
                                  "outcome": option.outcome, "side": option.side, "direction": option.label,
                                  "fee_rate": common._fee_rate(raw),
                                  "market_probability": implied.get(option.token_id), "reasons": reasons}
    official = record(info.get("basketball_official"))
    if official:
        payload["independent_fixture"] = official
    if prediction:
        payload.update({"model_probability": prediction["model_median"], "variants": prediction["qs_variants"],
                        "model_version": model.get("model_version"), "model_digest": model.get("sha256")})
    if paper:
        payload["price_basis"] = paper_pricing.PRICE_BASIS
    else:
        payload["gamma_liquidity"] = _liquidity(raw)
    if book is not None:
        payload.update({"best_bid": book["bid"], "best_ask": book["ask"], "book_observed_at": utc_iso(book["at"]),
                        "book_received_at": utc_iso(book["received"])})
        if paper:
            payload["entry_price"] = paper_pricing.best_ask(book["asks"])
            payload.update(book.get("displayed_book") or {})
        else:
            walk = gates.walk_book(book["asks"])
            payload.update({"near_two_cent_depth": walk.depth_near2c, "depth_filled_usd": walk.filled_notional,
                            "entry_price": walk.vwap if walk.filled else None})
    return payload


def _watch(fixture, reason, **extra):
    return {"status": "watch", "reason_code": reason, "text": f"{fixture['home']} 对 {fixture['away']}｜篮球观察", **extra}


def _skip(reason, moved=None):
    output = {"status": "skip", "reason_code": reason, "text": ""}
    if moved:
        output["moved_kickoff"] = moved
    return output


def review(info: dict, now: datetime, stage: str) -> dict:
    """Evaluate both sides on the identical market line and preserve all refusals."""
    kickoff = stamp(info.get("kickoff"))
    if now.utcoffset() is None or kickoff is None or stage not in {"advance", "t90", "t30", "safety", "forward", "closing"}:
        return _skip("invalid_review")
    if now >= kickoff:
        return _skip("at_or_after_kickoff")
    if info.get("state") in {"cancelled", "postponed", "started"}:
        return _skip(info["state"])
    if info.get("league") not in RESEARCH_LEAGUES:
        return _watch(info, "unsupported_league")
    clock = common._clock(now.astimezone(UTC))
    frozen = record(info.get("basketball_official"))
    deadline = time.monotonic() + min(_MAX_REVIEW, (kickoff - now).total_seconds())
    with ThreadPoolExecutor(max_workers=2) as pool:
        listing = pool.submit(_fixture_markets, info, clock, deadline)
        schedule = pool.submit(_official_summary, info, frozen, clock, deadline) if frozen else None
        state, moved, markets, listing_partial = listing.result()
        official, summary = schedule.result() if schedule else (None, None)
    if state in {"cancelled", "postponed", "started"}:
        return _skip(state, moved)
    if clock() >= kickoff:
        return _skip("at_or_after_kickoff")
    if official and official["state"] in {"final", "started", "cancelled", "postponed"}:
        return _skip("started" if official["state"] == "final" else official["state"])
    if official and (official["kickoff"] != frozen.get("kickoff") or abs(stamp(official["kickoff"]) - kickoff) > _TIP_TOLERANCE):
        return _skip("postponed")
    effective_tip = min(kickoff, stamp(official["kickoff"])) if official else kickoff
    if clock() >= effective_tip:
        return _skip("at_or_after_kickoff")
    official = official if official and official["state"] == "scheduled" else None
    working = dict(info, basketball_official=official, basketball_contracts=[market.document() for market in markets])
    model = _verified_model(working, official, clock()) if official else None
    comparison_model = _verified_model(working, official, clock(), ratings=True) if official and info["league"] == "nba" else None
    news_snapshot = _news_snapshot(summary, official, info) if official else None
    updates = {}
    if (stage in {"advance", "t90"} and clock() < kickoff - timedelta(minutes=30) and news_snapshot
            and validate_news_baseline(working, working.get("basketball_news_baseline")) is None):
        updates["basketball_news_baseline"] = news_snapshot
    extra = {"updated_fixture": {key: value for key, value in (working | updates).items() if not key.startswith("_")}}
    if updates:
        extra["fixture_update"] = updates
    if not markets:
        return _watch(info, "event_unavailable" if listing_partial else "markets_unavailable", coverage_gap=listing_partial, **extra)
    if stage in {"advance", "safety"}:
        return _watch(info, "advance" if official else "independent_fixture_missing", coverage_gap=official is None, **extra)

    paper_window = {"t90": 90, "t30": 30}.get(stage)
    paper_review = paper_window is not None
    opening = kickoff - timedelta(minutes=paper_window) if paper_window else None
    cutoff = min(opening + timedelta(minutes=10), effective_tip) if opening else effective_tip
    paper_time = bool(opening and opening <= now < cutoff)
    if stage == "forward" and not kickoff - timedelta(minutes=30) <= now < kickoff - timedelta(minutes=20):
        return _watch(info, "forward_capture_window_closed", **extra)
    if stage == "closing" and not effective_tip - timedelta(minutes=3) <= now < effective_tip:
        return _watch(info, "closing_capture_window_closed", **extra)
    scopes = info.get("_paper_scopes", ())
    news = _lineup_check(summary, official, working, stage, opening, news_snapshot) if official else None
    ordered = _ordered_markets(markets, model or comparison_model)
    target_ids = set(info.get("_forward_market_ids", ()))
    if target_ids:
        ordered.sort(key=lambda market: market.id not in target_ids)
    kept = ordered[:96]
    reference_markets = [market for market in kept if market.scope == EXPLICIT_OT and (market.id in target_ids
                         or (market.kind == "total" and info["league"] in {"bkbbl", "bkeurocup", "nba"})
                         or (market.kind == "match_winner" and info["league"] == "nba"))][:24]
    with ThreadPoolExecutor(max_workers=10) as pool:
        book_task = pool.submit(_books, kept, clock, deadline)
        direct = {market.id: pool.submit(_market_direct, market.id, clock, deadline) for market in reference_markets}
        response = book_task.result()
        direct = {key: task.result() for key, task in direct.items()}
    current = clock()
    if current >= effective_tip:
        return _skip("at_or_after_kickoff")
    parsed = {option.token_id: _parsed_book(market, option, response.get(option.token_id, (None, None)))
              for market in kept for option in market.options}
    discovered = {numeric_id(item["market_id"]): item for item in rows(info.get("basketball_contracts"))
                  if _fresh_managed_contract(info, item, current)} if info["league"] in MANAGED_EURO_TOTALS else {}
    signals, observations, candidates = [], [], []
    for market in kept:
        market_model = model
        scope = _scope(info["league"], market.kind, market.line, market.team_side, model["model_version"]) if model else None
        if comparison_model and paper_time:
            ratings_scope = _scope(info["league"], market.kind, market.line, market.team_side, comparison_model["model_version"])
            if ratings_scope in scopes:
                market_model, scope = comparison_model, ratings_scope
        implied = _two_side_price(market, parsed)
        comparison = direct.get(market.id)
        directly_verified = False
        if comparison:
            counterpart = _contract(working, comparison[0], market.event_id, market.event_slug)
            directly_verified = counterpart is not None and counterpart.terms == market.terms
        discovery_terms_verified = (info["league"] not in MANAGED_EURO_TOTALS
                                    or record(discovered.get(market.id)).get("contract_digest") == market.terms)
        for option in market.options:
            book = parsed.get(option.token_id)
            if book and (not timedelta(0) <= current - book["at"] <= common.BOOK_AGE or book["received"] >= effective_tip):
                book = None
            prediction = models.quote(market_model, market.kind, market.line, option.side) if market_model else None
            reasons = []
            if official is None:
                reasons.append("independent_fixture_missing")
            if market_model is None:
                reasons.append("model_history_partial" if info.get("model_status") == "model_history_partial" else "model_unavailable")
            if market.scope != EXPLICIT_OT:
                reasons.append("overtime_rule_unverified")
            if scope is None or scope not in scopes:
                reasons.append("research_only")
            elif not discovery_terms_verified:
                reasons.append("scanned_contract_identity_unverified")
            if not paper_time:
                reasons.append("outside_paper_window")
            if not implied:
                reasons.append("two_sided_price_unavailable")
            if book is None:
                reasons.append("book_unavailable")
            screened = (_candidate(info, market, option, book, market_model, news, current, cutoff, market.raw,
                                   paper=paper_review) if market_model else None)
            if screened:
                reasons.extend(screened[0].decision.failed)
                if news and not news.concordant:
                    reasons.extend(news.blockers)
            elif book and market_model:
                reasons.append("fee_or_quote_unverified" if paper_review else "fee_depth_or_liquidity_unverified")
            if comparison and not directly_verified:
                reasons.append("direct_contract_unverified")
            observation = _observation(working, market, option, book, market_model, prediction, implied,
                                       comparison[0] if directly_verified else market.raw, reasons, paper=paper_review)
            observation["direct_contract_verified"] = directly_verified
            shadow = models.quote(comparison_model, market.kind, market.line, option.side) if comparison_model else None
            if shadow is not None and market_model is not comparison_model:
                observation["shadow_predictions"] = {comparison_model["model_version"]: {
                    "model_probability": shadow["model_median"], "variants": shadow["qs_variants"],
                    "model_digest": comparison_model["sha256"], "observed_at": comparison_model["observed_at"],
                    "input_cutoff": comparison_model["input_cutoff"],
                }}
            if news_snapshot:
                observation["availability_evidence_sha256"] = news_snapshot["sha256"]
            observations.append(observation)
            if (paper_time and implied and scope in scopes and discovery_terms_verified and market.scope == EXPLICIT_OT and screened
                    and screened[0].decision.passed and current < screened[3]):
                candidates.append((market, option, book, implied, market_model))
    if candidates:
        unique = {market.id: market for market, _, _, _, _ in candidates if market.id not in direct}
        with ThreadPoolExecutor(max_workers=8) as pool:
            direct.update(dict(zip(unique, pool.map(lambda key: _market_direct(key, clock, deadline), unique))))
        for market, option, book, implied, market_model in candidates:
            raw, _ = direct[market.id]
            verified = _contract(working, raw, market.event_id, market.event_slug)
            if verified is None or verified.terms != market.terms:
                continue
            gate_result = _candidate(info, market, option, book, market_model, news, clock(), cutoff, raw, paper=True)
            if not gate_result:
                continue
            gate, fee, prediction, expiry = gate_result
            if not gate.decision.passed or clock() >= expiry:
                continue
            signal = _observation(working, market, option, book, market_model, prediction, implied, raw, [], paper=True)
            signal.update({"price": gate.entry_price, "valid_until": utc_iso(expiry), "net_edge": gate.exec_edge,
                           "conservative_probability": min(prediction["qs_variants"]),
                           "direct_contract_verified": True,
                           "availability_evidence_sha256": news_snapshot["sha256"],
                           "adjusted_edge": gate.exec_edge_haircut, "worst_edge": gate.worst_variant_edge,
                           "fee_per_share": gates.fee_cost(gate.entry_price, fee),
                           "url": f"https://polymarket.com/event/{market.event_slug}/{market.raw['slug']}"})
            signals.append(signal)
    if clock() >= effective_tip:
        return _skip("at_or_after_kickoff")
    extra.update({"signals": [], "observations": observations, "partial_books": listing_partial or len(kept) < len(ordered),
                  "market_count": len(markets)})
    if not signals:
        if official is None:
            reason = "independent_provider_unavailable" if info["league"] not in INDEPENDENT_LEAGUES else "independent_fixture_missing"
        elif not (model or comparison_model):
            reason = "model_history_partial" if info.get("model_status") == "model_history_partial" else "model_unavailable"
        elif not scopes:
            reason = "research_only"
        elif paper_window and not paper_time:
            reason = "opening_pending" if now < opening else "late_review"
        elif news and not news.concordant:
            reason = news.blockers[0]
        elif all(book is None for book in parsed.values()):
            reason = "books_unavailable"
        else:
            reason = "thresholds_unmet"
        return _watch(info, reason, coverage_gap=reason in {"independent_provider_unavailable", "independent_fixture_missing", "books_unavailable", "model_history_partial", "model_unavailable", "basketball_availability_unavailable", "basketball_availability_baseline_missing"}, **extra)
    signals.sort(key=common._paper_signal_rank)
    best = signals[0]
    text = f"{info['home']} 对 {info['away']}｜{best['direction']}，最优卖价 {best['price'] * 100:.1f}¢，计费后优势 {best['net_edge']:+.1%}。"
    return {**extra, "status": "paper", "reason_code": "qualified", "text": text, "signal": best,
            "signals": signals, "valid_until": best["valid_until"]}


def result(info: dict, signal: dict, now: datetime) -> dict | None:
    """Reconcile a frozen strict contract with its official final and exchange payout."""
    submitted = record(signal)
    kickoff = stamp(info.get("kickoff"))
    saved = record(submitted.get("independent_fixture"))
    market_id = numeric_id(submitted.get("market_id"))
    if (now.utcoffset() is None or kickoff is None or now <= kickoff or market_id is None or not saved
            or submitted.get("settlement_scope") != EXPLICIT_OT
            or submitted.get("fixture_key") not in {None, info.get("id")}):
        return None
    event_id = numeric_id(submitted.get("event_id"))
    try:
        registered = basketball_market_references(info)
    except ValueError:
        return None
    explicit = [ref for ref in rows(info.get("events")) if numeric_id(ref.get("id")) == event_id]
    if len(explicit) > 1:
        return None
    # Older scans could enter a uniquely listed supplementary event before a parent was required for new quotes.
    base = info.get("base_slug")
    if not registered and isinstance(base, str) and explicit and explicit[0].get("slug") == base + "-more-markets":
        registered = explicit
    reference = next((ref for ref in registered if ref["id"] == event_id), None)
    if reference is None or submitted.get("event_slug", reference["slug"]) != reference["slug"]:
        return None
    clock = common._clock(now.astimezone(UTC))
    deadline = time.monotonic() + 12
    with ThreadPoolExecutor(max_workers=2) as pool:
        direct = pool.submit(_market_direct, market_id, clock, deadline)
        score = pool.submit(_official_summary, info, saved, clock, deadline)
        raw, _ = direct.result()
        official, _ = score.result()
    if not official or not raw or not (source_tip := stamp(official.get("kickoff"))) or not (market_tip := stamp(raw.get("gameStartTime"))):
        return None
    frozen_source_tip = stamp(saved.get("kickoff"))
    if frozen_source_tip is None or (source_tip != frozen_source_tip) != (market_tip != kickoff):
        return None
    revised = dict(info, kickoff=utc_iso(market_tip))
    if _match(revised, [official]) is None:
        return None
    market = _contract(revised, raw, event_id, reference["slug"], terminal=True, frozen_kickoff=info["kickoff"])
    if (market is None or market.id != market_id or market.scope != EXPLICIT_OT or submitted.get("contract_digest") != market.terms
            or submitted.get("condition_id") != market.condition_id or submitted.get("market_kind") != market.kind
            or submitted.get("line") != market.line or submitted.get("team_side") != market.team_side):
        return None
    indices = [index for index, option in enumerate(market.options)
               if submitted.get("token_id") == option.token_id and submitted.get("outcome") == option.outcome
               and submitted.get("side") == option.side]
    terminal = _terminal(raw, clock())
    if len(indices) != 1 or not terminal or _payout(market, official, terminal[1]) != terminal[0]:
        return None
    prices, resolved = terminal
    if prices != [0.5, 0.5] and resolved <= max(kickoff, source_tip, market_tip):
        return None
    selected = prices[indices[0]]
    final = official["state"] == "final"
    home_score, away_score = official.get("home_score"), official.get("away_score")
    evidence = market.document() | {
        "official_fixture": official, "gamma_terminal_prices": prices, "selected_token": submitted["token_id"],
        "selected_payout": selected, "outcome_order": [option.outcome for option in market.options],
        "token_order": [option.token_id for option in market.options], "official_overtime": official.get("overtime"),
        "final_total": home_score + away_score if final else None, "final_margin": home_score - away_score if final else None,
        "source_url": f"{GAMMA}/markets/{market_id}", "verified_at": utc_iso(clock()),
        "resolution_source": raw["resolutionSource"], "market_closed_at": utc_iso(resolved),
        "entry_market_kickoff": info["kickoff"], "settled_market_kickoff": utc_iso(market_tip),
    }
    return {"result": {1.0: "win", 0.0: "loss", 0.5: "split"}[selected],
            "resolved_at": utc_iso(resolved), "evidence": evidence}
