"""Check the complete regular-season schedule before counting a European basketball week."""

from __future__ import annotations

import json
import re
from collections import defaultdict
from datetime import UTC, date, datetime, timedelta
from html.parser import HTMLParser

from . import bbl_calendar, french_elite_calendar, french_elite2_calendar

ACB = "https://acb.com/es/liga/calendario"
BCL = "https://www.championsleague.basketball/en/games"
LBA_ORIGIN = "https://www.legabasket.it/api/championships/"
LBA_SEASONS = LBA_ORIGIN + "get-championships?items=1000&cs_id=1"
LBA_CALENDAR = LBA_ORIGIN + "get-championships-calendar-by-id?id="
PROVIDERS = {
    "bkligend": "acb", "bkcl": "fiba-bcl", "bkseriea": "legabasket", "bkbbl": "easycredit-bbl",
    "bkfr1": "chorale-roanne", "bkfr2": "stade-rochelais",
}
_CACHE_AGE = timedelta(minutes=30)


class _FlightPage(HTMLParser):
    """Read the official server-rendered JSON without interpreting JavaScript."""

    def __init__(self):
        super().__init__(convert_charrefs=False)
        self.in_script = False
        self.chunks = []

    def handle_starttag(self, tag, attrs):
        self.in_script = tag == "script" and not dict(attrs).get("src")

    def handle_endtag(self, tag):
        if tag == "script":
            self.in_script = False

    def handle_data(self, data):
        prefix = "self.__next_f.push("
        if self.in_script and data.startswith(prefix) and data.endswith(")"):
            part = json.loads(data[len(prefix):-1])
            if isinstance(part, list) and len(part) == 2 and part[0] == 1 and isinstance(part[1], str):
                self.chunks.append(part[1])


def _select_props(raw, keys):
    page = _FlightPage()
    page.feed(raw.decode("utf-8"))
    page.close()

    def walk(node):
        if isinstance(node, dict):
            if keys <= node.keys():
                yield node
            else:
                for value in node.values():
                    yield from walk(value)
        elif isinstance(node, list):
            for value in node:
                yield from walk(value)

    found = []
    for line in "".join(page.chunks).splitlines():
        label, _, value = line.partition(":")
        if not re.fullmatch("[0-9a-f]+", label) or not value.startswith(("[", "{")):
            continue
        found.extend((label, obj) for obj in walk(json.loads(value)))
    if len(found) != 1:
        raise ValueError("missing or ambiguous official schedule")
    return found[0]


def _year(week):
    return week.year - (week.month < 7)


def _positive_id(value):
    if isinstance(value, bool) or not re.fullmatch(r"[1-9][0-9]*", str(value)):
        raise ValueError("invalid official ID")
    return str(value)


def _game(identity, home, away, tip, home_names, away_names):
    if tip.utcoffset() is None:
        raise ValueError("official game has no UTC offset")
    names = [sorted({n for n in labels if isinstance(n, str) and n.strip()}) for labels in (home_names, away_names)]
    if not all(names):
        raise ValueError("official team has no name")
    return {"id": _positive_id(identity), "home_id": _positive_id(home), "away_id": _positive_id(away),
            "home_names": names[0], "away_names": names[1], "tip": tip.astimezone(UTC)}


def _bounds(week, start, end):
    if not start <= week <= week + timedelta(days=6) <= end:
        raise ValueError("week outside independently enumerated phase")


def _round_robin(games, teams):
    """Check every ordered pairing and independent game ID, including any postponed fixtures."""
    ids = {game["id"] for game in games}
    pairings = {(game["home_id"], game["away_id"]) for game in games}
    if (len(teams) < 2 or len(ids) != len(games) or len(pairings) != len(games)
            or pairings != {(h, a) for h in teams for a in teams if h != a}):
        raise ValueError("incomplete official round robin")


def _in_week(tip, week):
    return week <= tip.date() < week + timedelta(days=7)


def acb(store, week):
    read = store.fetch(ACB, max_age=_CACHE_AGE)
    label, data = _select_props(read.raw, {"availableFilters", "selectedFilters", "teams", "rounds", "teamsMap"})
    selected, available = data["selectedFilters"], data["availableFilters"]
    year = _year(week)
    seasons = [s for s in available["seasons"] if s["id"] == selected["season"]]
    if (selected["competition"] != 1 or [c["name"] for c in available["competitions"] if c["id"] == 1] != ["Liga Endesa"]
            or len(seasons) != 1 or (seasons[0]["startYear"], seasons[0]["endYear"]) != (year, year + 1)):
        raise ValueError("unverified ACB edition")
    teams = data["teams"]
    team_ids = {_positive_id(team["clubId"]) for team in teams}
    expected_rounds = 2 * (len(teams) - 1)
    rounds = data["rounds"]
    if (len(team_ids) != len(teams) or len(teams) != 18 or len(rounds) != expected_rounds
            or {r["roundNumber"] for r in rounds} != set(range(1, expected_rounds + 1))):
        raise ValueError("incomplete ACB rounds")

    def side(value):
        match = re.fullmatch(re.escape("$" + label + ":props:data:teams:") + "([0-9]+)", str(value))
        if match is None or int(match[1]) >= len(teams):
            raise ValueError("ambiguous ACB team reference")
        return teams[int(match[1])]

    all_games, current = [], []
    for rnd in rounds:
        if len(rnd["matches"]) * 2 != len(teams):
            raise ValueError("incomplete ACB matchday")
        for row in rnd["matches"]:
            if row["seasonStartYear"] != year:
                raise ValueError("wrong ACB match season")
            h, a = side(row["homeTeam"]), side(row["awayTeam"])
            names = ("fullName", "shortName", "abbreviatedName")
            game = _game(row["id"], h["clubId"], a["clubId"], datetime.fromisoformat(row["startDateTime"]),
                         [h.get(k) for k in names], [a.get(k) for k in names])
            all_games.append(game)
            if _in_week(game["tip"], week):
                if row["matchStatus"] in ("POSTPONED", "CANCELLED"):
                    continue
                if row["matchStatus"] not in {"NOT_STARTED", "IN_PROGRESS", "FINALIZED"}:
                    raise ValueError("unconfirmed ACB tip time")
                current.append((game, read))
    _round_robin(all_games, team_ids)
    days = [g["tip"].date() for g in all_games]
    _bounds(week, min(days), max(days))
    return current, [read]


def bcl(store, week):
    read = store.fetch(BCL, max_age=_CACHE_AGE)
    _, data = _select_props(read.raw, {"event", "games", "startSlot", "endSlot"})
    source = data["event"]["fibaSourceDatas"]
    expected = {"competitionCode": "BCL", "competitionType": "Clubs", "ageCategory": "Senior", "gender": "Men",
                "fibaZone": "Europe", "official": "Official", "discipline": "Basketball", "season": _year(week) + 1}
    if any(source.get(k) != v for k, v in expected.items()):
        raise ValueError("unverified FIBA BCL competition")
    current, groups, periods = [], defaultdict(list), set()
    for row in data["games"]:
        if row["competition"]["competitionId"] != source["competitionId"]:
            raise ValueError("mixed FIBA competition")
        rnd = row["round"]
        if rnd["roundCode"] != "RS":
            # Unscheduled playoff placeholders have no bearing on the enumerated regular-season phase.
            continue
        if rnd["roundName"] != "Regular Season" or rnd["gameSystemCode"] != "HA":
            raise ValueError("unverified FIBA regular-season format")
        periods.add((date.fromisoformat(rnd["startDate"][:10]), date.fromisoformat(rnd["endDate"][:10])))
        if not row["gameDateTimeUTC"] or row["gameDateTimeUTC"].startswith("0001-"):
            raise ValueError("undated regular-season fixture")
        tip = datetime.fromisoformat(row["gameDateTimeUTC"])
        if tip.tzinfo is None:
            tip = tip.replace(tzinfo=UTC)
        h, a = row["teamA"], row["teamB"]
        fields = ("officialName", "shortName", "code")
        game = _game(row["gameId"], h["organisationId"], a["organisationId"], tip,
                     [h.get(k) for k in fields], [a.get(k) for k in fields])
        groups[_positive_id(row["groupId"])].append(game)
        if _in_week(game["tip"], week) and not row["isPostponed"]:
            if row["hasTimeGameDateTime"] is not True or row["statusCode"] not in {"INIT", "VALID", "LIVE"}:
                raise ValueError("unconfirmed FIBA tip time")
            current.append((game, read))
    if len(periods) != 1 or len(groups) != 8:
        raise ValueError("incomplete FIBA regular season")
    _bounds(week, *periods.pop())
    all_teams, all_ids = set(), set()
    for group in groups.values():
        teams = {g[k] for g in group for k in ("home_id", "away_id")}
        ids = {g["id"] for g in group}
        if len(teams) != 4 or teams & all_teams or ids & all_ids:
            raise ValueError("invalid FIBA groups")
        _round_robin(group, teams)
        all_teams.update(teams)
        all_ids.update(ids)
    return current, [read]


def lba(store, week):
    read = store.fetch(LBA_SEASONS, max_age=_CACHE_AGE)
    year = _year(week)
    page = read.payload
    pages, seasons = page["pagination"], page["competitions"]
    if pages["pages"] != 1 or pages["count"] != len(seasons) or pages["next"] is not None:
        raise ValueError("incomplete LBA competition index")
    editions = [x for x in seasons if x["year"] == year and x["championship_series_id"] == 1
                and x["ctype_code"] == "RS" and x["cserie_code"] == "A1"]
    if len(editions) != 1:
        raise ValueError("unverified LBA edition")
    edition = _positive_id(editions[0]["id"])
    url = LBA_CALENDAR + edition
    index = store.fetch(url, max_age=_CACHE_AGE)
    competition = index.payload["competition"]
    if (str(competition["id"]) != edition or competition["year"] != year or competition["ctype_code"] != "RS"
            or competition["championship_series_id"] != 1):
        raise ValueError("wrong LBA calendar")
    days = index.payload["filters"]["days"]
    rounds = {r["event_serial"]: r["id"] for r in days}
    if len(rounds) != len(days) or set(rounds) != set(range(1, len(days) + 1)) or len(days) % 2:
        raise ValueError("incomplete LBA round index")
    teams_count = len(days) // 2 + 1
    evidence, games, current = [read, index], [], []
    for serial, day_id in sorted(rounds.items()):
        result = store.fetch(url + f"&d={serial}", max_age=_CACHE_AGE)
        raw = result.payload
        if raw["competition"] != competition or len(raw["matches"]) * 2 != teams_count:
            raise ValueError("incomplete LBA matchday")
        evidence.append(result)
        for row in raw["matches"]:
            if (str(row["championship_id"]) != edition or row["year"] != year or row["day_serial"] != serial
                    or row["championships_day_id"] != day_id):
                raise ValueError("mismatched LBA matchday")
            local = datetime.fromisoformat(row["match_datetime"])
            game = _game(row["id"], row["h_team_id"], row["v_team_id"], local,
                         (row["h_team_name"], row["h_club_code"]), (row["v_team_name"], row["v_club_code"]))
            games.append(game)
            midnight = row["match_hh"] == row["match_mm"] == 0
            if _in_week(game["tip"], week) or (midnight and week <= local.date() < week + timedelta(days=7)):
                if midnight or row["game_status"] not in {"0", "1", "2"}:
                    raise ValueError("unconfirmed LBA tip time")
                current.append((game, result))
    teams = {g[k] for g in games for k in ("home_id", "away_id")}
    if len(teams) != teams_count:
        raise ValueError("incomplete LBA field")
    _round_robin(games, teams)
    dates = [g["tip"].date() for g in games]
    _bounds(week, min(dates), max(dates))
    return current, evidence


READERS = {
    "bkligend": acb, "bkcl": bcl, "bkseriea": lba, "bkbbl": bbl_calendar.read_week,
    "bkfr1": french_elite_calendar.read, "bkfr2": french_elite2_calendar.read,
}
