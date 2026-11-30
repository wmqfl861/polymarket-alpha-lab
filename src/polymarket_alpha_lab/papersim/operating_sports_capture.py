"""Research-only books from registered operating competitions. The operating fixture inventory is read-only."""

from __future__ import annotations

from collections import Counter
from datetime import UTC, datetime, timedelta
from hashlib import sha256
import re
from urllib.parse import urlencode

from .adapters import polymarket as pm
from . import basketball_league_calendars as league_calendars
from . import bbl_calendar, french_elite_calendar, french_elite2_calendar, soccer_team_directory
from .euro_soccer_sources import match_url
from .euro_soccer_store import StudyStore
from .sports_capture_windows import LEAD_MINUTES, capture_window

FOOTBALL = frozenset("epl lal sea bun fl1 elc ere ucl uel bra uru1 uzb1 col2 aseanc".split())
BASKETBALL = frozenset("nba cbb cwbb euroleague bkeurocup bkcl bkligend bkbbl bkseriea bkfr1 bkfr2 bkvtb".split())
SCOPE = FOOTBALL | BASKETBALL
NAMESPACE = "operating-market-windows-v1/"
ESPN = "https://site.api.espn.com/apis/site/v2/sports/basketball"
ESPN_CODES = {"nba": "nba", "cbb": "mens-college-basketball", "cwbb": "womens-college-basketball"}
FOTMOB_IDS = {"epl": 47, "lal": 87, "sea": 55, "bun": 54, "fl1": 53, "elc": 48, "ere": 57,
              "ucl": 42, "uel": 73, "bra": 268, "uru1": 161, "uzb1": 540, "col2": 9125, "aseanc": 11012}
FOOTBALL_TYPES = frozenset(("moneyline", "btts", "both_teams_to_score", "soccer_both_teams_to_score",
                            "totals", "team_totals", "soccer_team_totals"))
BASKETBALL_TYPES = frozenset(("moneyline", "totals", "spreads"))
MAX_BATCH = 500


def _number(value):
    return isinstance(value, str) and re.fullmatch(r"[1-9][0-9]{0,77}", value) is not None


def _request(url, body):
    """Only listed public sources, without credentials, redirects or arbitrary query strings."""
    if body is not None:
        if (url == pm.CLOB_BASE_URL + "/books" and isinstance(body, list) and 1 <= len(body) <= MAX_BATCH
                and all(isinstance(item, dict) and item.keys() == {"token_id"} and _number(item["token_id"])
                        for item in body) and len({item["token_id"] for item in body}) == len(body)):
            return {"method": "POST", "url": url, "body": body}
        raise ValueError("invalid public batch")
    # The BBL subscription currently serves its iCalendar bytes with a text/html media type.
    if (url in (league_calendars.ACB, league_calendars.BCL, bbl_calendar.ROUND_INDEX,
                bbl_calendar.SUBSCRIPTION, french_elite_calendar.CALENDAR_URL)
            or french_elite2_calendar.is_calendar_url(url)
            or (isinstance(url, str) and bbl_calendar.CLUB_PATH.fullmatch(url))):
        return {"method": "GET", "url": url, "body": None, "response_media_type": "text/html"}
    paths = (
        re.escape(league_calendars.LBA_SEASONS),
        re.escape(league_calendars.LBA_CALENDAR) + r"[1-9][0-9]{0,5}(?:&d=[1-9][0-9]?)?",
        re.escape(pm.GAMMA_EVENTS_URL) + r"/[1-9][0-9]{0,24}",
        r"https://www\.fotmob\.com/api/data/matchDetails\?matchId=[1-9][0-9]{0,18}",
        r"https://www\.fotmob\.com/api/data/leagues\?id=(?:" + "|".join(map(str, FOTMOB_IDS.values()))
        + r")&season=[0-9]{4}(?:%2F[0-9]{4})?",
        r"https://api-live\.euroleague\.net/v2/competitions/([EU])/seasons/\1[0-9]{4}/games(?:/[1-9][0-9]{0,3}(?:/stats)?)?",
        r"https://api\.vtb-league\.com/v2/leagues/vtb/seasons/[0-9]{4}/matches\?limit=1000",
        re.escape(ESPN) + "/(?:" + "|".join(ESPN_CODES.values()) + r")/summary\?event=[1-9][0-9]{0,18}",
        re.escape(ESPN) + "/(?:" + "|".join(ESPN_CODES.values())
        + r")/scoreboard\?dates=[0-9]{8}&limit=1000(?:&groups=50)?",
    )
    if not isinstance(url, str) or not any(re.fullmatch(pattern, url) for pattern in paths):
        raise ValueError("outside registered public sources")
    return {"method": "GET", "url": url, "body": None}


class MarketStore(StudyStore):
    validate_request = staticmethod(_request)


def operating_identity(info):
    """Prefer independent schedule IDs; unmatched operating fixtures retain a separate identity."""
    league = info["league"]
    independent = info.get("basketball_official") or {}
    if league in BASKETBALL and all(independent.get(k) for k in ("id", "home_id", "away_id")):
        ids = (independent["id"], independent["home_id"], independent["away_id"])
    elif league in FOOTBALL and all(info.get(k) for k in ("fixture_id", "fotmob_home_id", "fotmob_away_id")):
        ids = (info["fixture_id"], info["fotmob_home_id"], info["fotmob_away_id"])
    else:
        ids = tuple("operating/" + str(value) for value in (info["id"], info["home"], info["away"]))
    return dict(league=league, fixture_id=str(ids[0]), home_id=str(ids[1]), away_id=str(ids[2]),
                kickoff=datetime.fromisoformat(info["kickoff"]).astimezone(UTC).isoformat())


def _euroleague_lineup(info, identity, kickoff, store, basketball):
    official = info.get("basketball_official") or {}
    code = "E" if info["league"] == "euroleague" else "U"
    ref = re.fullmatch(code + r"([0-9]{4})_([1-9][0-9]{0,3})", identity["fixture_id"])
    if not ref or official.get("provider") != "euroleague" or official.get("season_year") != int(ref[1]):
        return None
    season = code + ref[1]
    url = f"https://api-live.euroleague.net/v2/competitions/{code}/seasons/{season}/games/{ref[2]}"
    header = store.fetch(url, max_age=timedelta(seconds=35))
    game = basketball.models.eurocl_fixture(header.payload)
    if (not game or game["state"] != "scheduled" or game["season_year"] != int(ref[1])
            or datetime.fromisoformat(game["kickoff"]) != kickoff or game["id"] != identity["fixture_id"]
            or game["home_id"] != identity["home_id"] or game["away_id"] != identity["away_id"]
            or capture_window(kickoff, header.received_at) != "lineup"):
        return None
    result = store.fetch(url + "/stats", max_age=timedelta(seconds=35))
    if capture_window(kickoff, result.received_at) != "lineup":
        return None
    starting_players = set()
    for side, team in (("local", game["home_id"]), ("road", game["away_id"])):
        starters = []
        for entry in (result.payload.get(side) or {}).get("players") or []:
            player, stat = entry.get("player") or {}, entry.get("stats") or {}
            if stat.get("startFive") is not True:
                continue
            key = (player.get("person") or {}).get("code")
            if (not isinstance(key, str) or not re.fullmatch(r"[A-Z0-9]{1,12}", key)
                    or (player.get("club") or {}).get("code") != team or player.get("active") is not True
                    or (player.get("season") or {}).get("code") != season
                    or stat.get("timePlayed") != 0 or stat.get("points") != 0):
                return None
            starters.append(key)
        if len(starters) != 5:
            return None
        starting_players.update(starters)
    return (header, result) if len(starting_players) == 10 else None


def lineup_evidence(info, store, basketball):
    identity = operating_identity(info)
    if identity["fixture_id"].startswith("operating/"):
        return None
    kickoff = datetime.fromisoformat(identity["kickoff"])
    league = info["league"]
    if league in FOOTBALL:
        result = store.fetch(match_url(identity["fixture_id"]), max_age=timedelta(seconds=35))
        raw = result.payload
        general, header = raw.get("general", {}), raw.get("header", {})
        listing = (raw.get("content") or {}).get("lineup") or {}
        if (str(general.get("matchId")) != identity["fixture_id"]
                or str(general.get("parentLeagueId") or general.get("leagueId")) != str(FOTMOB_IDS[league])
                or datetime.fromisoformat(general["matchTimeUTCDate"]) != kickoff
                or (header.get("status") or {}).get("started") is not False
                or general.get("started") is not False or general.get("finished") is not False
                or listing.get("lineupType") not in ("confirmed", "standard")
                or str(listing.get("matchId")) != identity["fixture_id"] or listing.get("source") == "lastStartingLineups"):
            return None
        groups = [listing.get(side + "Team") or {} for side in ("home", "away")]
        sides = [[str(player.get("id")) for player in (group.get("starters") or [])] for group in groups]
        teams = [str(group.get("id")) for group in groups]
        size = 11
    elif league in ESPN_CODES:
        url = ESPN + "/" + ESPN_CODES[league] + "/summary?" + urlencode({"event": identity["fixture_id"]})
        result = store.fetch(url, max_age=timedelta(seconds=35))
        raw = result.payload
        header = raw.get("header") or {}
        games = header.get("competitions") or []
        if (str(header.get("id")) != identity["fixture_id"] or len(games) != 1
                or str(games[0].get("id")) != identity["fixture_id"]
                or datetime.fromisoformat(games[0]["date"]) != kickoff
                or (games[0].get("status") or {}).get("type", {}).get("state") != "pre"):
            return None
        teams = [identity["home_id"], identity["away_id"]]
        listed = {str((row.get("team") or {}).get("id")): row for row in raw.get("rosters") or []}
        sides = [[str((athlete.get("athlete") or {}).get("id"))
                  for athlete in (listed.get(team, {}).get("roster") or listed.get(team, {}).get("athletes") or [])
                  if athlete.get("starter") is True] for team in teams]
        size = 5
    elif league in ("euroleague", "bkeurocup"):
        return _euroleague_lineup(info, identity, kickoff, store, basketball)
    else:
        return None
    if (teams != [identity["home_id"], identity["away_id"]] or any(len(side) != size for side in sides)
            or not all(_number(x) for side in sides for x in side)
            or len(set(sides[0] + sides[1])) != 2 * size or capture_window(kickoff, result.received_at) != "lineup"):
        return None
    return (result,)


def event_matches(info, ref, event, football, basketball):
    if (not isinstance(event, dict) or str(event.get("id")) != str(ref["id"])
            or event.get("slug") != ref["slug"] or not ref["slug"].startswith(info["league"] + "-")
            or football.stamp(event.get("startTime")) != football.stamp(info["kickoff"])
            or (info.get("game_id") and str(event.get("gameId")) != str(info["game_id"]))
            or football._gamma_state(event) != "scheduled" or event.get("active") is not True
            or event.get("closed") is not False or event.get("archived") is True):
        return False
    if info["league"] in FOOTBALL:
        if "club_identity_evidence" in info:
            return soccer_team_directory.ordered_event_teams(event, info)
        return all(football._same_gamma_team(team, {"id": info.get(side + "_id"), "name": info.get(side)})
                   for team, side in zip(football._gamma_teams(event), ("home", "away")))
    exact = basketball._event_identity(event, {basketball.SPORT_TAG}, {info["league"]: {}})
    return bool(exact and exact["base_slug"] == info["base_slug"] and exact["league"] == info["league"]
                and all(basketball._side_matches(info, s, exact[s].get("name"))
                        and (not info.get(s + "_id") or str(exact[s].get("id")) == str(info[s + "_id"]))
                        for s in ("home", "away")))


def _collect_contracts(info, store, football, basketball):
    """Return every currently open in-scope line from the registered event family, including unverified rules."""
    base = info["base_slug"]
    refs = {row["slug"]: row for row in info.get("events") or []
            if isinstance(row, dict) and row.get("slug") in (base, base + "-more-markets") and _number(str(row.get("id")))}
    if base not in refs and _number(str(info.get("root_event_id"))):
        refs[base] = {"id": str(info["root_event_id"]), "slug": base}
    if base not in refs:
        return [], [], {"event_missing"}
    all_contracts, sources, gaps = [], [], set()
    soccer = info["league"] in FOOTBALL
    types = FOOTBALL_TYPES if soccer else BASKETBALL_TYPES
    for ref in refs.values():
        response = store.fetch(pm.GAMMA_EVENTS_URL + "/" + str(ref["id"]))
        sources.append(response)
        event = response.payload
        if not event_matches(info, ref, event, football, basketball):
            gaps.add("event_identity_or_status")
            continue
        rows = [r for r in event.get("markets") or [] if isinstance(r, dict)
                and r.get("sportsMarketType") in types and football._open_market(r)
                and football.stamp(r.get("gameStartTime")) == football.stamp(info["kickoff"])]
        if soccer:
            contracts = football._event_markets(info, event, football.stamp(info["kickoff"]))
        else:
            contracts = [item for row in rows if (item := basketball._contract(
                info, row, str(ref["id"]), ref["slug"])) is not None]
        parsed = {item.id: item for item in contracts}
        for row in rows:
            item = parsed.get(str(row.get("id")))
            if item is None:
                gaps.add("contract_identity_or_rules_unverified")
            try:
                pairs = football._contract_pairs(row)
            except (ValueError, TypeError):
                gaps.add("invalid_registered_contract_tokens")
                continue
            conditions = row.get("conditionId")
            if not isinstance(conditions, str) or not re.fullmatch(r"0x[0-9a-fA-F]{64}", conditions):
                gaps.add("invalid_registered_contract_identity")
                continue
            rules = row.get("description")
            rate = football._fee_rate(row)
            if not rules or not isinstance(rules, str) or rate is None:
                gaps.add("rules_or_fee_missing")
            kind = item.kind if item else row["sportsMarketType"]
            if soccer and not football._regulation(row):
                gaps.add("regulation_terms_unverified")
            overtime = None
            if not soccer and row["sportsMarketType"] in ("totals", "spreads"):
                overtime = "verified" if isinstance(rules, str) and basketball._market_scope(rules) == basketball.EXPLICIT_OT else "unverified"
            all_contracts.append({"market_id": str(row.get("id")), "condition": conditions, "kind": kind,
                                  "line": row.get("line"), "fee_rate": rate, "overtime_included": overtime,
                                  "terms_sha256": sha256(rules.encode()).hexdigest() if isinstance(rules, str) else None,
                                  "gamma_sha256": response.sha256, "tokens": dict(pairs),
                                  "directions": [o.side for o in item.options] if item else []})
    if soccer:
        winner = [s for item in all_contracts if item["kind"] == "match_winner"
                  for s in item["directions"] if s in ("home", "away", "draw")]
        if sorted(winner) != ["away", "draw", "home"]:
            gaps.add("complete_home_draw_away_missing")
    elif not any(item["kind"] == "match_winner" for item in all_contracts):
        gaps.add("match_winner_missing")
    return all_contracts, sources, gaps


def validate_batch(contracts, response, kickoff, slot):
    token_rows = [token for market in contracts for token in market["tokens"].values()]
    if len(token_rows) != len(set(token_rows)) or not token_rows:
        return {"ambiguous_contract_tokens"}
    if not isinstance(response.payload, list) or any(not isinstance(r, dict) for r in response.payload):
        return {"invalid_book_response"}
    rows = {raw.get("asset_id"): raw for raw in response.payload}
    if len(rows) != len(response.payload) or rows.keys() != set(token_rows):
        return {"unexpected_or_missing_batch_tokens"}
    since = max(kickoff - timedelta(minutes=LEAD_MINUTES[slot][1]), response.received_at - timedelta(minutes=5))
    gaps = set()
    for item in contracts:
        for token in item["tokens"].values():
            raw = rows[token]
            if raw.get("market") != item["condition"]:
                gaps.add("condition_mismatch")
                continue
            try:
                book = pm._parse_order_book(token, raw)
            except (ValueError, pm._MarketRejected):
                gaps.add("invalid_book")
                continue
            if not book.book_observed_at or not since <= book.book_observed_at <= response.received_at:
                gaps.add("book_outside_window_or_stale")
            if (not book.best_bid or not book.best_ask or min(book.best_bid.size, book.best_ask.size) <= 0
                    or book.best_bid.price >= book.best_ask.price):
                gaps.add("executable_levels_missing")
    return gaps


def scheduled_slot(league, kickoff, at):
    """Start the single EPL forward book at the first tick on or after the window midpoint."""
    slot = capture_window(kickoff, at)
    if league == "epl" and slot == "forward":
        midpoint_lead = timedelta(minutes=sum(LEAD_MINUTES[slot]) / 2)
        if at < kickoff - midpoint_lead:
            return None
    return slot


def capture_fixture(info, store, football, basketball, clock=lambda: datetime.now(UTC)):
    game = operating_identity(info)
    kickoff = datetime.fromisoformat(game["kickoff"])
    slot = scheduled_slot(game["league"], kickoff, clock())
    if not slot or info["league"] not in SCOPE:
        return False
    # Historical ESPN pregame calls never yielded confirmed NBA or NCAA starters.
    # Other basketball competitions retain their registered provider-specific path.
    if slot == "lineup" and info["league"] in ESPN_CODES:
        return False
    def slot_key(revision):
        fields = (revision[k] for k in ("league", "fixture_id", "home_id", "away_id", "kickoff"))
        return NAMESPACE + "/".join(str(field) for field in fields) + "/" + slot

    key = slot_key(game)
    prior = info.get("prior_identity")
    if store.latest(key) is not None or (prior and store.latest(slot_key(prior)) is not None):
        return False
    lineups = lineup_evidence(info, store, basketball) if slot == "lineup" else ()
    if slot == "lineup" and lineups is None:
        return False
    contracts, sources, gaps = _collect_contracts(info, store, football, basketball)
    club_identity = info.get("club_identity_evidence")
    if club_identity and (not sources or "event_identity_or_status" in gaps):
        return False
    tokens = [token for market in contracts for token in market["tokens"].values()]
    book = None
    if any(count != 1 for count in Counter(tokens).values()):
        gaps.add("ambiguous_contract_tokens")
    elif len(tokens) > MAX_BATCH:
        gaps.add("fixture_exceeds_single_batch")
    elif tokens:
        book = store.fetch(pm.CLOB_BASE_URL + "/books", [{"token_id": t} for t in sorted(tokens)])
        gaps.update(validate_batch(contracts, book, kickoff, slot))
    else:
        gaps.add("no_contract_books")
    received = book.received_at if book else clock()
    if (capture_window(kickoff, received) != slot or any(received < row.received_at for row in lineups)
            or any(capture_window(kickoff, source.received_at) != slot for source in sources)):
        return False
    references = [*sources, *([book] if book else []), *lineups]
    refs = [{"sha256": r.sha256, "receipt_sha256": r.receipt_sha256,
             "received_at": r.received_at.isoformat()} for r in references]
    calendar = info.get("calendar_reference")
    if calendar is not None:
        if datetime.fromisoformat(calendar["received_at"]) > received:
            return False
        refs.append(calendar)
    if club_identity:
        game["club_identity_evidence"] = club_identity
    store.save(key, game | {"slot": slot, "received_at": received.isoformat(),
        "book_sha256": book.sha256 if book else None, "lineup_sha256": lineups[-1].sha256 if lineups else None,
        "complete": bool(book and not gaps), "gaps": sorted(gaps), "contracts": contracts,
        "calendar_reference": calendar, "references": refs})
    return True
