"""Registered basketball scan routines from basketball_feed."""
from __future__ import annotations
import time
from . import market_data as common, models
from ..basketball_study.research import (
    EXPLICIT_OT,
    GAMMA,
    INDEPENDENT_LEAGUES,
    _SCHEDULE_AGE,
    _approved_nba_families,
    _contract,
    _espn_board,
    _get_safe,
    _nba_games,
    _provider_board,
    _retain_finals,
)
from ..sports_settlement.basketball import (
    LEAGUES,
    MANAGED_EURO_TOTALS,
    RESEARCH_LEAGUES,
    SPORT_TAG,
    _event_identity,
    _fixture_markets,
    _fresh_managed_contract,
    _market_direct,
    _match,
    _scope,
    _verified_model,
)
from .market_data import clean_label, numeric_id, record, rows, stamp, utc_iso
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from polymarket_alpha_lab.papersim import espn_nba
from urllib.parse import urlencode


EXTRA_TAGS = {"nba": "745", "wnba": "100254", "cbb": "101178", "nbasl": "105577", "euroleague": "102669"}


def _league_registry(registry):
    return {code: item for code, item in registry.items()
            if SPORT_TAG in common._tags(item.get("tags")) or code in EXTRA_TAGS
            or code in LEAGUES or code.startswith("bk") or "basketball" in str(item.get("name", "")).lower()}


def _gamma_lane(tag, begin, end, clock, deadline):
    result, pages, cursor = {}, 0, None
    page_size, page_cap = 50, 60
    params = {"tag_id": tag, "active": "true", "closed": "false", "include_markets": "false",
              "order": "endDate", "ascending": "true", "limit": page_size,
              "end_date_min": utc_iso(begin), "end_date_max": utc_iso(end)}
    error = "page_cap"
    while pages < page_cap and time.monotonic() < deadline:
        query = params if cursor is None else params | {"after_cursor": cursor}
        url = GAMMA + "/events/keyset?" + urlencode(query)
        payload, _ = _get_safe(url, deadline, clock)
        data = record(payload).get("events")
        if not isinstance(data, list) or len(data) > page_size:
            error = "event_page_unavailable" if payload is None else "invalid_event_page"
            break
        parsed = {str(row["id"]): row for row in rows(data) if numeric_id(row.get("id"))}
        if len(parsed) != len(data) or result.keys() & parsed.keys():
            error = "duplicate_or_invalid_event"
            break
        result.update(parsed)
        pages += 1
        next_cursor = payload.get("next_cursor")
        if next_cursor in (None, ""):
            error = None
            break
        if not isinstance(next_cursor, str) or len(next_cursor) > 4096 or next_cursor == cursor or not data:
            error = "invalid_event_cursor"
            break
        cursor = next_cursor
    return result, {"tag": tag, "pages": pages, "rows": len(result), "partial": error is not None, "error": error}


def _collect_events(now, end, clock, deadline, cache):
    previous = record(cache.get("registry"))
    observed = stamp(previous.get("observed_at"))
    registry = previous.get("entries") if observed and timedelta(0) <= now - observed <= timedelta(hours=6) else None
    registry_error = None
    if not isinstance(registry, dict):
        data, at = _get_safe(GAMMA + "/sports", deadline, clock)
        if isinstance(data, list) and data and any(item.get("sport") == "nba" for item in rows(data)):
            registry = _league_registry({item["sport"]: item for item in rows(data) if isinstance(item.get("sport"), str)})
            cache["registry"] = {"observed_at": utc_iso(at), "entries": registry}
        else:
            registry = record(previous.get("entries"))
            registry_error = "basketball_registry_unavailable"
    missing_from_general = {code: numeric_id(item.get("primaryTagId")) for code, item in registry.items()
                            if SPORT_TAG not in common._tags(item.get("tags"))}
    tags = {SPORT_TAG, *(tag for tag in (EXTRA_TAGS | missing_from_general).values() if tag)}
    start = now - timedelta(hours=8)
    finish = end + timedelta(hours=36)
    windows = []
    while start < finish:
        boundary = min(finish, start + timedelta(hours=48))
        windows.append((start, boundary))
        start = boundary
    with ThreadPoolExecutor(max_workers=12) as pool:
        requests = [(tag, pool.submit(_gamma_lane, tag, lo, hi, clock, deadline))
                    for tag in sorted(tags) for lo, hi in windows]
        tagged, listings, lanes = {}, {}, defaultdict(list)
        for tag, job in requests:
            available, stats = job.result()
            for event_id, event in available.items():
                if event_id not in listings:
                    listings[event_id] = event
                tagged.setdefault(event_id, set()).add(tag)
            lanes[tag].append(stats)
    source = {tag: {"pages": sum(segment["pages"] for segment in segments),
                    "partial": any(segment["partial"] for segment in segments),
                    "errors": [segment["error"] for segment in segments if segment["error"]]}
              for tag, segments in lanes.items()}
    source["registry"] = {"rows": len(registry), "partial": registry_error is not None, "error": registry_error}
    return listings, tagged, registry, source


def _identities(listings, tagged, registry, start, end):
    families = defaultdict(list)
    rejected = 0
    for event_id, event in listings.items():
        start_time = stamp(event.get("startTime"))
        if start_time is None or not start <= start_time < end:
            continue
        item = _event_identity(event, tagged[event_id], registry)
        if item is None:
            rejected += 1
            continue
        families[(item["league"], item["base_slug"])].append(item)
    stable = {}
    conflicts = set()
    for (league, base_slug), family in families.items():
        family.sort(key=lambda value: (value["slug"] != base_slug, value["slug"] != base_slug + "-more-markets",
                                       len(value["slug"]), value["id"]))
        primary = family[0]
        ids = {item["game_id"] for item in family if item["game_id"] is not None}
        if len(ids) > 1:
            rejected += len(family)
            continue
        game_id = next(iter(ids), None)
        root_event_id = primary["id"] if primary["slug"] == base_slug else primary["parent_id"]
        key = f"gamma:basketball:{league}:{game_id or root_event_id or base_slug}"
        related = [item for item in family if item["kickoff"] == primary["kickoff"]
                   and all(common._same_gamma_team(item[side], primary[side]) for side in ("home", "away"))]
        rejected += len(family) - len(related)
        if not related:
            continue
        fixture = {"id": key, "sport": "basketball", "game_id": game_id, "base_slug": base_slug,
                   "slug": base_slug, "root_event_id": root_event_id, "kickoff": primary["kickoff"],
                   "state": primary["state"], "league": league, "league_name": primary["league_name"],
                   "highlight": league in {"nba", "euroleague"} or primary["featured"],
                   "watch": league in RESEARCH_LEAGUES and primary["state"] == "scheduled",
                   "events": [{"id": item["id"], "slug": item["slug"]} for item in related]}
        for side in ("home", "away"):
            team = primary[side]
            fixture[side] = clean_label(team.get("name"))
            fixture[f"{side}_id"] = numeric_id(team.get("id"))
            fixture[f"{side}_alias"] = clean_label(team.get("alias"))
            fixture[f"{side}_abbr"] = clean_label(team.get("abbreviation"))
        other = stable.get(key)
        if other is not None:
            # A conflicting identity is excluded until the next authoritative scan.
            fields = ("home_id", "away_id", "home", "away", "kickoff", "base_slug")
            if any(fixture[name] != other[name] for name in fields):
                conflicts.add(key)
                rejected += 1
        stable[key] = fixture
    return [item for key, item in sorted(stable.items(), key=lambda pair: (pair[1]["kickoff"], pair[0]))
            if key not in conflicts], rejected


def _cache_boards(cache, now, end, fixtures, clock, deadline):
    nba_days = cache.setdefault("nba_boards", {})
    boards = cache.setdefault("boards", {})
    days = {stamp(item["kickoff"]).astimezone(models.ET).date() for item in fixtures if item["league"] == "nba"}
    year = int(models.nba_season(now).split("-")[0])
    leagues = {item["league"] for item in fixtures} & (INDEPENDENT_LEAGUES - {"nba"})

    def stale(value):
        last = stamp(record(value).get("observed_at"))
        return not last or not timedelta(0) <= now - last <= _SCHEDULE_AGE

    with ThreadPoolExecutor(max_workers=10) as pool:
        pending = [(day.isoformat(), nba_days, pool.submit(_espn_board, day, clock, deadline))
                   for day in sorted(days) if stale(nba_days.get(day.isoformat()))]
        pending.extend((league, boards, pool.submit(_provider_board, league, year, clock, deadline))
                       for league in sorted(leagues) if stale(boards.get(league)))
        errors = []
        for key, target, job in pending:
            board = job.result()
            if board:
                target[key] = board
                if target is boards:
                    _retain_finals(cache, key, board, year)
            else:
                errors.append(key)
    earliest = now.astimezone(models.ET).date() - timedelta(days=10)
    # A historical NBA board remains cached until its normalized games are stored.
    for key in list(nba_days):
        if key < earliest.isoformat() and key <= cache.get("nba_research_frontier", ""):
            del nba_days[key]
    return errors


def _independent(info, cache, now):
    league = info["league"]
    if league == "nba":
        day = stamp(info["kickoff"]).astimezone(models.ET).date().isoformat()
        board = record(record(cache.get("nba_boards")).get(day))
    else:
        board = record(record(cache.get("boards")).get(league))
    observed = stamp(board.get("observed_at"))
    if observed is None or not timedelta(0) <= now - observed <= timedelta(minutes=25):
        return None
    matched = _match(info, board.get("fixtures", []))
    return (matched | {"schedule_source": board["url"], "schedule_observed_at": board["observed_at"]}) if matched else None


def _nba_total_targets(request, by_id, by_slug):
    from urllib.parse import parse_qs, urlsplit

    if request.get("method") != "GET" or request.get("body") is not None:
        return set()
    url = request.get("url", "")
    if not isinstance(url, str) or not url.startswith(GAMMA + "/markets"):
        return set()
    parts = urlsplit(url)
    if parts.fragment:
        return set()
    if not parts.query:
        if parts.path.startswith("/markets/slug/"):
            slug = parts.path.removeprefix("/markets/slug/")
            return {by_slug[slug]} if slug in by_slug else set()
        market_id = parts.path.removeprefix("/markets/")
        return {market_id} if market_id in by_id else set()
    if parts.path != "/markets":
        return set()
    try:
        query = parse_qs(parts.query, keep_blank_values=True, max_num_fields=80, strict_parsing=True)
    except ValueError:
        return set()
    if not query.keys() <= {"closed", "active", "limit", "slug", "id"} or ("id" in query) == ("slug" in query):
        return set()
    if "id" in query:
        return by_id.keys() & query["id"]
    return {by_slug[slug] for slug in query["slug"] if slug in by_slug}


def _same_nba_total_event(info, market, raw):
    from polymarket_alpha_lab.papersim.basketball_study.public_data import _gamma_state

    if raw.get("gameId") is not None and numeric_id(raw["gameId"]) != numeric_id(info.get("game_id")):
        return False
    if "events" not in raw:
        return True  # The retained market ID, slug, condition, tip, sides and terms must still match.
    attached = [event for event in rows(raw["events"])
                if numeric_id(event.get("id")) == market.event_id or event.get("slug") == market.event_slug]
    if len(attached) != 1:
        return False
    event = attached[0]
    if numeric_id(event.get("id")) != market.event_id or event.get("slug") != market.event_slug:
        return False
    if event.get("gameId") is not None and numeric_id(event["gameId"]) != numeric_id(info.get("game_id")):
        return False
    if event.get("startTime") is not None and stamp(event["startTime"]) != stamp(info["kickoff"]):
        return False
    return (event.get("active") is not False and event.get("closed") is not True and event.get("archived") is not True
            and _gamma_state(event) == "scheduled")


def _retained_nba_total_proofs(originals, pending, clock, deadline):
    from polymarket_alpha_lab.papersim.sports_settlement.basketball import _MODEL_AGE

    ids = Counter(market.id for _, market, _ in pending)
    slugs = Counter(market.raw["slug"] for _, market, _ in pending)
    by_id = {market.id: (info, market, doc) for info, market, doc in pending
             if ids[market.id] == 1 and slugs[market.raw["slug"]] == 1}
    by_slug = {market.raw["slug"]: key for key, (_, market, _) in by_id.items()}
    end = clock()
    latest = {}
    for ref, receipt in originals.gamma_near(end - _MODEL_AGE, end + timedelta(microseconds=1)):
        for key in _nba_total_targets(receipt["request"], by_id, by_slug):
            observed = stamp(ref["received_at"])
            if key not in latest or observed > latest[key][0]:
                latest[key] = (observed, ref)
            elif observed == latest[key][0]:
                latest[key] = (observed, None)  # Conflicting or non-unique acquisition clock.
    proofs = []
    for key, (observed, ref) in latest.items():
        if time.monotonic() >= deadline:
            break
        if ref is None:
            continue
        info, market, document = by_id[key]
        receipt, payload = originals.response(ref)
        if key not in _nba_total_targets(receipt["request"], by_id, by_slug):
            continue
        # The newest exact request governs, even if it returned no matching market or the terms changed.
        if "?" in receipt["request"]["url"]:
            candidates = rows(payload)
        else:
            candidates = [record(payload)]
        matches = [raw for raw in candidates if numeric_id(raw.get("id")) == key or raw.get("slug") == market.raw["slug"]]
        if len(matches) != 1 or not _same_nba_total_event(info, market, matches[0]):
            continue
        counterpart = _contract(info, matches[0], market.event_id, market.event_slug)
        if counterpart is None or counterpart.terms != market.terms:
            continue
        proof = {"direct_contract_verified": True, "direct_contract_observed_at": utc_iso(observed),
                 "direct_contract_body_sha256": ref["sha256"], "direct_contract_receipt_sha256": ref["receipt_sha256"],
                 "fixture_key": info["id"], "kickoff": info["kickoff"]}
        now = clock()
        if now < stamp(info["kickoff"]) and _fresh_managed_contract(info, document | proof, now):
            proofs.append((document, proof))
    return proofs


def _verify_nba_totals(pending, clock, deadline):
    if not pending or time.monotonic() >= deadline:
        return 0
    from contextlib import closing
    from os import environ
    from pathlib import Path
    root = environ.get("PAL_PREDICTION_STUDY_ROOT")
    if not root:
        if not environ.get("PAL_PG_DATABASE") or not environ.get("PAL_PG_ROLE"):
            return 0
        root = Path(environ.get("XDG_DATA_HOME", Path.home() / ".local/share")) / "polymarket-alpha-lab/euro-soccer"
    root = Path(root)
    if not root.is_absolute() or not (root / ".local/postgres/instance.json").is_file():
        return 0
    try:
        from polymarket_alpha_lab.papersim.sports_focus_archive import Originals
        from polymarket_alpha_lab.papersim import store_psycopg as native

        driver_error = native.driver_error_type()
    except ImportError:
        return 0
    try:
        with closing(native.connect_managed(root)) as study, study.transaction():
            study.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
            study.execute("SET LOCAL statement_timeout='2s'")
            verified = _retained_nba_total_proofs(Originals(study), pending, clock, deadline)
    except (driver_error, native.PapersimStoreError, ImportError, OSError, ValueError, TypeError, KeyError):
        return 0
    for document, proof in verified:
        document.update(proof)
    return len(verified)


def discover(now: datetime, hours: int = 72, source_cache: dict | None = None, *, managed_scopes=()) -> tuple[list[dict], dict]:
    """Return every discoverable basketball game and bounded source diagnostics."""
    if now.utcoffset() is None or type(hours) is not int or not 1 <= hours <= 168:
        raise ValueError("basketball discovery requires an aware clock and a 1–168 hour horizon")
    now = now.astimezone(UTC)
    end, clock = now + timedelta(hours=hours), common._clock(now)
    cache = dict(source_cache or {})
    deadline = time.monotonic() + 38
    listings, tagged, registry, sources = _collect_events(now, end, clock, deadline, cache)
    fixtures, rejected = _identities(listings, tagged, registry, now, end)
    errors = _cache_boards(cache, now, end, fixtures, clock, deadline)
    snapshot = None
    games = _nba_games(cache, now)
    if games:
        try:
            snapshot = models.nba_snapshot(games, models.nba_season(now), now)
        except (ValueError, KeyError, espn_nba.EspnNbaError):
            errors.append("nba_snapshot_invalid")
    ratings_history, ratings_days, ratings_failures = [], {}, 0
    if snapshot is not None:
        try:
            ratings_history = models.nba_ratings_history(games, models.nba_season(now), cache.get("nba_prior_final_games"))
        except (OSError, KeyError, TypeError, ValueError):
            ratings_failures += 1
    report = record(cache.get("research_report"))
    nba_families = _approved_nba_families(report, now)
    managed = _managed_totals(managed_scopes)
    managed_leagues = {scope[0] for scope in managed}
    for fixture in fixtures:
        league = fixture["league"]
        official = _independent(fixture, cache, clock()) if league in INDEPENDENT_LEAGUES else None
        if official:
            fixture["basketball_official"] = official
            fixture["fixture_id"] = f"{official['provider']}:{official['id']}"
            if official["state"] in {"cancelled", "postponed", "started", "final"}:
                fixture["state"] = "started" if official["state"] == "final" else official["state"]
        projection = None
        comparison = None
        if official and official["state"] == "scheduled":
            try:
                projection = models.forecast(fixture, official, cache, now, snapshot)
            except (OSError, KeyError, ValueError, espn_nba.EspnNbaError):
                errors.append(f"{league}:model_input_unavailable")
            if league == "nba" and ratings_history:
                try:
                    comparison = models.nba_ratings_forecast(fixture, official, ratings_history, now, ratings_days)
                except (KeyError, TypeError, ValueError):
                    ratings_failures += 1
                else:
                    if comparison is not None:
                        fixture["nba_ratings_model"] = comparison
        if projection:
            fixture["model"] = projection
        if projection or comparison:
            admitted = league == "nba" and any(value and value["model_version"] in nba_families
                                                for value in (projection, comparison))
            fixture["model_status"] = "paper_gate_passed" if admitted else "research_only"
        else:
            history_bbl = record(cache.get("bbl_training"))
            fixture["model_status"] = "model_history_partial" if official and league == "bkbbl" and history_bbl.get("complete") is not True else "model_unavailable" if official else (
                "independent_fixture_missing" if league in INDEPENDENT_LEAGUES else
                "independent_provider_unavailable" if league in RESEARCH_LEAGUES else "unsupported_league")
        fixture["reason"] = fixture["model_status"]
    if (nba_families or managed) and time.monotonic() < deadline:
        eligible = [item for item in fixtures if item["model_status"] == "paper_gate_passed"
                    or (item["league"] in managed_leagues and record(item.get("model")).get("model_version") == models.EURO_VERSION)]
        euro_contracts = []
        nba_totals = []
        with ThreadPoolExecutor(max_workers=8) as pool:
            for info, market_info in zip(eligible, pool.map(lambda item: _fixture_markets(item, clock, deadline), eligible)):
                _, _, markets, missing = market_info
                info["basketball_contracts"] = []
                has_total_model = info["league"] == "nba" and any(
                    "total" in nba_families.get(record(info.get(key)).get("model_version"), ())
                    for key in ("model", "nba_ratings_model"))
                for market in markets:
                    if market.scope != EXPLICIT_OT:
                        continue
                    if info["league"] == "nba":
                        document = market.document()
                        info["basketball_contracts"].append(document)
                        if has_total_model and market.kind == "total" and market.team_side is None:
                            nba_totals.append((info, market, document))
                    elif _scope(info["league"], market.kind, market.line, market.team_side, models.EURO_VERSION) in managed:
                        euro_contracts.append((info, market))
                if missing:
                    errors.append(f"{info['league']}:discovery_market_metadata_partial")
            direct = [pool.submit(_market_direct, market.id, clock, deadline) for _, market in euro_contracts]
            for (info, market), task in zip(euro_contracts, direct):
                raw, observed = task.result()
                counterpart = _contract(info, raw, market.event_id, market.event_slug)
                if counterpart is None or counterpart.terms != market.terms or observed is None:
                    errors.append(f"{info['league']}:direct_market_metadata_unverified")
                    continue
                info["basketball_contracts"].append(market.document() | {"direct_contract_verified": True,
                    "direct_contract_observed_at": utc_iso(observed), "fixture_key": info["id"], "kickoff": info["kickoff"]})
        if _verify_nba_totals(nba_totals, clock, deadline) < len(nba_totals):
            errors.append("nba:direct_market_metadata_unverified")
        for info in eligible:
            if info["league"] in managed_leagues and approved_scopes(report, now=clock(), fixture=info, managed_scopes=managed):
                info["model_status"] = info["reason"] = "paper_gate_passed"
    sources["independent"] = {"errors": sorted(set(errors)), "partial": bool(errors),
                              "matched": sum("basketball_official" in item for item in fixtures)}
    league_count = Counter(item["league"] for item in fixtures)
    model_status = Counter(item["model_status"] for item in fixtures)
    stats = {"window_start": utc_iso(now), "window_end": utc_iso(end), "observed_at": utc_iso(clock()),
             "fixtures": len(fixtures), "leagues": len(league_count), "fixtures_by_league": dict(league_count),
             "supported": sum(item["league"] in RESEARCH_LEAGUES for item in fixtures),
             "matched": sources["independent"]["matched"], "modeled": sum(
                 "model" in item or "nba_ratings_model" in item for item in fixtures),
             "model_status": dict(model_status), "model_partial": bool(errors) or any(
                 item["league"] in RESEARCH_LEAGUES and item["state"] == "scheduled"
                 and "model" not in item and "nba_ratings_model" not in item for item in fixtures),
             "partial": any(value["partial"] for key, value in sources.items() if key != "independent"),
             "pages": sum(value.get("pages", 0) for value in sources.values()), "events": len(listings),
             "rejected": rejected, "sources": sources, "research": report, "source_cache": cache,
             "nba_ratings_modeled": sum("nba_ratings_model" in item for item in fixtures),
             "nba_ratings_failures": ratings_failures}
    return fixtures, stats


def _managed_totals(scopes):
    return frozenset(scope for value in scopes if isinstance(value, (tuple, list)) and len(value) == 5
                     and isinstance(value[0], str) and value[0] in MANAGED_EURO_TOTALS and (scope := _scope(*value)) is not None)


def approved_scopes(report, *, now, fixture, managed_scopes=()):
    """Return fresh, exact basketball scopes that the current research evidence supports."""
    league = fixture.get("league")
    families = _approved_nba_families(report, now) if league == "nba" else {}
    managed = _managed_totals(managed_scopes) if league in MANAGED_EURO_TOTALS else frozenset()
    official = record(fixture.get("basketball_official"))
    if not (families or managed) or not official:
        return frozenset()
    result = set()
    projections = [_verified_model(fixture, official, now)]
    if models.NBA_RATINGS_VERSION in families:
        projections.append(_verified_model(fixture, official, now, ratings=True))
    contracts = [market for market in rows(fixture.get("basketball_contracts")) if market.get("settlement_scope") == EXPLICIT_OT]
    for model in filter(None, projections):
        version = model["model_version"]
        for market in contracts:
            scope = _scope(league, market.get("market_kind"), market.get("line"), market.get("team_side"), version)
            if scope and scope[1] in families.get(version, ()):
                result.add(scope)
            elif scope in managed and _fresh_managed_contract(fixture, market, now):
                result.add(scope)
    return frozenset(result)
