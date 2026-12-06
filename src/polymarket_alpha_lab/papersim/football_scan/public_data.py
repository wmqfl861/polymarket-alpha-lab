"""Football scan and queue from the registered football_feed source."""
from __future__ import annotations

from ..basketball_study.public_data import _SLUG, _clock, _gamma_state, _public, clean_label, document_digest, number, numeric_id, public_budget, record, rows, stamp, utc_iso
from ..euro_soccer_sources import LEAGUES as EUROPEAN_RESEARCH
from ..football_admission.inputs import team_key
from ..football_admission.registry import COMPETITIONS as SCORE_RESEARCH
from ..football_evidence.public_data import CONFIRMED_BASELINE, CONFIRMED_LINEUPS, INITIAL_CONFIRMED_LINEUP, MODELED_LEAGUES, _gamma_teams, _same_gamma_team, same_team
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from polymarket_alpha_lab.papersim.adapters import polymarket as pm
from urllib.parse import urlencode
import re
import time


SOCCER_TAG = "100350"
DISCOVERY_TAGS = {"soccer": SOCCER_TAG, "games": "100639"}
PAGE_SIZE = 30
MAX_PAGES = 105
GAMMA_SCAN_SECONDS = 175
GAMMA_QUERY_SPAN = timedelta(hours=48)
CONFIRMED_OPENED_AT = "first_confirmed_lineup_at"
LEAGUE_NAMES = MODELED_LEAGUES | {
    "ucl": "欧冠", "uel": "欧联杯", "uecl": "欧协联", "uwcl": "女足欧冠", "wsl": "英格兰女超",
    "mls": "美职联", "nwsl": "美国女足联赛", "bra": "巴甲", "arg": "阿甲", "mex": "墨超",
    "acle": "亚冠精英联赛", "afc": "亚洲杯", "copa-libertadores": "南美解放者杯",
    "es2": "西乙", "fr2": "法乙", "bl2": "德乙", "itsb": "意乙", "pt1": "葡超",
    "tur": "土超", "bel1": "比甲", "sco": "苏超", "jpn": "日职联", "kor": "韩K联",
}
HIGHLIGHT_LEAGUES = frozenset({"ucl", "uwcl", "uel", "fifwc", "wc", "wwc", "cwc"})
RESEARCH_LEAGUES = EUROPEAN_RESEARCH.keys() | SCORE_RESEARCH.keys()
_UNREGISTERED = "联赛未纳入模型，仅观察"
_UNREGISTERED_HIGHLIGHT = "重点比赛，联赛未纳入模型"
_FIXTURE_SLUG = re.compile(r"^([a-z0-9]+(?:-[a-z0-9]+)*-\d{4}-\d{2}-\d{2})(?:-|$)")


def discovery_reason(league, highlight, previous=None):
    """Describe the model register, retaining more specific evidence attached by a later stage."""
    if previous and previous not in (_UNREGISTERED, _UNREGISTERED_HIGHLIGHT):
        return previous
    if league in MODELED_LEAGUES:
        return "联赛模型复核"
    if league in RESEARCH_LEAGUES:
        return "联赛已登记研究模型"
    return previous or (_UNREGISTERED_HIGHLIGHT if highlight else _UNREGISTERED)


def _gamma_page(lane, tag, lower, upper, deadline, clock):
    budget = public_budget(deadline, requests=MAX_PAGES + 8, limit=2 * 1024**2, total=100 * 1024**2)
    events = {}
    pages, overlaps = 0, 0
    failure = "page_cap"
    for offset in range(0, PAGE_SIZE * MAX_PAGES, PAGE_SIZE):
        query = urlencode({
            "tag_id": tag, "active": "true", "closed": "false", "include_markets": "false",
            "order": "endDate", "ascending": "true", "limit": PAGE_SIZE, "offset": offset,
            "end_date_min": utc_iso(lower), "end_date_max": utc_iso(upper),
        })
        payload = None
        read_error = "upstream_unavailable"
        for _ in range(2):
            try:
                payload, _ = _public(pm.GAMMA_EVENTS_URL + "?" + query, budget, clock)
                break
            except Exception as error:
                if str(error) in pm.PUBLIC_READ_REASONS:
                    read_error = str(error)
        if not isinstance(payload, list) or len(payload) > PAGE_SIZE:
            failure = read_error if payload is None else "invalid_event_page"
            break
        pages += 1
        by_id = {str(item["id"]): item for item in rows(payload) if numeric_id(item.get("id"))}
        if len(by_id) != len(payload):
            failure = "invalid_event_page"
            break
        if by_id and not by_id.keys() - events.keys():
            failure = "repeated_page"
            break
        overlaps += len(by_id.keys() & events.keys())
        events.update(by_id)
        if len(payload) < PAGE_SIZE:
            failure = "overlap" if overlaps else None
            break
    result = {"pages": pages, "rows": len(events), "partial": failure is not None, "error": failure,
              "overlaps": overlaps, "tag": tag}
    return lane, events, result


def _registry(deadline, clock):
    try:
        payload, _ = _public(pm.GAMMA_BASE_URL + "/sports", public_budget(deadline, limit=2 * 1024**2), clock)
        if not isinstance(payload, list) or not payload:
            raise ValueError("empty sports registry")
        return {item["sport"]: item for item in rows(payload) if isinstance(item.get("sport"), str)}, None
    except Exception:
        return {}, "upstream_unavailable"


def _tags(value):
    if isinstance(value, str):
        return set(value.split(","))
    return {str(item.get("id")) for item in rows(value)}


def _soccer_registries(registry):
    soccer = {code: item for code, item in registry.items() if SOCCER_TAG in _tags(item.get("tags"))}
    by_series = {str(item["series"]): code for code, item in soccer.items() if item.get("series") is not None}
    counts = Counter(str(item.get("primaryTagId")) for item in soccer.values())
    by_tag = {str(item["primaryTagId"]): code for code, item in soccer.items()
              if counts[str(item.get("primaryTagId"))] == 1 and item.get("primaryTagId") is not None}
    return soccer, by_series, by_tag


def _competition(event, slug, registries, soccer_lane):
    soccer, by_series, by_tag = registries
    embedded = record(event.get("sport"))
    if SOCCER_TAG in _tags(embedded.get("tags")) and embedded.get("sport"):
        return embedded["sport"], embedded
    tags = _tags(event.get("tags"))
    series = {by_series[str(item.get("id"))] for item in rows(event.get("series")) if str(item.get("id")) in by_series}
    tagged = {by_tag[tag] for tag in tags if tag in by_tag}
    candidates = series or tagged
    prefix = slug.split("-", 1)[0]
    if prefix in candidates or prefix in soccer or prefix in MODELED_LEAGUES:
        return prefix, soccer.get(prefix, {})
    if len(candidates) == 1:
        code = next(iter(candidates))
        return code, soccer[code]
    if SOCCER_TAG in tags or soccer_lane:
        return prefix, embedded if embedded.get("sport") == prefix else {}
    return None, {}


def _event_fixtures(events, soccer_ids, now, end, registry):
    families = defaultdict(list)
    rejected = 0
    registries = _soccer_registries(registry)
    for event_id, event in events.items():
        kickoff = stamp(event.get("startTime"))
        if kickoff is None or not now <= kickoff < end:
            continue
        slug = clean_label(event.get("slug"), 180)
        if not _SLUG.fullmatch(slug):
            continue
        league, entry = _competition(event, slug, registries, event_id in soccer_ids)
        if not isinstance(league, str) or not _SLUG.fullmatch(league):
            continue
        match = _FIXTURE_SLUG.match(slug)
        game_id, parent = numeric_id(event.get("gameId")), numeric_id(event.get("parentEventId"))
        home, away = _gamma_teams(event)
        if (match is None and game_id is None and parent is None) or not (home.get("name") and away.get("name")):
            rejected += 1
            continue
        base = match[1] if match else slug
        family_key = (league, base if match else game_id or parent)
        families[family_key].append({
            "id": event_id, "slug": slug, "base": base, "kickoff": kickoff, "home": home, "away": away,
            "game_id": game_id, "parent_id": parent, "state": _gamma_state(event),
            "volume": number(event.get("volume24hr")) or number(event.get("volume")) or 0.0,
            "featured": event.get("featured") is True, "league_name": clean_label(entry.get("name")),
        })

    fixtures = {}
    for (league, _), listings in families.items():
        # A primary/more listing has the authoritative clock ahead of peripheral props.
        listings.sort(key=lambda row: (row["slug"] != row["base"], row["slug"] != row["base"] + "-more-markets",
                                       row["home"].get("id") is None, len(row["slug"]), row["id"]))
        primary = listings[0]
        game_ids = {item["game_id"] for item in listings if item["game_id"]}
        if len(game_ids) > 1:
            rejected += 1
            continue
        game_id = next(iter(game_ids), None)
        base = primary["base"]
        parent = next((item["parent_id"] for item in listings if item["parent_id"]), None)
        root_id = primary["id"] if primary["slug"] == base else parent
        identity = f"gamma:{league}:{game_id or root_id or base}"
        home, away = primary["home"], primary["away"]
        home_label, away_label = clean_label(home.get("name")), clean_label(away.get("name"))
        if not home_label or not away_label or home_label == away_label:
            rejected += 1
            continue
        state = primary["state"]
        related = [row for row in listings if row["kickoff"] == primary["kickoff"]
                   and _same_gamma_team(row["home"], home) and _same_gamma_team(row["away"], away)]
        if not related:
            rejected += 1
            continue
        traffic = sum(item["volume"] for item in related if item["slug"] in (base, base + "-more-markets"))
        highlight = league in HIGHLIGHT_LEAGUES or any(item["featured"] for item in related) or traffic >= 150_000
        supported = league in MODELED_LEAGUES
        fixture = {
            "id": identity, "kickoff": utc_iso(primary["kickoff"]), "home": home_label, "away": away_label,
            "home_id": numeric_id(home.get("id")), "away_id": numeric_id(away.get("id")),
            "home_alias": clean_label(home.get("alias")), "away_alias": clean_label(away.get("alias")),
            "league": league, "league_name": LEAGUE_NAMES.get(league, primary["league_name"] or league),
            "watch": state == "scheduled" and (highlight or supported), "highlight": highlight,
            "reason": discovery_reason(league, highlight),
            "state": state, "base_slug": base, "game_id": game_id, "root_event_id": root_id,
            "events": [{"id": row["id"], "slug": row["slug"]} for row in related],
        }
        existing = fixtures.get(identity)
        if existing and (fixture["home_id"], fixture["away_id"]) != (existing["home_id"], existing["away_id"]):
            rejected += 1
            continue
        if existing:
            choice = min((existing, fixture), key=lambda row: (row["root_event_id"] is None, row["kickoff"]))
            if existing["kickoff"] == fixture["kickoff"]:
                choice["events"] = list({item["id"]: item for item in existing["events"] + fixture["events"]}.values())
            fixtures[identity] = choice
        else:
            fixtures[identity] = fixture
    return sorted(fixtures.values(), key=lambda item: (item["kickoff"], item["id"])), rejected


def discover(now: datetime, hours: int = 72, source_cache: dict | None = None, *, calendar_access=None,
             pitchapi_connection=None) -> tuple[list[dict], dict]:
    """Discover active Polymarket soccer fixtures and refresh point-in-time model inputs."""
    if now.utcoffset() is None or type(hours) is not int or not 1 <= hours <= 168:
        raise ValueError("discovery requires an aware clock and an hourly horizon from 1 to 168")
    now = now.astimezone(UTC)
    end = now + timedelta(hours=hours)
    clock = _clock(now)
    deadline = time.monotonic() + GAMMA_SCAN_SECONDS
    lower = now.replace(microsecond=0) - timedelta(hours=10)
    upper = end.replace(microsecond=0) + timedelta(hours=36)
    windows = []
    while lower < upper:
        next_boundary = min(lower + GAMMA_QUERY_SPAN, upper)
        windows.append((lower, next_boundary))
        lower = next_boundary
    with ThreadPoolExecutor(max_workers=7) as pool:
        lookup = pool.submit(_registry, deadline, clock)
        feeds = [pool.submit(_gamma_page, lane, tag, begin, finish, deadline, clock)
                 for begin, finish in windows for lane, tag in DISCOVERY_TAGS.items()]
        registry, registry_error = lookup.result()
        finished_lanes = defaultdict(list)
        for job in feeds:
            lane, events, stats = job.result()
            finished_lanes[lane].append((events, stats))
    lanes = {}
    for lane, segments in finished_lanes.items():
        available = {key: item for events, _ in segments for key, item in events.items()}
        failures = [item["error"] for _, item in segments if item["partial"]]
        lanes[lane] = available, {
            "tag": DISCOVERY_TAGS[lane], "pages": sum(item["pages"] for _, item in segments),
            "rows": len(available), "partial": bool(failures), "errors": failures,
            "segments": [item for _, item in segments],
        }
    soccer_events = lanes["soccer"][0]
    events = lanes["games"][0] | soccer_events
    fixtures, rejected = _event_fixtures(events, soccer_events.keys(), now, end, registry)
    from .clubs import refresh_models
    from .calendar_access import CalendarAccess

    if calendar_access is None:
        calendar_access = CalendarAccess()
    modeled, source_cache = refresh_models(fixtures, clock, source_cache, calendar_access=calendar_access,
                                           pitchapi_connection=pitchapi_connection)
    stats = {lane: stats for lane, (_, stats) in lanes.items()}
    stats["registry"] = {"rows": len(registry), "error": registry_error}
    return fixtures, {
        "partial": registry_error is not None or any(item.get("partial", False) for item in stats.values()),
        "window_start": utc_iso(now), "window_end": utc_iso(end), "observed_at": utc_iso(clock()),
        "fixtures": len(fixtures), "leagues": len({item["league"] for item in fixtures}),
        "supported": sum(item["league"] in MODELED_LEAGUES for item in fixtures),
        "calendar_source": calendar_access.status(),
        "modeled": sum("model" in item for item in fixtures), "matched": sum("fixture_id" in item for item in fixtures),
        "model_partial": any(item["league"] in MODELED_LEAGUES and item["state"] == "scheduled" and "model" not in item
                             for item in fixtures),
        "pages": sum(item.get("pages", 0) for item in stats.values()), "events": len(events), "rejected": rejected,
        "sources": stats | {"fotmob": modeled, "pitchapi": modeled.get("pitchapi", {})}, "source_cache": source_cache,
    }
