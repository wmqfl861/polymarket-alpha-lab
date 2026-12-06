"""Report unmatched games from the basketball scan's registered official calendar cache."""
from collections import Counter
from datetime import timedelta

from ..basketball_study import bbl, models, research
from ..basketball_study.public_data import document_digest, record, stamp, utc_iso
from ..football_evidence.database import is_hex


LEAGUES = ("bkbbl", "bkvtb", *models.EURO_CODES)


def _registered_source(league, season):
    if league == "bkbbl":
        return bbl.ORIGIN + "/", bbl.PROVIDER
    if league == "bkvtb":
        return f"{research.VTB}/{season + 1}/matches?limit=1000", "vtb"
    code = models.EURO_CODES[league]
    return f"{research.EUROLEAGUE}/{code}/seasons/{code}{season}/games", "euroleague"


def _names(game, side):
    names = game.get(side + "_names")
    return [name for name in names if isinstance(name, str) and name.strip()] if isinstance(names, list) else []


def _display(game, side, names):
    code = game.get(side + "_code")
    if isinstance(code, str) and code.strip() and not code.isdecimal():
        return code
    return next((name for name in names if name.isascii() and not name.isdecimal()), names[0])


def _market_gap(game, tip, teams, labels, markets, provider, url, now):
    confirmed = possible = 0
    for market in markets:
        if market["kickoff"] != tip:
            continue
        info = market["info"]
        official = record(info.get("basketball_official"))
        observed = stamp(official.get("schedule_observed_at"))
        if (official.get("id") == game["id"] and official.get("provider") == provider
                and [official.get("home_id"), official.get("away_id")] == teams
                and stamp(official.get("kickoff")) == tip and official.get("state") == "scheduled"
                and official.get("schedule_source") == url and observed and observed <= now):
            confirmed += 1
        elif all(any(research._side_matches(info, side, name) for name in names)
                 for side, names in zip(("home", "away"), labels)):
            possible += 1
    if confirmed == 1 and possible == 0:
        return None
    if confirmed or possible:
        return "platform_identity_needs_verification"
    return "no_verified_match_in_local_platform_fixtures"


def observations(boards, markets, now, end):
    pending, sources = [], {}
    for league in LEAGUES:
        board = record(boards.get(league))
        observed = stamp(board.get("observed_at"))
        if observed is None or observed > now:
            continue
        season = int(models.nba_season(observed).split("-")[0])
        url, provider = _registered_source(league, season)
        games = board.get("fixtures")
        if board.get("url") != url or not isinstance(games, list):
            continue
        source = {"provider": provider, "source_url": url, "observed_at": utc_iso(observed),
                  "age_seconds": int((now - observed).total_seconds()),
                  "freshness": "within_scan_refresh_interval" if now - observed <= research._SCHEDULE_AGE
                               else "last_observation_requires_recheck"}
        if is_hex(board.get("source_sha256")):
            source["source_sha256"] = board["source_sha256"]
        sources[league] = source
        numbered = [g for g in games if isinstance(g, dict) and isinstance(g.get("id"), str)]
        counts = Counter(g["id"] for g in numbered)
        for game in numbered:
            tip = stamp(game.get("kickoff"))
            teams = [game.get(side + "_id") for side in ("home", "away")]
            labels = [_names(game, side) for side in ("home", "away")]
            if (not tip or not now < tip < end or game.get("state") != "scheduled"
                    or not game["id"] or counts[game["id"]] != 1 or game.get("season_year") != season
                    or game.get("provider") != provider or not all(isinstance(t, str) and t for t in teams)
                    or teams[0] == teams[1] or not all(labels)):
                continue
            gap = _market_gap(game, tip, teams, labels, markets.get(league, ()), provider, url, now)
            if gap is None:
                continue
            pending.append({"league": league, "official_fixture_id": game["id"], "home_id": teams[0], "away_id": teams[1],
                            "home": _display(game, "home", labels[0]), "away": _display(game, "away", labels[1]),
                            "kickoff": utc_iso(tip), "status": "official_calendar_seen_market_unverified", "reason": gap,
                            "normalized_fixture_sha256": document_digest(game), "calendar": source})
    pending.sort(key=lambda row: (row["kickoff"], row["league"], row["official_fixture_id"]))
    return {"as_of": utc_iso(now), "through": utc_iso(end), "count": len(pending),
            "by_league": dict(Counter(row["league"] for row in pending)), "calendars": sources, "fixtures": pending}


def read(connection, now, hours):
    end = now + timedelta(hours=hours)
    if not hours:
        return observations({}, {}, now, end)
    row = connection.execute("SELECT payload->'boards' AS boards FROM football_notify.source_cache "
                             "WHERE cache_key='basketball/1'").fetchone()
    boards = record((row or {}).get("boards"))
    markets = {}
    if any(boards.get(league) for league in LEAGUES):
        for item in connection.execute("""
            SELECT kickoff, info FROM football_notify.fixture
            WHERE info->>'league'=ANY(%s) AND info->>'sport'='basketball' AND fixture_state='scheduled'
              AND kickoff>%s AND kickoff<%s AND last_seen<=%s AND missing_scans<2
            """, (list(LEAGUES), now, end, now)):
            markets.setdefault(item["info"]["league"], []).append(item)
    return observations(boards, markets, now, end)
