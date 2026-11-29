"""Read the complete men's Élite 2 regular season from Stade Rochelais' official round tables."""

from datetime import UTC, date, datetime, time, timedelta
from html.parser import HTMLParser
import re
from time import monotonic
from zoneinfo import ZoneInfo


CALENDAR = "https://basket.staderochelais.com/les-equipes/elite-2/calendrier-elite-2"
TEAMS = 20
ROUNDS = 2 * (TEAMS - 1)
DAY = timedelta(days=1)
PARIS = ZoneInfo("Europe/Paris")
_WEEKDAYS = "Lundi Mardi Mercredi Jeudi Vendredi Samedi Dimanche".split()
_MONTHS = "janvier février mars avril mai juin juillet août septembre octobre novembre décembre".split()
_HEADERS = ["Date", "Domicile", "Dom.", "Score", "Extérieur", "Ext.", "Statut"]
_ROUND_LABELS = ["1re", *(f"{number}e" for number in range(2, ROUNDS + 1))]
_OPTIONS = {f"?j={label}-journee": (number, label + " journée")
            for number, label in enumerate(_ROUND_LABELS, 1)}
_URLS = frozenset(CALENDAR + "/" + option for option in _OPTIONS) | {CALENDAR}


def is_calendar_url(url):
    """Only the public landing page and its 38 canonical, single-round links."""
    return isinstance(url, str) and url in _URLS


class _RoundPage(HTMLParser):
    def __init__(self, raw):
        super().__init__()
        self.canonical = []
        self.timezones = []
        self.headings = []
        self.options = {}
        self.selected = []
        self.table_count = 0
        self.in_table = self.in_select = self.in_script = False
        self.section = self.row = self.target = None
        self.headers = []
        self.fixtures = []
        self.parts = []
        self.feed(raw.decode("utf-8"))
        self.close()

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == "link" and attrs.get("rel") == "canonical":
            self.canonical.append(attrs.get("href"))
        elif tag == "script":
            self.in_script = True
        elif tag == "h1":
            self.target = "h1"
            self.parts = []
        elif tag == "select":
            self.in_select = "form-control" in attrs.get("class", "").split()
        elif tag == "option" and self.in_select:
            self.option = attrs.get("value")
            if self.option in self.options:
                raise ValueError("duplicate Élite 2 round option")
            if "selected" in attrs:
                self.selected.append(self.option)
            self.target = "option"
            self.parts = []
        elif tag == "table":
            if self.in_table:
                raise ValueError("nested Élite 2 calendar table")
            self.in_table = "leaderboard" in attrs.get("class", "").split()
            self.table_count += self.in_table
        elif self.in_table and tag in {"thead", "tbody"}:
            self.section = tag
        elif self.in_table and tag == "tr":
            if self.section is None or self.row is not None:
                raise ValueError("ambiguous Élite 2 row")
            self.row = []
        elif self.row is not None and tag in {"th", "td"}:
            if self.target or tag != ("th" if self.section == "thead" else "td"):
                raise ValueError("ambiguous Élite 2 cell")
            self.target = "cell"
            self.parts = []

    def handle_data(self, data):
        if self.target:
            self.parts.append(data)
        if self.in_script and "var DrupalAngularConfig=" in data:
            self.timezones.extend(re.findall(r'\btimezone:"([^"]*)"', data.replace(r"\/", "/")))

    def handle_endtag(self, tag):
        # The publisher closes its two date <td> cells with </th> in the delivered HTML.
        if self.target == "cell" and tag in {"td", "th"}:
            self.row.append(" ".join("".join(self.parts).split()))
            self.target = None
        elif tag == "option" and self.target == "option":
            self.options[self.option] = " ".join("".join(self.parts).split())
            self.target = None
        elif tag == "h1" and self.target == "h1":
            self.headings.append(" ".join("".join(self.parts).split()))
            self.target = None
        elif tag == "tr" and self.in_table:
            if self.target or self.row is None:
                raise ValueError("incomplete Élite 2 row")
            (self.headers if self.section == "thead" else self.fixtures).append(self.row)
            self.row = None
        elif tag in {"thead", "tbody"} and self.in_table:
            self.section = None
        elif tag == "table":
            self.in_table = False
        elif tag == "select":
            self.in_select = False
        elif tag == "script":
            self.in_script = False

    def round_number(self):
        if (self.canonical != [CALENDAR] or self.headings != ["Calendrier Élite 2"]
                or self.timezones != [PARIS.key] or self.headers != [_HEADERS]
                or self.table_count != 1 or self.in_table or self.row is not None
                or self.options != {key: label for key, (_, label) in _OPTIONS.items()}
                or len(self.selected) != 1 or self.selected[0] not in _OPTIONS
                or len(self.fixtures) != TEAMS // 2):
            raise ValueError("unverified Élite 2 round or calendar edition")
        return _OPTIONS[self.selected[0]][0]


def _local_day(text):
    fields = text.split()
    if len(fields) != 4 or fields[2] not in _MONTHS or not re.fullmatch(r"(?:1er|[0-9]{1,2})", fields[1]):
        raise ValueError("missing Élite 2 fixture date")
    day = date(int(fields[3]), _MONTHS.index(fields[2]) + 1, int(fields[1].removesuffix("er")))
    if fields[0] != _WEEKDAYS[day.weekday()]:
        raise ValueError("Élite 2 weekday disagrees with date")
    return day


def _tip(day, value, status, start, end):
    if status == "à venir" and re.fullmatch(r"[0-2][0-9]:[0-5][0-9]", value):
        local = datetime.combine(day, time.fromisoformat(value), PARIS)
        if local.utcoffset() != local.replace(fold=1).utcoffset():
            raise ValueError("ambiguous Élite 2 clock time")
        return local.astimezone(UTC)
    if status in {"Terminé", "Prol."}:
        if not re.fullmatch(r"[0-9]+\s*-\s*[0-9]+", value):
            raise ValueError("unverified Élite 2 final score")
    elif status != "à venir":
        raise ValueError("unverified Élite 2 schedule status")
    # A date without a tip can overlap the previous UTC day near midnight.
    midnight = datetime.combine(day, time.min, PARIS)
    if midnight < end and midnight + DAY > start:
        raise ValueError("Élite 2 calendar has no confirmed time for this week")
    return None


def read(store, week):
    """Return weekly fixtures and the archived source responses needed to justify their count."""
    year = week.year - (week.month < 7)
    start = datetime.combine(week, time.min, UTC)
    end = start + 7 * DAY
    # Limit cold fetches on the existing capture timer. Already archived rounds are reusable
    # on a later tick if slow public responses interrupt a first pass.
    deadline = monotonic() + 35
    index = store.fetch(CALENDAR, max_age=timedelta(minutes=30))
    landing = _RoundPage(index.raw)
    selected = landing.round_number()
    names, pairs, days, games, evidence = {}, set(), set(), [], []
    for option, (number, _) in _OPTIONS.items():
        if number == selected:
            response, page = index, landing
        else:
            if monotonic() >= deadline:
                raise ValueError("Élite 2 season refresh time limit reached")
            # Spread refreshes between rounds. Near the publisher's current round, refresh
            # more often so that changes to imminent fixtures enter the next observations.
            minutes = 30 + number % 7 if abs(number - selected) <= 2 else 240 + number
            response = store.fetch(CALENDAR + "/" + option, max_age=timedelta(minutes=minutes))
            page = _RoundPage(response.raw)
        if page.round_number() != number:
            raise ValueError("Élite 2 page served a different round")
        evidence.append(response)
        day, teams = None, set()
        for cells in page.fixtures:
            if len(cells) != 10:
                raise ValueError("incomplete Élite 2 fixture row")
            date_text, short_date, home_name, home, _, clock, _, away_name, away, status = cells
            if date_text != "=":
                day = _local_day(date_text)
            if (day is None or day.strftime("%d.%m") != short_date
                    or day.year - (day.month < 7) != year):
                raise ValueError("unverified Élite 2 fixture date or season")
            days.add(day)
            for code, name in ((home, home_name), (away, away_name)):
                if (not re.fullmatch(r"[A-Z]{2,4}", code) or not name or code in teams
                        or names.setdefault(code, name) != name):
                    raise ValueError("ambiguous Élite 2 team identity")
                teams.add(code)
            if (home, away) in pairs:
                raise ValueError("duplicate Élite 2 regular-season fixture")
            pairs.add((home, away))
            tip = _tip(day, clock, status, start, end)
            if tip is not None and start <= tip < end:
                if tip < response.received_at:
                    raise ValueError("Élite 2 scheduled tip precedes its source observation")
                # The calendar publishes team codes and a double round robin, without match IDs.
                # A directed pairing names exactly one fixture in this competition and season.
                edition = f"bkfr2/{year}-{year + 1}/"
                game = {"id": edition + home + "-" + away, "home_id": edition + home, "away_id": edition + away,
                        "home_names": [home_name, home], "away_names": [away_name, away], "tip": tip}
                games.append((game, response))
    if (len(names) != TEAMS or len(set(names.values())) != TEAMS
            or pairs != {(h, a) for h in names for a in names if h != a}
            or not min(days) <= week <= week + 6 * DAY <= max(days)):
        raise ValueError("Élite 2 season fails to span this week or every ordered pairing")
    games.sort(key=lambda item: (item[0]["tip"], item[0]["id"]))
    return games, evidence
