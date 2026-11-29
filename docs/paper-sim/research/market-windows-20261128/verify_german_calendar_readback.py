"""Verify the research receipt offline. Pass the directory holding the original downloaded pages."""

import argparse
from collections import defaultdict
from datetime import UTC, date, datetime, timedelta
from hashlib import sha256
import json
from pathlib import Path
import re
from zoneinfo import ZoneInfo


def next_props(body):
    parts = re.findall(rb'<script id="__NEXT_DATA__" type="application/json">(.*?)</script>', body, re.S)
    if len(parts) != 1:
        raise ValueError("expected one official page payload")
    return json.loads(parts[0])["props"]["pageProps"]


def week_for(tip):
    day = tip.date()
    return (day - timedelta(days=day.weekday())).isoformat()


def team_label(value):
    return " ".join(value.casefold().split())


def check(receipt, raw_dir):
    german = receipt["german"]
    all_refs = [*german["evidence"], german["additional_broadcaster"], *receipt["france"]["sources"]]
    originals = {}
    for ref in all_refs:
        body = (raw_dir / ref["local_source"]).read_bytes()
        assert sha256(body).hexdigest() == ref["sha256"] and len(body) == ref["bytes"]
        originals[ref["public_url"]] = body

    base = "https://www.easycredit-bbl.de"
    index = next_props(originals[base + "/saison/spielplaene_liga-pokalspiele/hauptrunde"])
    teams = {x["id"]: x for x in index["teamNavigatorData"]}
    assert len(teams) == 18
    widget, = [v for k, v in index["preloadedWidgetData"].items() if k.startswith("acf/bbl-main-round-game-schedule-")]
    assert widget["activeSeasonId"] == 2026 and widget["matchDays"] == list(range(1, 35))

    report = {week: {} for week in german["fixtures"]}
    appearances = defaultdict(dict)
    names = defaultdict(set)
    for identity, source in teams.items():
        assert source["seasonIds"] == [2026]
        for name in ("nameShort", "nameFull", "tlc"):
            names[team_label(source[name])].add(identity)
        club = next_props(originals[base + "/teams/" + identity])
        assert str(club["seasonTeam"]["teamId"]) == identity and club["seasonTeam"]["seasonId"] == 2026
        for group, finished in (("games", True), ("scheduledGames", False)):
            page = club[group]
            assert page["currentPage"] == 1 and page["pageSize"] == len(page["items"]) == 3
            times = []
            for game in page["items"]:
                assert game["seasonId"] == 2026 and game["competition"] == "BBL" and game["stage"] == "MAIN_ROUND"
                assert (game["isTBD"], game["isHidden"]) == (0, 0) and game["status"] == ("OFFICIAL" if finished else "PRE")
                h, a = game["homeTeam"], game["guestTeam"]
                assert h["isForeign"] is a["isForeign"] is False and h["teamId"] != a["teamId"]
                assert identity in (h["teamId"], a["teamId"])
                for team in (h, a):
                    names[team_label(team["name"])].add(team["teamId"])
                tip = datetime.fromisoformat(game["scheduledTime"]).astimezone(UTC)
                times.append(tip)
                week = week_for(tip)
                if week in report:
                    seen = appearances[week, game["id"]]
                    assert identity not in seen
                    seen[identity] = (h["teamId"], a["teamId"], tip.isoformat())
            assert times == sorted(times, reverse=finished)
            for start in map(date.fromisoformat, report):
                if finished:
                    assert times[-1].date() < start
                else:
                    assert times[-1].date() >= start + timedelta(days=7)

    for (week, match), by_team in appearances.items():
        assert len(set(by_team.values())) == 1
        home, away, tip = next(iter(by_team.values()))
        assert set(by_team) == {home, away}
        report[week][match] = {"home_id": home, "away_id": away, "tip_utc": tip}

    assert report == german["fixtures"]
    ics = originals["https://api.basketball-bundesliga.de/calendar/ical/all-games"].decode()
    unfolded = ics.replace("\r\n", "\n").replace("\n ", "")
    assert unfolded.startswith("BEGIN:VCALENDAR") and "X-WR-TIMEZONE:Europe/Berlin" in unfolded
    listed, cups = {}, 0
    for event in unfolded.split("BEGIN:VEVENT")[1:]:
        title = re.search(r"^SUMMARY:(.+)$", event, re.M)[1]
        if title.startswith("BBL Pokal Spiel "):
            cups += 1
            continue
        assert title.startswith("easyCredit BBL Spiel ")
        sides = title.removeprefix("easyCredit BBL Spiel ").split(" vs ")
        (home,), (away,) = (names[team_label(side)] for side in sides)
        assert (home, away) not in listed
        local = datetime.strptime(re.search(r"^DTSTART:(.+)$", event, re.M)[1], "%Y%m%dT%H%M%S")
        listed[home, away] = local.replace(tzinfo=ZoneInfo("Europe/Berlin")).astimezone(UTC)
    assert len(listed) == 305 and cups == 20
    assert {(h, a) for h in teams for a in teams if h != a} - listed.keys() == {("486", "426")}
    for week, games in report.items():
        subscription = {(*pair, tip.isoformat()) for pair, tip in listed.items() if week_for(tip) == week}
        assert subscription == {(g["home_id"], g["away_id"], g["tip_utc"]) for g in games.values()}
    return {week: len(games) for week, games in sorted(report.items())}


if __name__ == "__main__":
    args = argparse.ArgumentParser(description=__doc__)
    args.add_argument("raw_directory", type=Path)
    parsed = args.parse_args()
    receipt_path = Path(__file__).with_name("german-french-calendar-investigation.json")
    counts = check(json.loads(receipt_path.read_text()), parsed.raw_directory)
    print(json.dumps(counts, sort_keys=True))
