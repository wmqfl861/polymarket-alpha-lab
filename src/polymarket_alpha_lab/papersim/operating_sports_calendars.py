"""Public independent calendars for weekly coverage. Missing or incomplete sources never supply a denominator."""

from __future__ import annotations

from datetime import UTC, datetime, time, timedelta
from urllib.parse import urlencode
from zoneinfo import ZoneInfo

from . import euro_soccer_sources as european
from . import operating_sports_capture as operating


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


def _fotmob(store, league, week):
    import football_model
    import football_research
    ids = operating.FOTMOB_IDS
    seasons = set()
    for at in (week, week + timedelta(days=6)):
        year = at.year - (at.month < 7)
        seasons.add(football_research._season(league, at) if league in football_research.COMPETITIONS
                    else f"{year}/{year+1}")
    games, evidence = [], []
    for season in sorted(seasons):
        url = "https://www.fotmob.com/api/data/leagues?" + urlencode({"id": ids[league], "season": season})
        read = store.fetch(url, max_age=timedelta(minutes=10))
        doc, league_id = read.payload, str(ids[league])
        if (str(doc["details"]["id"]) != league_id or doc["details"]["selectedSeason"] != season
                or not isinstance(doc["fixtures"]["allMatches"], list) or not doc["fixtures"]["allMatches"]):
            raise ValueError("unverified league calendar")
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
            games.append(_fixture(league, raw["id"], raw["home"]["id"], raw["away"]["id"], when))
    return games, evidence


def _espn(store, league, week, basketball):
    code = operating.ESPN_CODES[league]
    start = datetime.combine(week, time.min, tzinfo=UTC)
    end = start + timedelta(days=7)
    east = ZoneInfo("America/New_York")
    day = start.astimezone(east).date()
    last = (end - timedelta(microseconds=1)).astimezone(east).date()
    evidence, items = [], []
    while day <= last:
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
            items.append(_fixture(league, game["id"], sides["home"]["id"], sides["away"]["id"], when))
        day += timedelta(days=1)
    # Tournaments can list a late game on both adjacent date pages.
    indexed = {}
    for game in items:
        old = indexed.setdefault(game["fixture_id"], game)
        if old != game:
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


def for_week(store, week, football, basketball):
    games, sources, missing = [], {}, {}
    for league in sorted(operating.SCOPE):
        try:
            if league in operating.FOOTBALL:
                fixtures, evidence = _fotmob(store, league, week)
            elif league in operating.ESPN_CODES:
                fixtures, evidence = _espn(store, league, week, basketball)
            elif league in {"euroleague", "bkeurocup", "bkvtb"}:
                fixtures, evidence = _europe_basketball(store, league, week, basketball)
            else:
                missing[league] = "independent_full_week_calendar_not_registered"
                continue
            current = [row for row in fixtures if
                       week <= datetime.fromisoformat(row["kickoff"]).date() < week + timedelta(days=7)]
            if len({row["fixture_id"] for row in current}) != len(current):
                raise ValueError("duplicate independent schedule fixture")
            games.extend(current)
            sources[league] = [{"sha256": read.sha256, "receipt_sha256": read.receipt_sha256,
                                "received_at": read.received_at.isoformat()} for read in evidence]
        except (KeyError, ValueError, OSError, TypeError, AttributeError) as exc:
            missing[league] = "independent_calendar_unavailable_or_incomplete/" + type(exc).__name__
    return games, sources, missing
