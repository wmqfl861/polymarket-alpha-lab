"""Read French men's regular-season basketball from Roanne's complete championship calendar."""

from __future__ import annotations

import re
import unicodedata
from collections import Counter
from datetime import UTC, date, datetime, time, timedelta
from hashlib import sha256
from html.parser import HTMLParser
from xml.etree import ElementTree as ET
from zoneinfo import ZoneInfo

CALENDAR_URL = "https://www.chorale-roanne.com/championnat/"
_PARIS = ZoneInfo("Europe/Paris")
_MONTHS = (
    "janv.",
    "févr.",
    "mars",
    "avr.",
    "mai",
    "juin",
    "juil.",
    "août",
    "sept.",
    "oct.",
    "nov.",
    "déc.",
)
_DAYS = ("lun", "mar", "mer", "jeu", "ven", "sam", "dim")
_VOID = frozenset(
    [
        "area",
        "base",
        "br",
        "col",
        "embed",
        "hr",
        "img",
        "input",
        "link",
        "meta",
        "param",
        "source",
        "track",
        "wbr",
    ]
)
_FIELD_SIZE = 16


class _Championship(HTMLParser):
    """Keep only the club's standings and calendar panels and their page identity."""

    def __init__(self):
        super().__init__()
        self.document = ET.Element("document")
        self.stack = [self.document]
        self.canonicals = []
        self.titles = []
        self.in_title = False

    def handle_starttag(self, tag, attrs):
        values = {k: v or "" for k, v in attrs}
        if tag == "title":
            self.in_title = True
            self.titles.append("")
        if tag == "link" and "canonical" in values.get("rel", "").split():
            self.canonicals.append(values.get("href"))
        if len(self.stack) == 1 and not (
            tag == "section"
            and values.get("data-panneau") in {"calendrier", "classement"}
        ):
            return
        if tag not in _VOID:
            self.stack.append(ET.SubElement(self.stack[-1], tag, values))

    def handle_startendtag(self, tag, attrs):
        self.handle_starttag(tag, attrs)
        if tag not in _VOID:
            self.handle_endtag(tag)

    def handle_endtag(self, tag):
        if tag == "title":
            self.in_title = False
        if len(self.stack) > 1 and tag not in _VOID:
            if self.stack[-1].tag != tag:
                raise ValueError("malformed championship panel")
            self.stack.pop()

    def handle_data(self, data):
        if self.in_title:
            self.titles[-1] += data
        if len(self.stack) > 1 and data.strip():
            text = ET.SubElement(self.stack[-1], "_text")
            text.text = data


def _one(items):
    if len(items) != 1:
        raise ValueError("missing or ambiguous championship element")
    return items[0]


def _class(element, value):
    return value in element.get("class", "").split()


def _text(element):
    return " ".join(" ".join(element.itertext()).split())


def _name(value):
    key = " ".join(unicodedata.normalize("NFC", value).casefold().split())
    if not key or any(
        ch.isdigit() or not (ch.isalpha() or ch in " -’'/.") for ch in key
    ):
        raise ValueError("invalid team name in championship calendar")
    return key


def _clock(row, week_start, week_end, season):
    when = _one([e for e in row.findall("div") if _class(e, "v2-rencontre-quand")])
    label = _text(
        _one([e for e in when.findall("span") if not _class(e, "v2-rencontre-live")])
    )
    clocks = when.findall("i")
    clock = _text(_one(clocks)) if clocks else ""
    state = _text(
        _one([e for e in row.findall("div") if _class(e, "v2-rencontre-score")])
    )
    status = {state.casefold(), label.casefold()}
    if status & {"reporté", "reportée"}:
        raise ValueError("postponed fixture lacks a confirmed replacement time")
    cancellation = {"annulé", "annulée", "annulation"}
    if status & cancellation:
        if (
            state.casefold() not in cancellation | {"vs"}
            or row.get("data-fini")
            or row.get("data-score")
        ):
            raise ValueError("cancelled fixture has a conflicting result")
        return None, None
    raw = row.get("data-debut")
    if raw is None:
        hint = re.fullmatch(
            r"(Semaine|Week-end) du (\d{1,2})(?:er)? (\S+)", f"{label} {clock}"
        )
        if not hint or hint[3] not in _MONTHS or state != "vs":
            raise ValueError("undated fixture without a bounded provisional period")
        month = _MONTHS.index(hint[3]) + 1
        anchor = date(season + (month < 7), month, int(hint[2]))
        # Use the whole local Monday–Sunday for either published time hint. In UTC
        # Sunday night can belong to the next French calendar week.
        monday = anchor - timedelta(days=anchor.weekday())
        start = datetime.combine(monday, time.min, _PARIS).astimezone(UTC)
        end = datetime.combine(monday + timedelta(days=7), time.min, _PARIS).astimezone(
            UTC
        )
        if start < week_end and week_start < end:
            raise ValueError(
                "requested week overlaps a provisional championship fixture"
            )
        return None, anchor

    tip = datetime.fromisoformat(raw)
    if tip.utcoffset() != timedelta(0):
        raise ValueError("championship game lacks an explicit UTC tip")
    local = tip.astimezone(_PARIS)
    if local.year - (local.month < 7) != season:
        raise ValueError("wrong season for dated championship fixture")
    displayed = re.fullmatch(r"(\S+) (\d{1,2})(?:er)? (\S+)", label)
    if not displayed or (displayed[1], int(displayed[2]), displayed[3]) != (
        _DAYS[local.weekday()],
        local.day,
        _MONTHS[local.month - 1],
    ):
        raise ValueError("local match date disagrees with published UTC time")
    played = row.get("data-fini") == row.get("data-score") == "1" and re.fullmatch(
        r"\d+ [–-] \d+", state
    )
    if clock and clock != local.strftime("%H:%M"):
        raise ValueError("local game clock disagrees with published UTC time")
    if not played and (
        state != "vs" or not clock or row.get("data-fini") or row.get("data-score")
    ):
        raise ValueError("unverified championship game state or time")
    return tip, local.date()


def read(store, week):
    """Return confirmed UTC fixtures and the archived source for a fully enumerated week."""
    response = store.fetch(CALENDAR_URL, max_age=timedelta(minutes=30))
    page = _Championship()
    page.feed(response.raw.decode("utf-8"))
    page.close()
    if (
        len(page.stack) != 1
        or page.canonicals != [CALENDAR_URL]
        or page.titles != ["Classement et résultats Betclic ÉLITE - Chorale Roanne"]
    ):
        raise ValueError("unverified French top-division championship page")

    standing = _one(page.document.findall('./section[@data-panneau="classement"]'))
    roster = {}
    for row in standing.iter("li"):
        if not _class(row, "v2-cl-ligne"):
            continue
        badge = _one(
            [span for span in row.findall("span") if _class(span, "v2-cl-club")]
        )
        label = _text(_one(badge.findall("b")))
        key = _name(label)
        if key in roster:
            raise ValueError("duplicate team on championship standings")
        roster[key] = label
    if len(roster) != _FIELD_SIZE:
        raise ValueError("incomplete or ambiguous regular-season team field")

    schedule = _one(page.document.findall('./section[@data-panneau="calendrier"]'))
    panels = schedule.findall("./div[@data-panneau-journee]")
    expected_rounds = Counter(range(1, 2 * len(roster) - 1))
    if (
        Counter(int(p.get("data-panneau-journee")) for p in panels) != expected_rounds
        or Counter(
            int(b.get("data-journee"))
            for b in schedule.findall(".//button[@data-journee]")
        )
        != expected_rounds
    ):
        raise ValueError("incomplete regular-season rounds")
    if week.weekday() != 0:
        raise ValueError("expected UTC week starting Monday")
    season = week.year - (week.month < 7)
    start = datetime.combine(week, time.min, UTC)
    end = start + timedelta(days=7)
    dates, seen, result = [], set(), []
    # The club publishes names, without federation IDs. The ordered pair is stable
    # within its double round robin even when the round or tip time changes.
    team_ids = {
        key: "roanne-elite/club/" + sha256(key.encode()).hexdigest() for key in roster
    }
    for panel in panels:
        teams = []
        rows = [e for e in panel.findall("div") if _class(e, "v2-rencontre")]
        for row in rows:
            sides = [e for e in row.findall("div") if _class(e, "v2-rencontre-eq")]
            if (
                len(sides) != 2
                or _class(sides[0], "est-droite")
                or not _class(sides[1], "est-droite")
            ):
                raise ValueError("missing ordered home and away teams")
            labels = [
                _text(
                    _one(
                        [
                            e
                            for e in side.findall("span")
                            if _class(e, "v2-rencontre-nom")
                        ]
                    )
                )
                for side in sides
            ]
            home, away = [_name(label) for label in labels]
            if home not in roster or away not in roster or (home, away) in seen:
                raise ValueError("unknown team or duplicate championship fixture")
            seen.add((home, away))
            teams.extend((home, away))
            tip, day = _clock(row, start, end, season)
            if day:
                dates.append(day)
            if tip is not None and start <= tip < end:
                pair = sha256((home + "\0" + away).encode()).hexdigest()
                result.append(
                    (
                        {
                            "id": f"roanne-elite/{season}/{pair}",
                            "home_id": team_ids[home],
                            "away_id": team_ids[away],
                            "tip": tip,
                            "home_names": sorted({labels[0], roster[home]}),
                            "away_names": sorted({labels[1], roster[away]}),
                        },
                        response,
                    )
                )
        if len(teams) != len(roster) or set(teams) != set(roster):
            raise ValueError("incomplete or conflicting championship matchday")
    if seen != {(h, a) for h in roster for a in roster if h != a}:
        raise ValueError("incomplete regular-season double round robin")
    if not dates or not min(dates) <= week <= week + timedelta(days=6) <= max(dates):
        raise ValueError("outside the independently enumerated regular season")
    return result, [response]
