"""Public independent calendars for weekly coverage. Missing or incomplete sources never supply a denominator."""

from __future__ import annotations

from collections import Counter, defaultdict
from contextlib import ExitStack, closing
from datetime import UTC, datetime, time, timedelta
import json
from urllib.parse import urlencode
from zoneinfo import ZoneInfo

from . import basketball_league_calendars as official
from . import euro_soccer_sources as european
from . import fotmob
from . import operating_sports_capture as operating
from . import soccer_team_directory
from .euro_soccer_store import CalendarUnavailable, PublicFetchError
from .football_scan import database as football_database
from .football_scan.calendar_access import CalendarAccess
from .football_study import domestic_model as football_model
from .football_study import research as football_research
from .store_psycopg import connect_sports_paper_peer


def _id(value):
    if isinstance(value, bool) or not isinstance(value, (str, int)) or not str(value):
        raise ValueError("missing schedule ID")
    return str(value)


def _fixture(league, identity, home, away, kickoff):
    ids = tuple(_id(v) for v in (identity, home, away))
    if ids[1] == ids[2] or kickoff.utcoffset() is None:
        raise ValueError("ambiguous schedule identity")
    return dict(league=league, fixture_id=ids[0], home_id=ids[1], away_id=ids[2],
                kickoff=kickoff.astimezone(UTC).isoformat())


def _reference(response):
    return {"sha256": response.sha256, "receipt_sha256": response.receipt_sha256,
            "received_at": response.received_at.isoformat()}


def _named_fixture(row, home, away, fields, response):
    for side, team in (("home", home), ("away", away)):
        row[side + "_names"] = sorted({team[field] for field in fields if isinstance(team.get(field), str)
                                      and team[field].strip()})
    row["calendar_reference"] = _reference(response)
    return row


def _fetch_fotmob_calendar(store, league, season):
    league_id = str(operating.FOTMOB_IDS[league])
    url = "https://www.fotmob.com/api/data/leagues?" + urlencode({"id": league_id, "season": season})

    def decode(raw, _received_at):
        if fotmob._HTML_DOCUMENT.match(raw[:4096]):
            raise PublicFetchError("euro_study_calendar_html", "html_instead_of_calendar", 200)
        doc = json.loads(raw)
        if (str(doc["details"]["id"]) != league_id or doc["details"]["selectedSeason"] != season
                or not isinstance(doc["fixtures"]["allMatches"], list) or not doc["fixtures"]["allMatches"]):
            raise ValueError("unverified league calendar")
        return doc

    # Serialize the permission check, request and possible refusal with the calendar owner and manual recovery.
    # The business connection is closed before reading any market or basketball source.
    with ExitStack() as stack:
        try:
            peer = stack.enter_context(closing(connect_sports_paper_peer()))
            acquired = football_database.lock_scan(peer)
            access = CalendarAccess(football_database.CalendarEvents(peer))
        except Exception as exc:
            raise CalendarUnavailable({"category": "calendar_state_unavailable"}) from exc
        if access.pause is not None:
            raise CalendarUnavailable(access.pause)
        if not acquired:
            raise CalendarUnavailable({"category": "calendar_scan_busy"})
        age = timedelta(minutes=10)
        if access.recovered_at is not None:
            age = max(timedelta(0), min(age, datetime.now(UTC) - access.recovered_at))
        try:
            return store.fetch(url, max_age=age, decode_calendar=decode)
        except PublicFetchError as exc:
            if exc.category not in {"http_refused", "html_instead_of_calendar"}:
                raise
            try:
                access.record_refusal(league, season, datetime.now(UTC), exc)
            except Exception as storage_error:
                raise CalendarUnavailable({"category": "calendar_pause_record_failed", "http_status": exc.http_status}) from storage_error
            raise CalendarUnavailable(access.pause) from None


def _fotmob(store, league, week):
    ids = operating.FOTMOB_IDS
    seasons = set()
    for at in (week, week + timedelta(days=6)):
        year = at.year - (at.month < 7)
        seasons.add(football_research._season(league, at) if league in football_research.COMPETITIONS
                    else f"{year}/{year+1}")
    games, evidence = [], []
    for season in sorted(seasons):
        read = _fetch_fotmob_calendar(store, league, season)
        doc, league_id = read.payload, str(ids[league])
        evidence.append(read)
        for raw in doc["fixtures"]["allMatches"]:
            if (raw.get("isFriendly") is True or european._excluded(raw["status"])
                    or str(raw.get("parentLeagueId", raw.get("leagueId", league_id))) != league_id):
                continue
            if league in football_model.COMPETITIONS:
                rounds = football_model.COMPETITIONS[league].rounds
                rd = str(raw.get("round"))
                if not rd.isdecimal() or not 1 <= int(rd) <= rounds:
                    continue
            if league in football_research.COMPETITIONS and not football_research._in_scope(league, raw.get("round")):
                continue
            when = datetime.fromisoformat(raw["status"]["utcTime"])
            row = _fixture(league, raw["id"], raw["home"]["id"], raw["away"]["id"], when)
            games.append(_named_fixture(row, raw["home"], raw["away"], ("name", "shortName", "longName"), read))
    return games, evidence


def _espn(store, league, week, basketball, days=None):
    code = operating.ESPN_CODES[league]
    start = datetime.combine(week, time.min, tzinfo=UTC)
    end = start + timedelta(days=7)
    east = ZoneInfo("America/New_York")
    day = start.astimezone(east).date()
    last = (end - timedelta(microseconds=1)).astimezone(east).date()
    evidence, items = [], []
    while day <= last:
        if days is not None and day not in days:
            day += timedelta(days=1)
            continue
        params = {"dates": day.strftime("%Y%m%d"), "limit": 1000}
        if league in ("cbb", "cwbb"):
            params["groups"] = 50
        url = operating.ESPN + "/" + code + "/scoreboard?" + urlencode(params)
        read = store.fetch(url, max_age=timedelta(minutes=15))
        events = read.payload["events"]
        if not isinstance(events, list) or len(events) >= params["limit"]:
            raise ValueError("incomplete ESPN page")
        exact = [l for l in read.payload["leagues"] if l.get("slug") == code]
        if len(exact) != 1:
            raise ValueError("unverified ESPN league")
        evidence.append(read)
        for event in events:
            competitions = event.get("competitions") or []
            if len(competitions) != 1:
                raise ValueError("ambiguous ESPN schedule row")
            game = competitions[0]
            if str(game["id"]) != str(event["id"]):
                raise ValueError("ambiguous ESPN occurrence")
            if basketball._espn_state(game["status"]["type"]) in ("cancelled", "postponed"):
                continue
            sides = {row["homeAway"]: row for row in game["competitors"]}
            if len(game["competitors"]) != 2 or sides.keys() != {"home", "away"}:
                raise ValueError("ambiguous scheduled teams")
            for row in sides.values():
                if str(row["team"]["id"]) != str(row["id"]):
                    raise ValueError("ambiguous scheduled team ID")
            when = datetime.fromisoformat(game["date"])
            if datetime.fromisoformat(event["date"]) != when:
                raise ValueError("unverified schedule date")
            row = _fixture(league, game["id"], sides["home"]["id"], sides["away"]["id"], when)
            items.append(_named_fixture(row, sides["home"]["team"], sides["away"]["team"],
                                       ("displayName", "shortDisplayName", "location", "abbreviation"), read))
        day += timedelta(days=1)
    # Tournaments can list a late game on both adjacent date pages.
    indexed = {}
    for game in items:
        old = indexed.setdefault(game["fixture_id"], game)
        if any(old[key] != game[key] for key in ("league", "fixture_id", "home_id", "away_id", "kickoff")):
            raise ValueError("conflicting ESPN schedule revisions")
    return list(indexed.values()), evidence


def _europe_basketball(store, league, week, basketball):
    season = week.year - (week.month < 7)
    if league == "bkvtb":
        url = f"{basketball.VTB}/{season+1}/matches?limit=1000"
        parse = basketball.models.vtb_fixture
    else:
        code = basketball.models.EURO_CODES[league]
        url = f"{basketball.EUROLEAGUE}/{code}/seasons/{code}{season}/games"
        parse = basketball.models.eurocl_fixture
    read = store.fetch(url, max_age=timedelta(minutes=20))
    body = read.payload
    games = body["data"]
    if not isinstance(games, list) or not games or len(games) != body.get("total", body.get("meta", {}).get("count")):
        raise ValueError("incomplete official league calendar")
    out = []
    for raw in games:
        if league == "bkvtb":
            when = datetime.fromisoformat(raw["matchTimeUTC"])
            if not week <= when.astimezone(UTC).date() < week + timedelta(days=7):
                continue
        expected = parse(raw)
        if not expected:
            raise ValueError("official calendar contains an unregistered fixture or incomplete identity")
        if expected["state"] not in ("cancelled", "postponed"):
            out.append(_fixture(league, expected["id"], expected["home_id"], expected["away_id"],
                                datetime.fromisoformat(expected["kickoff"])))
    return out, [read]


# ESPN supplies the short school name and full team name on the same numbered row.
# The published Gamma team ID and label are specific to this NCAA women's team.
_NCAA_SPELLINGS_FROM = datetime(2026, 11, 29, 16, tzinfo=UTC)
_NCAA_TEAM_SPELLINGS = {("cwbb", "181037", "American Eagles"): ("44", "American", "American University Eagles")}


def _matching_schedules(rows, info, football, basketball, clubs, *, ncaa_spelling_at=None):
    def matches(side, row, target):
        names = row[target + "_names"]
        if info["league"] in operating.FOOTBALL:
            club = clubs.get(side)
            return (any(football.same_team(label, name) for label in (info[side], info.get(side + "_alias"))
                        if label for name in names) or
                    (club is not None and row[target + "_id"] == club.fotmob_id and club.published_alias in names))
        exact = any(basketball._side_matches(info, side, name) for name in names)
        school = _NCAA_TEAM_SPELLINGS.get((info["league"], info.get(side + "_id"), info[side]))
        if ncaa_spelling_at is None or school is None:
            return exact
        espn_id, short_name, full_name = school
        if row.get("provider", "espn") != "espn" or row[target + "_id"] != espn_id:
            return False
        if exact:
            return True
        try:
            received = datetime.fromisoformat(row["calendar_reference"]["received_at"])
        except (KeyError, TypeError, ValueError):
            return False
        return (short_name in names and full_name in names and received.utcoffset() is not None
                and received <= ncaa_spelling_at)

    return [row for row in rows if matches("home", row, "home") and matches("away", row, "away")
            and not matches("away", row, "home") and not matches("home", row, "away")]


def bind_inventory(infos, schedules, football, basketball, *, forward_at=None):
    """Resolve one same-league, same-kickoff, ordered pair. The live capture may also use registered club IDs."""
    candidates = defaultdict(list)
    for row in schedules:
        if "calendar_reference" in row:
            candidates[row["league"], row["kickoff"]].append(row)
    proposed = []
    evidence = []
    for info in infos:
        identity = operating.operating_identity(info)
        club_evidence = {}
        rows = candidates[info["league"], identity["kickoff"]] if identity["fixture_id"].startswith("operating/") else []
        ncaa_spelling_at = None
        if (rows and info["league"] == "cwbb" and forward_at is not None and forward_at.utcoffset() is not None
                and forward_at >= _NCAA_SPELLINGS_FROM
                and operating.capture_window(datetime.fromisoformat(identity["kickoff"]), forward_at)):
            ncaa_spelling_at = forward_at
        matches = _matching_schedules(rows, info, football, basketball, {}, ncaa_spelling_at=ncaa_spelling_at)
        registered_at = soccer_team_directory.REGISTRATION_TIMES.get(info["league"])
        if (rows and len(matches) <= 1 and forward_at is not None and forward_at.utcoffset() is not None
                and registered_at is not None and forward_at >= registered_at
                and operating.capture_window(datetime.fromisoformat(identity["kickoff"]), forward_at)):
            clubs = soccer_team_directory.registered_sides(info)
            if clubs:
                compatible = [row for row in (matches or rows)
                              if all(row[side + "_id"] == club.fotmob_id for side, club in clubs.items())]
                if matches:
                    # A unique name match with a contradictory registered ID is still a conflict.
                    matches = compatible
                else:
                    matches = _matching_schedules(compatible, info, football, basketball, clubs)
                    if len(matches) == 1:
                        club_evidence = {side: club._asdict() for side, club in clubs.items()}
        proposed.append(matches[0] if len(matches) == 1 else None)
        evidence.append(club_evidence)
    counts = Counter((i["league"], (row or operating.operating_identity(i))["fixture_id"])
                     for i, row in zip(infos, proposed))
    results = []
    for info, row, club_evidence in zip(infos, proposed, evidence):
        if row is not None and counts[info["league"], row["fixture_id"]] == 1:
            data = {"calendar_reference": row["calendar_reference"],
                    "prior_identity": operating.operating_identity(info)}
            if club_evidence:
                data["club_identity_evidence"] = club_evidence
            if info["league"] in operating.FOOTBALL:
                data.update(fixture_id=row["fixture_id"], fotmob_home_id=row["home_id"], fotmob_away_id=row["away_id"])
            else:
                data["basketball_official"] = {"id": row["fixture_id"], "home_id": row["home_id"], "away_id": row["away_id"],
                                               "provider": row.get("provider", "espn")}
            info = info | data
        results.append(info)
    return results


def for_week(store, week, football, basketball, *, leagues=None, espn_days=None):
    games, sources, missing = [], {}, {}
    fotmob_gap = None
    for league in sorted(operating.SCOPE if leagues is None else leagues):
        try:
            if league in operating.FOOTBALL:
                if fotmob_gap:
                    missing[league] = fotmob_gap
                    continue
                fixtures, evidence = _fotmob(store, league, week)
            elif league in operating.ESPN_CODES:
                fixtures, evidence = _espn(store, league, week, basketball, espn_days)
            elif league in {"euroleague", "bkeurocup", "bkvtb"}:
                fixtures, evidence = _europe_basketball(store, league, week, basketball)
            elif league in official.READERS:
                games_in_week, evidence = official.READERS[league](store, week)
                fixtures = []
                for value, response in games_in_week:
                    item = _fixture(league, value["id"], value["home_id"], value["away_id"], value["tip"])
                    item.update(home_names=value["home_names"], away_names=value["away_names"],
                                provider=official.PROVIDERS[league], calendar_reference=_reference(response))
                    fixtures.append(item)
            else:
                missing[league] = "independent_full_week_calendar_not_registered"
                continue
            current = [row for row in fixtures if
                       week <= datetime.fromisoformat(row["kickoff"]).date() < week + timedelta(days=7)]
            if len({row["fixture_id"] for row in current}) != len(current):
                raise ValueError("duplicate independent schedule fixture")
            games.extend(current)
            sources[league] = [_reference(read) for read in evidence]
        except CalendarUnavailable as exc:
            fotmob_gap = "independent_calendar_unavailable/" + exc.record["category"]
            missing[league] = fotmob_gap
        except (KeyError, ValueError, OSError, TypeError, AttributeError) as exc:
            missing[league] = "independent_calendar_unavailable_or_incomplete/" + type(exc).__name__
    return games, sources, missing
