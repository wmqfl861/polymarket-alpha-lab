"""Verify a BBL regular-season week from all member clubs and the league subscription."""

from collections import defaultdict
from datetime import UTC, datetime, timedelta
import json
import re
from zoneinfo import ZoneInfo


SITE = "https://www.easycredit-bbl.de"
ROUND_INDEX = SITE + "/saison/spielplaene_liga-pokalspiele/hauptrunde"
CLUB = SITE + "/teams/"
SUBSCRIPTION = "https://api.basketball-bundesliga.de/calendar/ical/all-games"
CLUB_PATH = re.compile(re.escape(CLUB) + r"[1-9][0-9]{0,8}")
CACHE_AGE = timedelta(minutes=30)
_NEXT = re.compile(rb'<script id="__NEXT_DATA__" type="application/json">(.*?)</script>', re.S)


def _page(read):
    payloads = _NEXT.findall(read.raw)
    if len(payloads) != 1:
        raise ValueError("missing or ambiguous BBL official page")
    return json.loads(payloads[0])["props"]["pageProps"]


def _field(index, year):
    widgets = [v for k, v in index["preloadedWidgetData"].items() if k.startswith("acf/bbl-main-round-game-schedule-")]
    teams = index["teamNavigatorData"]
    if (len(widgets) != 1 or widgets[0]["activeSeasonId"] != year or year not in widgets[0]["seasonIds"]
            or len(teams) != 18 or widgets[0]["matchDays"] != list(range(1, 2 * (len(teams) - 1) + 1))):
        raise ValueError("unverified BBL regular-season field")
    names = {}
    for team in teams:
        team_id = team["id"]
        if (not isinstance(team_id, str) or not CLUB_PATH.fullmatch(CLUB + team_id)
                or team_id in names or team["seasonIds"] != [year]):
            raise ValueError("incomplete BBL club list")
        labels = {team[k].strip() for k in ("nameFull", "nameShort", "tlc")}
        if "" in labels:
            raise ValueError("missing BBL club name")
        names[team_id] = labels
    return names


def _club_games(read, club, names, year, week):
    data = _page(read)
    if str(data["seasonTeam"]["teamId"]) != club or data["seasonTeam"]["seasonId"] != year:
        raise ValueError("wrong BBL season or club")
    result, seen = {}, set()
    end = week + timedelta(days=7)
    for section, expected_status in (("games", "OFFICIAL"), ("scheduledGames", "PRE")):
        page = data[section]
        finished = section == "games"
        if (page["currentPage"] != 1 or page["totalPages"] < 1
                or page["pageSize"] != 3 or len(page["items"]) != page["pageSize"]):
            raise ValueError("incomplete BBL club game page")
        times = []
        for row in page["items"]:
            if (row["competition"] != "BBL" or row["stage"] != "MAIN_ROUND" or row["seasonId"] != year
                    or row["status"] != expected_status or row["isTBD"] != 0 or row["isHidden"] != 0):
                raise ValueError("unconfirmed BBL game scope or status")
            tip = datetime.fromisoformat(row["scheduledTime"])
            if tip.utcoffset() is None:
                raise ValueError("unconfirmed BBL tip time")
            tip = tip.astimezone(UTC)
            if (finished and tip > read.received_at) or (not finished and tip <= read.received_at):
                raise ValueError("BBL event status disagrees with its source observation")
            times.append(tip)
            game_id = str(row["id"])
            h, a = row["homeTeam"], row["guestTeam"]
            pair = (h["teamId"], a["teamId"])
            if (not re.fullmatch(r"[1-9][0-9]{0,11}", game_id) or game_id in seen or pair[0] == pair[1]
                    or club not in pair or any(t not in names for t in pair)):
                raise ValueError("invalid BBL game identity")
            seen.add(game_id)
            for side in (h, a):
                label = side["name"].strip()
                if not label or side["isForeign"] is not False:
                    raise ValueError("unverified BBL team")
                names[side["teamId"]].add(label)
            if week <= tip.date() < end:
                result[game_id] = (*pair, tip)
        if (times != sorted(times, reverse=finished) or (finished and times[-1].date() >= week)
                or (not finished and times[-1].date() < end)):
            raise ValueError("BBL club page does not span this whole UTC week")
    return result


def _ics_property(lines, name):
    values = [line[len(name) + 1:] for line in lines if line.startswith(name + ":")]
    if len(values) != 1 or not values[0]:
        raise ValueError("missing or ambiguous BBL subscription field")
    return values[0]


def _subscription(raw, names, year, week):
    berlin = ZoneInfo("Europe/Berlin")
    text = re.sub(r"\n[ \t]", "", raw.decode("utf-8-sig").replace("\r\n", "\n")).rstrip("\n")
    header, *events = text.split("\nBEGIN:VEVENT\n")
    if (not header.startswith("BEGIN:VCALENDAR\n") or not text.endswith("\nEND:VEVENT\nEND:VCALENDAR")
            or _ics_property(header.splitlines(), "X-WR-TIMEZONE") != berlin.key
            or _ics_property(header.splitlines(), "X-WR-CALNAME") != "easyCredit BBL - Spielplan"):
        raise ValueError("unverified BBL league subscription")
    by_name = defaultdict(set)
    for team_id, aliases in names.items():
        for alias in aliases:
            by_name[" ".join(alias.casefold().split())].add(team_id)
    listed, ids = {}, set()
    end = week + timedelta(days=7)
    for event in events:
        content, marker, tail = event.partition("\nEND:VEVENT")
        if not marker or tail not in ("", "\nEND:VCALENDAR"):
            raise ValueError("incomplete BBL subscription event")
        lines = content.splitlines()
        title = _ics_property(lines, "SUMMARY")
        uid = _ics_property(lines, "UID")
        if uid in ids:
            raise ValueError("duplicate BBL subscription event")
        ids.add(uid)
        if title.startswith("BBL Pokal Spiel "):
            continue
        if not title.startswith("easyCredit BBL Spiel "):
            raise ValueError("unverified BBL competition")
        sides = title.removeprefix("easyCredit BBL Spiel ").split(" vs ")
        if len(sides) != 2:
            raise ValueError("invalid BBL subscription teams")
        matched = [by_name[" ".join(s.casefold().split())] for s in sides]
        if any(len(group) != 1 for group in matched):
            raise ValueError("ambiguous BBL subscription team")
        pair = tuple(next(iter(group)) for group in matched)
        local = datetime.strptime(_ics_property(lines, "DTSTART"), "%Y%m%dT%H%M%S")
        first = local.replace(tzinfo=berlin)
        if (first.utcoffset() != first.replace(fold=1).utcoffset() or local.year - (local.month < 7) != year
                or pair[0] == pair[1] or pair in listed):
            raise ValueError("ambiguous BBL subscription game")
        tip = first.astimezone(UTC)
        if any(line.startswith(("RRULE:", "RECURRENCE-ID", "RDATE", "EXDATE")) for line in lines):
            raise ValueError("recurring BBL fixture not enumerated")
        if week <= tip.date() < end and any(line.startswith("STATUS:") and line != "STATUS:CONFIRMED" for line in lines):
            raise ValueError("unverified revised BBL subscription fixture")
        listed[pair] = tip
    # The official subscription can omit one undated pairing. Every in-week pairing must also
    # appear on both club pages; a partial/empty subscription cannot verify an empty week.
    expected = {(home, away) for home in names for away in names if home != away}
    if len(expected - listed.keys()) > 1:
        raise ValueError("incomplete BBL season subscription")
    return {(*pair, tip) for pair, tip in listed.items() if week <= tip.date() < end}


def read_week(store, week):
    index = store.fetch(ROUND_INDEX, max_age=CACHE_AGE)
    year = week.year - (week.month < 7)
    names = _field(_page(index), year)
    subscription = store.fetch(SUBSCRIPTION, max_age=CACHE_AGE)
    evidence = [index, subscription]
    clubs = {}
    appearances = defaultdict(dict)
    for club in sorted(names):
        read = store.fetch(CLUB + club, max_age=CACHE_AGE)
        evidence.append(read)
        clubs[club] = read
        for match, details in _club_games(read, club, names, year, week).items():
            appearances[match][club] = details
    listed = _subscription(subscription.raw, names, year, week)
    current, pairs = [], set()
    for identity, by_club in sorted(appearances.items()):
        home, away, tip = next(iter(by_club.values()))
        if by_club.keys() != {home, away} or by_club[home] != by_club[away] or (home, away, tip) in pairs:
            raise ValueError("BBL clubs disagree on a fixture")
        pairs.add((home, away, tip))
        game = {"id": identity, "home_id": home, "away_id": away, "tip": tip,
                "home_names": sorted(names[home]), "away_names": sorted(names[away])}
        current.append((game, clubs[home]))
    if pairs != listed:
        raise ValueError("BBL club fixtures disagree with the subscription")
    return current, evidence
