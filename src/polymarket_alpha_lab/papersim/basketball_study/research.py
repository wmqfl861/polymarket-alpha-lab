"""Daily basketball research routines from the registered basketball_feed source."""
from __future__ import annotations
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
import math
import re
import time
import unicodedata
from urllib.parse import urlencode, urlsplit
from urllib.request import ProxyHandler, Request, build_opener
from zoneinfo import ZoneInfo
from polymarket_alpha_lab.papersim import espn_nba
from . import bbl
from . import models
from . import public_data as common
from .public_data import clean_label, document_digest, number, numeric_id, record, rows, stamp, utc_iso

GAMMA = common.pm.GAMMA_BASE_URL
CLOB = common.pm.CLOB_BASE_URL
ESPN = "https://site.api.espn.com/apis/site/v2/sports/basketball"
EUROLEAGUE = "https://api-live.euroleague.net/v2/competitions"
VTB = "https://api.vtb-league.com/v2/leagues/vtb/seasons"
BBL_CALENDAR = "https://api.basketball-bundesliga.de/calendar/ical/all-games"
BBL_HISTORY_SOURCE = "https://www.betexplorer.com/basketball/germany/bbl/results/"
BERLIN = ZoneInfo("Europe/Berlin")
POLICY_VERSION = "basketball-league-admission-20261119-v1"
NBA_REPORT_KEYS = {models.NBA_VERSION: "nba", models.NBA_RATINGS_VERSION: "nba_ratings"}
INDEPENDENT_LEAGUES = frozenset({"nba", *models.EURO_CODES, "bkvtb", "bkbbl"})
CONDITION_ID = re.compile(r"0x[0-9a-fA-F]{64}")
EXPLICIT_OT = "full_game_including_overtime"
AMBIGUOUS_OT = "overtime_unverified"
_RESOLUTION_HOSTS = {
    "cbb": {"ncaa.com"}, "cwbb": {"ncaa.com"},
    "nba": {"nba.com"}, "wnba": {"wnba.com"}, "euroleague": {"euroleaguebasketball.net"},
    "bkeurocup": {"euroleaguebasketball.net"}, "bkvtb": {"vtb-league.com"},
    "bkbbl": {"easycredit-bbl.de"}, "bkligend": {"acb.com"}, "bkseriea": {"legabasket.it"},
    "bkfr1": {"lnb.fr"}, "bkfr2": {"lnb.fr"}, "bkcl": {"championsleague.basketball", "fiba.basketball"},
}
_NBA_PM_CODES = {"GS": "gsw", "NY": "nyk", "SA": "sas", "UTAH": "uta", "WSH": "was", "NO": "nop"}
_NBA_ALIASES = {"LAC": ("LA Clippers", "Los Angeles Clippers"), "POR": ("Portland Trail Blazers", "Blazers")}
_EURO_ALIASES = {
    "asvel": ("LDLC ASVEL Villeurbanne", "Lyon-Villeurbanne", "ASVEL", "Lyon Villeurbanne"),
    "baskonia": ("Baskonia", "Kosner Baskonia Vitoria-Gasteiz", "Baskonia Vitoria Gasteiz"),
    "bayern": ("Bayern Munchen", "Bayern Munich", "FC Bayern Munich"),
    "besiktas": ("Besiktas", "Besiktas Fuzul Istanbul", "Besiktas Fibabanka"),
    "bologna": ("Virtus Bologna", "Virtus Segafredo Bologna", "Virtus Olidata Bologna"),
    "crvena zvezda": ("Crvena Zvezda", "Crvena Zvezda Meridianbet Belgrade", "Crvena Zvezda Belgrade", "Red Star Belgrade"),
    "fenerbahce": ("Fenerbahce", "Fenerbahce Tarfin Istanbul", "Fenerbahce Beko Istanbul"),
    "hapoel tel aviv": ("Hapoel Tel Aviv", "Hapoel IBI Tel Aviv", "Hapoel Tel Aviv BC"),
    "maccabi tel aviv": ("Maccabi Tel Aviv", "Maccabi Playtika Tel Aviv", "Maccabi Rapyd Tel Aviv"),
    "milano": ("Olimpia Milano", "Armani Olimpia Milan", "EA7 Emporio Armani Milan", "Milano", "Milan"),
    "olympiacos": ("Olympiacos", "Olympiacos Piraeus"),
    "panathinaikos": ("Panathinaikos", "Panathinaikos AKTOR Athens", "Panathinaikos Athens"),
    "partizan": ("Partizan", "Partizan Belgrade", "Partizan Mozzart Bet Belgrade"),
    "valencia": ("Valencia", "Valencia Basket", "Valencia Basket Club"),
    "zalgiris": ("Zalgiris", "Zalgiris Kaunas", "BC Zalgiris Kaunas"),
    "dubai": ("Dubai", "Dubai Basketball", "BC Dubai"),
    "barcelona": ("Barcelona", "FC Barcelona", "Barca"),
    "anadolu efes": ("Anadolu Efes", "Anadolu Efes Istanbul", "Anadolu Efes SK"),
    "monaco": ("AS Monaco", "Monaco", "AS Monaco Basket"),
}
_SCHEDULE_AGE = timedelta(minutes=10)
_REPORT_AGE = timedelta(hours=2)
_TIP_TOLERANCE = timedelta(minutes=15)
_BBL_CALENDAR_NAMES = {
    "ALBA BERLIN": "Alba Berlin", "BMA365 Bamberg Baskets": "Bamberg", "Basketball Löwen Braunschweig": "Basketball Braunschweig",
    "EWE Baskets Oldenburg": "Oldenburg", "FC Bayern München Basketball": "Bayern", "Fitness First Würzburg Baskets": "Wurzburg",
    "MHP RIESEN Ludwigsburg": "Ludwigsburg", "NINERS Chemnitz": "Chemnitz", "Phoenix Hagen": "Phoenix Hagen",
    "RASTA Vechta": "Vechta", "ROSTOCK SEAWOLVES": "Rostock", "SKYLINERS": "Frankfurt", "SYNTAINICS MBC": "Syntainics MBC",
    "Science City Jena": "Jena", "Telekom Baskets Bonn": "Bonn", "VET-CONCEPT Gladiators Trier": "Trier",
    "Veolia Towers Hamburg": "Hamburg", "ratiopharm ulm": "Ulm",
}


class _ProviderOpener:
    def open(self, url, *, timeout_seconds):
        headers = {"Accept": "application/json", "Accept-Encoding": "identity", "User-Agent": "Mozilla/5.0"}
        if url.startswith(EUROLEAGUE + "/"):
            headers["Referer"] = "https://www.euroleaguebasketball.net/"
        request = Request(url, headers=headers, method="GET")
        return build_opener(ProxyHandler({}), common.pm._NoRedirect()).open(request, timeout=timeout_seconds)


def _get(url, deadline, clock, limit=4 * 1024**2):
    budget = common.public_budget(deadline, limit=limit)
    return common._public(url, budget, clock, _ProviderOpener())


def _get_safe(url, deadline, clock, limit=4 * 1024**2):
    try:
        return _get(url, deadline, clock, limit)
    except Exception:
        return None, None


def _name(value):
    value = unicodedata.normalize("NFKD", clean_label(value).casefold())
    no_marks = "".join(character for character in value if not unicodedata.combining(character))
    return " ".join(re.findall(r"[^\W_]+", no_marks, flags=re.UNICODE))


_EURO_NAMES = {_name(value): key for key, values in _EURO_ALIASES.items() for value in values}


def _aliases(values, league):
    plain = {_name(value) for value in values if _name(value)}
    if league in models.EURO_LEAGUES:
        return plain | {_EURO_NAMES.get(value, value) for value in plain}
    return plain


def _fixture_side_aliases(fixture, side):
    return _aliases([fixture.get(side), fixture.get(f"{side}_alias"), fixture.get(f"{side}_abbr")], fixture["league"])


def _side_matches(fixture, side, text):
    if not isinstance(text, str):
        return False
    if _fixture_side_aliases(fixture, side) & _aliases((text,), fixture["league"]):
        return True
    if fixture["league"] != "nba":
        return False
    aliases = _fixture_side_aliases(fixture, side)
    return any(_name(text) in _nba_names(team, display) and aliases & _nba_names(team, display)
               for team, (_, display) in espn_nba.NBA_TEAMS.items())


def _nba_names(code, name):
    short = _NBA_PM_CODES.get(code, code.lower())
    mascot = "Trail Blazers" if code == "POR" else name.split()[-1]
    return _aliases([code, name, short, mascot, *_NBA_ALIASES.get(code, ())], "nba")


def _espn_state(status):
    name = status.get("name")
    if name in {"STATUS_CANCELED", "STATUS_CANCELLED", "STATUS_ABANDONED"}:
        return "cancelled"
    if name in {"STATUS_POSTPONED", "STATUS_SUSPENDED", "STATUS_DELAYED"}:
        return "postponed"
    if name == "STATUS_FINAL" and status.get("state") == "post" and status.get("completed") is True:
        return "final"
    if name == "STATUS_SCHEDULED" and status.get("state") == "pre" and status.get("completed") is False:
        return "scheduled"
    return "started" if status.get("state") == "in" else "unconfirmed"


def _espn_fixture(raw, provider="espn:nba", *, summary=False):
    competitions = rows(raw.get("competitions"))
    if len(competitions) != 1:
        return None
    competition = competitions[0]
    kickoff = stamp(competition.get("date"))
    identity = numeric_id(raw.get("id"))
    if not identity or numeric_id(competition.get("id")) != identity or kickoff is None:
        return None
    if not summary and (stamp(raw.get("date")) != kickoff or raw.get("status") != competition.get("status")):
        return None
    status = record(competition.get("status"))
    state = _espn_state(record(status.get("type")))
    period = status.get("period")
    slots = rows(competition.get("competitors"))
    if len(slots) != 2 or {item.get("homeAway") for item in slots} != {"home", "away"}:
        return None
    if provider == "espn:nba" and state == "final":
        periods = [[number(line.get("displayValue", line.get("value"))) for line in rows(item.get("linescores"))] for item in slots]
        if (not all(len(line) >= 4 and all(value is not None and value >= 0 and value.is_integer() for value in line)
                    for line in periods) or len(periods[0]) != len(periods[1])
                or any(sum(line) != number(item.get("score")) for line, item in zip(periods, slots))
                or type(period) is int and period != len(periods[0])):
            return None
        period = len(periods[0])
    row = {"id": identity, "provider": provider, "kickoff": utc_iso(kickoff), "state": state,
           "neutral": competition.get("neutralSite") is True, "season_type": record(raw.get("season")).get("type"),
           "season_end_year": record(raw.get("season")).get("year"), "overtime": period > 4 if type(period) is int else None}
    for item in slots:
        side, team = item["homeAway"], record(item.get("team"))
        code, team_id = team.get("abbreviation"), numeric_id(team.get("id"))
        if not code or not team_id or team_id != numeric_id(item.get("id")):
            return None
        row[f"{side}_id"], row[f"{side}_code"] = team_id, code
        row[f"{side}_names"] = sorted({value for key in ("displayName", "shortDisplayName", "name", "abbreviation")
                                       if isinstance((value := team.get(key)), str) and value})
        if state == "final":
            score = number(item.get("score"))
            if score is None or score <= 0 or not score.is_integer():
                return None
            row[f"{side}_score"] = int(score)
        else:
            row[f"{side}_score"] = None
    if row["home_id"] == row["away_id"] or (state == "final" and row["home_score"] == row["away_score"]):
        return None
    return row


def _espn_board(day, clock, deadline):
    url = ESPN + "/nba/scoreboard?" + urlencode({"dates": day.strftime("%Y%m%d"), "limit": 100})
    payload, at = _get_safe(url, deadline, clock)
    events = record(payload).get("events")
    if not isinstance(events, list) or len(events) >= 100:
        return None
    games = [_espn_fixture(row) for row in rows(events)]
    if (len(games) != len(events) or any(game is None for game in games)
            or any(stamp(game["kickoff"]).astimezone(models.ET).date() != day for game in games)
            or len({game["id"] for game in games}) != len(games)):
        return None
    return {"observed_at": utc_iso(at), "url": url, "fixtures": games}


def _provider_board(league, year, clock, deadline):
    if league == "bkbbl":
        data = bbl.bbl_board(clock, deadline)
        if not data:
            return None
        local = [item for item in data["fixtures"] if item["season_year"] == year]
        return dict(data, fixtures=local, rejected=data.get("rejected", 0) + len(data["fixtures"]) - len(local)) if local else None
    if league in models.EURO_CODES:
        code = models.EURO_CODES[league]
        url = f"{EUROLEAGUE}/{code}/seasons/{code}{year}/games"
        parser = models.eurocl_fixture
    elif league == "bkvtb":
        url = f"{VTB}/{year + 1}/matches?limit=1000"
        parser = models.vtb_fixture
    else:
        return None
    data, at = _get_safe(url, deadline, clock)
    payload = record(data)
    games = payload.get("data")
    count = payload.get("total", record(payload.get("meta")).get("count"))
    if not isinstance(games, list) or not games or len(games) != count:
        return None
    parsed = [item for raw in rows(games) if (item := parser(raw)) is not None]
    if not parsed or len({item["id"] for item in parsed}) != len(parsed):
        return None
    return {"observed_at": utc_iso(at), "url": url, "fixtures": parsed, "rejected": len(games) - len(parsed)}


def _retain_finals(cache, league, board, year):
    saved = cache.setdefault("europe_finals", {})
    last = {key: item for key, item in record(saved.get(league)).items() if item.get("season_year") == year}
    last.update({item["id"]: item for item in board["fixtures"] if item["state"] == "final" and item.get("season_year") == year})
    saved[league] = last


def _nba_games(cache, now):
    season = models.nba_season(now)
    frozen, _ = models.nba_archive(season)
    known = {row["event_id"]: row for row in frozen if stamp(row["started"]) < now}
    if cache.get("nba_season") == season:
        known.update({key: value for key, value in record(cache.get("nba_final_games")).items()
                      if stamp(record(value).get("started")) is not None and stamp(value["started"]) < now})
    return list(known.values())


@dataclass(frozen=True)
class Selection:
    outcome: str
    token_id: str
    side: str
    label: str


@dataclass(frozen=True)
class Contract:
    id: str
    condition_id: str
    kind: str
    line: float | None
    team_side: str | None
    scope: str
    options: tuple[Selection, Selection]
    event_id: str
    event_slug: str
    raw: dict
    terms: str

    def document(self):
        return {"market_id": self.id, "condition_id": self.condition_id, "market_kind": self.kind,
                "line": self.line, "team_side": self.team_side, "settlement_scope": self.scope,
                "contract_digest": self.terms}


def _source_host(value):
    if not isinstance(value, str):
        return None
    try:
        parsed = urlsplit(value)
    except ValueError:
        return None
    if (parsed.scheme != "https" or parsed.username or parsed.password or not parsed.hostname
            or parsed.netloc not in {parsed.hostname, parsed.hostname + ":443"}):
        return None
    return parsed.hostname.removeprefix("www.")


def _moneyline_rules(info, clauses):
    detected = []
    for clause in clauses:
        match = re.fullmatch(r'If (?:the )?(.+) win(?:s)?, the market will resolve to "([^"]+)"\.', clause, re.I)
        if not match:
            return False
        selected = [side for side in ("home", "away") if all(_side_matches(info, side, text) for text in match.groups())]
        if len(selected) != 1:
            return False
        detected.extend(selected)
    return sorted(detected) == ["away", "home"]


def _totals_rules(info, clauses, line):
    if len(clauses) != 2:
        return False
    over = re.fullmatch(r'This market will resolve to "Over" if (?:the )?(.+) and (.+) combine to score (\d+) or more points in this game\.', clauses[0], re.I)
    under = re.fullmatch(r'If the combined total is less than (\d+), this market will resolve to "Under"\.', clauses[1], re.I)
    return bool(over and under and int(over[3]) == int(under[1]) == math.ceil(line)
                and any(_side_matches(info, a, over[1]) and _side_matches(info, b, over[2])
                        for a, b in (("home", "away"), ("away", "home"))))


def _spread_rules(info, clauses, favorite, line):
    if len(clauses) != 2:
        return False
    win = re.fullmatch(r'This market will resolve to "([^"]+)" if (?:the )?(.+) win(?:s)? the game by (\d+) or more points\.', clauses[0], re.I)
    other = re.fullmatch(r'Otherwise, this market will resolve to "([^"]+)"\.(?: If the game ends in a tie, this market will resolve to "([^"]+)"\.)?', clauses[1], re.I)
    opponent = "away" if favorite == "home" else "home"
    return bool(win and other and int(win[3]) == math.ceil(abs(line))
                and all(_side_matches(info, favorite, win[index]) for index in (1, 2))
                and all(_side_matches(info, opponent, label) for label in other.groups() if label))


def _market_scope(description):
    normalized = " ".join(description.casefold().split())
    if re.search(r"(?:exclud(?:e|es|ing)|without|not includ(?:e|es|ing)) (?:any )?overtime|regulation(?: time)? only", normalized):
        return AMBIGUOUS_OT
    explicit = re.search(r"(?:final|combined|official) (?:score|total) includ(?:es|ing) (?:any )?overtime(?: periods?)?\b", normalized)
    return EXPLICIT_OT if explicit else AMBIGUOUS_OT


def _listed_at(raw):
    return stamp(raw.get("acceptingOrdersTimestamp")) or stamp(raw.get("startDate")) or stamp(raw.get("createdAt"))


def _contract(info, raw, event_id, event_slug, *, terminal=False, frozen_kickoff=None):
    raw = record(raw)
    kind = {"moneyline": "match_winner", "totals": "total", "spreads": "spread"}.get(raw.get("sportsMarketType"))
    market_id, condition, slug = numeric_id(raw.get("id")), raw.get("conditionId"), raw.get("slug")
    kickoff = stamp(info.get("kickoff"))
    if (kind is None or market_id is None or not isinstance(condition, str) or not CONDITION_ID.fullmatch(condition)
            or not isinstance(slug, str) or not common._SLUG.fullmatch(slug) or kickoff is None
            or stamp(raw.get("gameStartTime")) != kickoff or not isinstance(event_slug, str)
            or (not terminal and not common._open_market(raw))):
        return None
    descriptions = raw.get("description")
    question, source = raw.get("question"), raw.get("resolutionSource")
    if (not isinstance(descriptions, str) or not isinstance(question, str) or len(descriptions) > 16000
            or _source_host(source) not in _RESOLUTION_HOSTS.get(info["league"], ())):
        return None
    clauses = [line.strip().replace("“", '"').replace("”", '"') for line in descriptions.splitlines()
               if "will resolve to" in line.lower() and "50-50" not in line]
    try:
        pairs = common._contract_pairs(raw)
    except ValueError:
        return None
    options, line, team_side = [], None, None
    if kind == "total":
        line = number(raw.get("line"))
        if (line is None or line <= 0 or line % 1 != 0.5 or slug != f"{info['base_slug']}-total-{line:g}".replace(".", "pt")
                or {label.lower() for label, _ in pairs} != {"over", "under"} or not _totals_rules(info, clauses, line)):
            return None
        question_match = re.fullmatch(r"(.+): O/U (\d+(?:\.\d+)?)", question, re.I)
        if question_match is None or number(question_match[2]) != line:
            return None
        teams = common._TEAM_TITLE.split(question_match[1], maxsplit=1)
        if len(teams) != 2 or not any(_side_matches(info, side, teams[0]) and _side_matches(info, other, teams[1])
                                     for side, other in (("home", "away"), ("away", "home"))):
            return None
        for label, token in pairs:
            direction = "大" if label.lower() == "over" else "小"
            options.append(Selection(label, token, label.lower(), f"全场{direction} {line:g}（含加时）" if _market_scope(descriptions) == EXPLICIT_OT else f"全场{direction} {line:g}"))
    else:
        if kind == "match_winner":
            if slug != info["base_slug"] or raw.get("line") is not None or not _moneyline_rules(info, clauses):
                return None
        else:
            label = re.fullmatch(r"Spread: (.+) \(([+-]?\d+(?:\.\d+)?)\)", question, re.I)
            points = number(label[2]) if label else None
            favorites = [side for side in ("home", "away") if label and _side_matches(info, side, label[1])]
            supplied = number(raw.get("line"))
            if (points is None or points >= 0 or abs(points) % 1 != 0.5 or len(favorites) != 1
                    or supplied is None or abs(supplied) != abs(points)):
                return None
            team_side = favorites[0]
            line = -points if team_side == "home" else points
            if (slug != f"{info['base_slug']}-spread-{team_side}-{abs(points):g}".replace(".", "pt")
                    or not _spread_rules(info, clauses, team_side, line)):
                return None
        for label, token in pairs:
            matches = [side for side in ("home", "away") if _side_matches(info, side, label)]
            if len(matches) != 1:
                return None
            side = matches[0]
            if line is None:
                direction = f"{info[side]} 胜"
            else:
                spread = -line if side == "home" else line
                direction = f"{info[side]} {spread:+g}"
            options.append(Selection(label, token, side, direction))
        if {option.side for option in options} != {"home", "away"}:
            return None
    terms = document_digest({"market_id": market_id, "condition_id": condition, "slug": slug, "source": source,
                             "question": question, "rules": " ".join(descriptions.split()), "kickoff": frozen_kickoff or info["kickoff"],
                             "kind": kind, "line": line, "team_side": team_side, "pairs": [list(pair) for pair in pairs]})
    return Contract(market_id, condition, kind, line, team_side, _market_scope(descriptions), tuple(options),
                    event_id, event_slug, raw, terms)


def _approved_families(report, now, version=models.NBA_VERSION):
    if version not in NBA_REPORT_KEYS:
        return frozenset()
    nba = record(report.get(NBA_REPORT_KEYS[version]))
    at = stamp(report.get("observed_at"))
    if (report.get("status") != "evaluated" or report.get("policy_version") != POLICY_VERSION
            or report.get("nba_season") != models.nba_season(now) or nba.get("model_version") != version
            or not at or not timedelta(0) <= now - at <= _REPORT_AGE
            or nba.get("retest_ready") is not True or type(nba.get("eligible_games")) is not int
            or nba["eligible_games"] < models.NBA_RETEST_GAMES
            or not all(record(nba.get(key)).get("passed") is True for key in ("A", "C", "D"))):
        return frozenset()
    promoted = set()
    gate_e = record(nba.get("E"))
    if gate_e.get("passed") is True and gate_e.get("polymarket_at_bar") is True:
        promoted.add("match_winner")
    totals = record(nba.get("same_line_totals"))
    if (record(nba.get("B")).get("passed") is True and totals.get("model_beats_coin") is True
            and totals.get("polymarket_strict_n", 0) >= models._wp().GATE_D_MIN_N):
        promoted.add("total")
    return frozenset(promoted)


def _approved_nba_families(report, now):
    return {version: families for version in NBA_REPORT_KEYS if (families := _approved_families(report, now, version))}


def _terminal(raw, now):
    if raw.get("closed") is not True or raw.get("umaResolutionStatus") != "resolved":
        return None
    time_closed = stamp(raw.get("closedTime"))
    prices = common.pm._maybe_json_list(raw.get("outcomePrices"))
    if not time_closed or time_closed > now or prices is None or len(prices) != 2:
        return None
    converted = [number(value) for value in prices]
    if converted not in ([0.0, 1.0], [1.0, 0.0], [0.5, 0.5]):
        return None
    return converted, time_closed


def _no_result_deadline(description):
    match = re.search(r"does not start by (?:[A-Za-z]+, )?([A-Za-z]+ \d{1,2}, \d{4}),? (\d{1,2}:\d{2} [AP]M) ET", description, re.I)
    if match:
        try:
            return datetime.strptime(" ".join(match.groups()), "%B %d, %Y %I:%M %p").replace(tzinfo=models.ET).astimezone(UTC)
        except ValueError:
            pass
    return None


def _payout(market, official, resolved=None):
    description = market.raw.get("description", "")
    if re.search(r"(?:will resolve|resolve) 50-50", description, re.I):
        if official.get("state") == "cancelled":
            return [0.5, 0.5]
        if official.get("state") == "postponed" and resolved:
            deadline = _no_result_deadline(description)
            if deadline is not None and resolved >= deadline:
                return [0.5, 0.5]
    if official.get("state") != "final" or official.get("overtime") is None:
        return None
    home, away = official.get("home_score"), official.get("away_score")
    if type(home) is not int or type(away) is not int or home == away:
        return None
    if market.kind == "total":
        winning = "over" if home + away > market.line else "under"
    else:
        winning = "home" if home - away > (market.line or 0.0) else "away"
    return [float(option.side == winning) for option in market.options]


def _research_game(fixture, clock, deadline):
    url = ESPN + "/nba/summary?" + urlencode({"event": fixture["id"]})
    data, observed = _get_safe(url, deadline, clock)
    if not isinstance(data, dict):
        return None
    try:
        final = models.nba_summary(data, fixture)
        return final | {"final_observed_at": utc_iso(observed)} if observed else final
    except (TypeError, KeyError, ValueError, espn_nba.EspnNbaError):
        return None


def _research_scope_cache(cache, season, frozen):
    previous_season = cache.get("nba_season")
    if previous_season != season:
        earlier = int(season.split("-")[0])
        prior_seasons = [f"{year}-{(year + 1) % 100:02}" for year in range(earlier - 2, earlier)]
        previous = record(cache.get("nba_prior_final_games"))
        if previous_season in prior_seasons and cache.get("nba_final_games"):
            previous = previous | {previous_season: cache["nba_final_games"]}
        cache["nba_prior_final_games"] = {key: previous[key] for key in prior_seasons if key in previous}
        for key in ("nba_research_frontier", "nba_final_games", "nba_strict_pm", "nba_diagnostic_pm", "nba_predictions", "nba_research_failures"):
            cache.pop(key, None)
        cache["nba_season"] = season
    first = date(int(season.split("-")[0]), 10, 1)
    default_frontier = max((date.fromisoformat(row["date"]) for row in frozen), default=first - timedelta(days=1))
    frontier = date.fromisoformat(cache.get("nba_research_frontier", default_frontier.isoformat()))
    return default_frontier, frontier


def _latest_finals(cache, season, now, clock, deadline):
    frozen, _ = models.nba_archive(season)
    freeze_through, frontier = _research_scope_cache(cache, season, frozen)
    current_date = now.astimezone(models.ET).date()
    board_cache = cache.setdefault("nba_boards", {})
    finals = cache.setdefault("nba_final_games", {})
    coverage = {"freeze_through_date_et": freeze_through.isoformat(), "attempted_dates": [], "missing_boards": [],
                "missing_box_scores": [], "unfinalized_events": [], "fetched_box_scores": 0}
    through = min(current_date, frontier + timedelta(days=7))
    days = [frontier + timedelta(days=offset) for offset in range(1, (through - frontier).days + 1)]
    coverage["attempted_dates"] = [day.isoformat() for day in days]
    with ThreadPoolExecutor(max_workers=7) as pool:
        requested = {}
        for day in days:
            last = stamp(record(board_cache.get(day.isoformat())).get("observed_at"))
            if last is None or not timedelta(0) <= now - last <= _SCHEDULE_AGE:
                requested[day] = pool.submit(_espn_board, day, clock, deadline)
        for day, task in requested.items():
            result = task.result()
            key = day.isoformat()
            if result:
                board_cache[key] = result
            else:
                coverage["missing_boards"].append(key)
        regular = {}
        for day in days:
            key = day.isoformat()
            board = record(board_cache.get(key))
            if not board or key in coverage["missing_boards"]:
                continue
            games = [item for item in board["fixtures"] if item.get("season_type") == 2]
            regular[key] = games
        requested = {}
        for games in regular.values():
            for fixture in games:
                if (fixture["state"] == "final" and stamp(fixture["kickoff"]) < now
                        and fixture["id"] not in finals and len(requested) < 50):
                    requested[fixture["id"]] = pool.submit(_research_game, fixture, clock, deadline)
        for game_id, task in requested.items():
            row = task.result()
            if row:
                finals[game_id] = row
                coverage["fetched_box_scores"] += 1
    next_frontier = frontier
    blocked = False
    for day in days:
        key = day.isoformat()
        all_games = regular.get(key)
        missing = [game["id"] for game in all_games or [] if game["state"] == "final" and game["id"] not in finals]
        unresolved = [game["id"] for game in all_games or [] if stamp(game["kickoff"]) < now - timedelta(hours=6)
                      and game["state"] not in {"final", "cancelled", "postponed"}]
        coverage["missing_box_scores"].extend(missing)
        coverage["unfinalized_events"].extend(unresolved)
        day_waiting = any(game["state"] not in {"final", "cancelled", "postponed"} for game in all_games or [])
        if all_games is None or missing or day_waiting or day >= current_date:
            blocked = True
        if not blocked:
            next_frontier = day
    cache["nba_research_frontier"] = next_frontier.isoformat()
    coverage["verified_through_date_et"] = next_frontier.isoformat()
    coverage["days_pending"] = max(0, (current_date - next_frontier).days - 1)
    coverage["overview_ready"] = (coverage["days_pending"] == 0 and not coverage["missing_boards"]
                                  and not coverage["missing_box_scores"] and not coverage["unfinalized_events"])
    return coverage


def _nba_search_chunks(games, cache, now):
    final = record(cache.get("nba_strict_pm"))
    diagnostics = record(cache.get("nba_diagnostic_pm"))
    misses = record(cache.get("nba_research_failures"))
    previous_day = now.astimezone(models.ET).date() - timedelta(days=9)
    selected = [game for game in games if (game["event_id"] not in final or game["event_id"] not in diagnostics)
                and (game["date"] >= previous_day.isoformat() or game["event_id"] not in misses)
                and (stamp(misses.get(game["event_id"])) is None
                     or now - stamp(misses[game["event_id"]]) >= timedelta(hours=4))]
    selected.sort(key=lambda row: (row["started"], row["event_id"]))
    return selected[:36]


def _nba_lookup_spec(game):
    names = {side: espn_nba.NBA_TEAMS[game[side]][1] for side in ("home", "away")}
    abbr = {side: _NBA_PM_CODES.get(game[side], game[side].lower()) for side in ("home", "away")}
    day = game["date"]
    slugs = (f"nba-{abbr['away']}-{abbr['home']}-{day}", f"nba-{abbr['home']}-{abbr['away']}-{day}")
    return names, abbr, slugs


def _nba_market_slugs(base, odds):
    result = {base: "ml"}
    for kind in ("spread", "total"):
        line = number(record(odds.get(kind)).get("line"))
        if not line or abs(line) % 1 != 0.5:
            continue
        amount = f"{abs(line):g}".replace(".", "pt")
        suffix = f"spread-{'home' if line > 0 else 'away'}-{amount}" if kind == "spread" else f"total-{amount}"
        result[f"{base}-{suffix}"] = kind
    return result


def _collect_close_markets(games, clock, deadline):
    specs = [_nba_lookup_spec(game) for game in games]
    requested = {slug: (index, base, kind) for index, (game, (_, _, bases)) in enumerate(zip(games, specs))
                 for base in bases for slug, kind in _nba_market_slugs(base, record(game.get("dk_proxy"))).items()}
    slugs = list(requested)
    chunks = [slugs[offset:offset + 24] for offset in range(0, len(slugs), 24)]

    def fetch(chunk):
        query = urlencode([("closed", "true"), ("limit", 50), *[("slug", slug) for slug in chunk]])
        data, _ = _get_safe(GAMMA + "/markets?" + query, deadline, clock)
        if not isinstance(data, list):
            return []
        return [raw for raw in rows(data) if raw.get("slug") in chunk]

    jobs = []
    flags = Counter()
    with ThreadPoolExecutor(max_workers=8) as pool:
        for values in pool.map(fetch, chunks):
            for raw in values:
                index, base, kind = requested[raw["slug"]]
                game = games[index]
                names, abbr, _ = specs[index]
                official_tip, market_tip = stamp(game["started"]), stamp(raw.get("gameStartTime"))
                listed = _listed_at(raw)
                if (market_tip is None or abs(market_tip - official_tip) > _TIP_TOLERANCE or listed is None
                        or listed > min(official_tip, market_tip) - timedelta(minutes=5)):
                    flags["clock_or_listing_unverified"] += 1
                    continue
                info = names | {"league": "nba", "base_slug": base, "kickoff": utc_iso(market_tip),
                                "home_abbr": abbr["home"], "away_abbr": abbr["away"]}
                market = _contract(info, raw, "", base, terminal=True)
                if market is None:
                    flags["same_line_terms_unverified"] += 1
                    continue
                terminal = _terminal(raw, clock())
                official = {"home_score": game["home_pts"], "away_score": game["away_pts"], "state": "final",
                            "overtime": game.get("overtime", False)}
                if not terminal or terminal[1] <= max(official_tip, market_tip) or terminal[0] != _payout(market, official):
                    flags["terminal_score_unreconciled"] += 1
                    continue
                if market.scope != EXPLICIT_OT:
                    flags[f"{kind}_overtime_unverified"] += 1
                jobs.append((index, kind, market, min(official_tip, market_tip), listed, terminal))
    return jobs, flags


def _history_last(token, tip, listed, clock, deadline):
    start = max(int((tip - timedelta(minutes=25)).timestamp()), int(listed.timestamp()))
    end = int((tip - timedelta(minutes=5)).timestamp())
    query = urlencode({"market": token, "startTs": start, "endTs": end, "fidelity": 5})
    data, _ = _get_safe(CLOB + "/prices-history?" + query, deadline, clock)
    candidates = [(item.get("t"), price) for item in rows(record(data).get("history"))
                  if type(item.get("t")) is int and start <= item["t"] <= end
                  and (price := number(item.get("p"))) is not None and 0 < price < 1]
    return max(candidates) if candidates else None


def _research_pm(cache, games, now, clock, deadline):
    final = cache.setdefault("nba_strict_pm", {})
    diagnostics = cache.setdefault("nba_diagnostic_pm", {})
    misses = cache.setdefault("nba_research_failures", {})
    selected = _nba_search_chunks(games, cache, now)
    if not selected or time.monotonic() >= deadline:
        return {"attempted_games": 0, "found_games": 0, "retained_games": len(final),
                "diagnostic_games": sum(bool(value) for value in diagnostics.values()), "rejected": {}}
    jobs, flags = _collect_close_markets(selected, clock, deadline)
    matched = defaultdict(dict)
    with ThreadPoolExecutor(max_workers=12) as pool:
        pending = [(index, kind, market, tip, listed, terminal,
                    [pool.submit(_history_last, option.token_id, tip, listed, clock, deadline) for option in market.options])
                   for index, kind, market, tip, listed, terminal in jobs]
        for index, kind, market, tip, listed, terminal, tasks in pending:
            timestamps = [task.result() for task in tasks]
            if (any(value is None for value in timestamps) or abs(timestamps[0][0] - timestamps[1][0]) > 300
                    or not .90 <= timestamps[0][1] + timestamps[1][1] <= 1.10):
                flags["two_sided_pregame_price_unverified"] += 1
                continue
            primary = next(i for i, option in enumerate(market.options) if option.side in {"home", "over"})
            first, second = timestamps[primary], timestamps[1 - primary]
            result = market.document() | {"p": (first[1] + 1.0 - second[1]) / 2.0,
                "line": market.line or 0.0, "token_observations": [list(first), list(second)],
                "tokens": [market.options[primary].token_id, market.options[1 - primary].token_id],
                "kickoff": utc_iso(tip), "listed_at": utc_iso(listed), "gamma_terminal_prices": terminal[0]}
            if kind in matched[index]:
                matched[index][kind] = None
                flags["ambiguous_same_line"] += 1
            else:
                matched[index][kind] = result
    found = 0
    for index, game in enumerate(selected):
        identity = game["event_id"]
        verified = {kind: market for kind, market in matched[index].items() if market is not None}
        strict = {kind: market for kind, market in verified.items() if market["settlement_scope"] == EXPLICIT_OT}
        diagnostic = {kind: market for kind, market in verified.items() if market["settlement_scope"] == AMBIGUOUS_OT}
        if strict:
            final[identity] = strict
        if diagnostic or (strict and time.monotonic() < deadline):
            diagnostics[identity] = diagnostic
        if strict and identity in diagnostics:
            misses.pop(identity, None)
            found += 1
        else:
            misses[identity] = utc_iso(now)
    return {"attempted_games": len(selected), "found_games": found, "retained_games": len(final),
            "diagnostic_games": sum(bool(value) for value in diagnostics.values()), "rejected": dict(flags)}


def _bbl_text(url, clock, deadline):
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        return None, None
    request = Request(url, headers={"Accept-Encoding": "identity", "User-Agent": "Mozilla/5.0"})
    opener = build_opener(ProxyHandler({}), common.pm._NoRedirect())
    limit = 1024 * 1024
    try:
        with opener.open(request, timeout=min(7, remaining)) as response:
            if response.status != 200 or response.geturl() != url:
                return None, None
            raw = response.read(limit + 1)
        if len(raw) <= limit and time.monotonic() < deadline:
            return raw.decode("utf-8"), utc_iso(clock())
    except (OSError, UnicodeError, ValueError):
        pass
    return None, None


def _bbl_calendar(content, year):
    if not content or not content.startswith("BEGIN:VCALENDAR") or "X-WR-TIMEZONE:Europe/Berlin" not in content:
        return None
    content = re.sub(r"\r?\n[ \t]", "", content).replace("\r\n", "\n")
    fixture_rows = []
    seen = set()
    for block in content.split("BEGIN:VEVENT\n")[1:]:
        title = re.search(r"^SUMMARY:easyCredit BBL Spiel (.+)$", block, re.M)
        if title is None:
            continue
        raw_date = re.search(r"^DTSTART(?:;TZID=Europe/Berlin)?:(\d{8}T\d{6})$", block, re.M)
        uid = re.search(r"^UID:([\da-f-]{36})$", block, re.M)
        teams = title[1].split(" vs ")
        if not raw_date or not uid or len(teams) != 2:
            return None
        try:
            local = datetime.strptime(raw_date[1], "%Y%m%dT%H%M%S").replace(tzinfo=BERLIN)
        except ValueError:
            return None
        if not date(year, 7, 1) <= local.date() < date(year + 1, 7, 1):
            continue
        home, away = [_BBL_CALENDAR_NAMES.get(team.strip(), team.strip()) for team in teams]
        key = local.date().isoformat(), home, away
        if key in seen:
            return None
        seen.add(key)
        fixture_rows.append({"calendar_id": uid[1], "kickoff": utc_iso(local), "date": key[0], "home": home, "away": away})
    return fixture_rows or None


def _bbl_results(content, year):
    if (not content or f"URL Source: {BBL_HISTORY_SOURCE}" not in content or f"BBL {year}/{year + 1}" not in content):
        return None
    markets = []
    for line in content.splitlines():
        columns = line.split(" | ")
        if len(columns) != 5:
            continue
        target = re.fullmatch(r"\| \[(.+)\]\((https://www\.betexplorer\.com/basketball/germany/bbl/[a-z0-9-]+/([A-Za-z0-9]{8})/)\)", columns[0])
        finish = re.fullmatch(r"\[(\d{1,3}):(\d{1,3})( AET)?\]\(([^)]+)\)", columns[1])
        day = re.fullmatch(r"(\d\d)\.(\d\d)\. \|", columns[-1])
        if not target or not finish or not day or target[2] != finish[4]:
            continue
        pair = target[1].replace("**", "").split(" - ")
        hs, aws = int(finish[1]), int(finish[2])
        if len(pair) != 2 or min(hs, aws) < 1 or hs == aws:
            continue
        month = int(day[2])
        try:
            calendar_date = date(year + (month < 7), month, int(day[1])).isoformat()
        except ValueError:
            continue
        markets.append({"id": f"betexplorer-{target[3]}", "date": calendar_date, "home": pair[0], "away": pair[1],
                        "home_score": hs, "away_score": aws, "overtime": bool(finish[3]), "result_source": target[2]})
    return markets or None


def _bbl_training(cache, year, now, clock, deadline):
    previous = record(cache.get("bbl_history_sources"))
    fetched = stamp(previous.get("observed_at"))
    if (not fetched or previous.get("year") != year or not timedelta(0) <= now - fetched <= timedelta(hours=3)):
        with ThreadPoolExecutor(max_workers=2) as pool:
            calendar_task = pool.submit(_bbl_text, BBL_CALENDAR, clock, deadline)
            scores_task = pool.submit(_bbl_text, "https://r.jina.ai/" + BBL_HISTORY_SOURCE, clock, deadline)
            calendar, calendar_at = calendar_task.result()
            scores, scores_at = scores_task.result()
        schedule, score_rows = _bbl_calendar(calendar, year), _bbl_results(scores, year)
        if schedule and score_rows:
            previous = {"year": year, "observed_at": utc_iso(clock()), "calendar_at": calendar_at, "scores_at": scores_at,
                        "calendar_sha256": document_digest(schedule), "results_sha256": document_digest(score_rows),
                        "schedule": schedule, "scores": score_rows}
            cache["bbl_history_sources"] = previous
    if previous.get("year") != year:
        previous = {}
    official = record(record(cache.get("europe_finals")).get("bkbbl"))
    archive = [item for item in models.euro_archive("bkbbl") if item["season_year"] == year]
    archive_keys = {(item["schedule_date"], item["home_code"], item["away_code"]) for item in archive}
    final = {(stamp(item["kickoff"]).astimezone(BERLIN).date().isoformat(), item["home_code"], item["away_code"]): item
             for item in official.values()}
    secondary = defaultdict(list)
    for row in previous.get("scores", []):
        secondary[(row["date"], row["home"], row["away"])].append(row)
    past = [item for item in previous.get("schedule", []) if stamp(item["kickoff"]) + models.EURO_OT_RESULT_DELAY <= now]
    supplements, missing, discrepancies = [], [], []
    for item in past:
        key = (item["date"], item["home"], item["away"])
        sources = secondary.get(key, [])
        current = final.get(key)
        if current and len(sources) == 1 and any(current[field] != sources[0][field] for field in ("home_score", "away_score")):
            discrepancies.append({"date": key[0], "home": key[1], "away": key[2],
                                   "official_score": [current["home_score"], current["away_score"]],
                                   "secondary_score": [sources[0]["home_score"], sources[0]["away_score"]]})
        if key in archive_keys or current:
            continue
        if len(sources) != 1:
            missing.append({"date": key[0], "home": key[1], "away": key[2]})
            continue
        source = sources[0]
        supplements.append({**source, "provider": "betexplorer+bbl-calendar", "state": "final", "season_year": year,
                            "kickoff": item["kickoff"], "calendar_id": item["calendar_id"], "schedule_date": key[0],
                            "home_code": key[1], "away_code": key[2], "neutral": False})
    current, checked = stamp(previous.get("observed_at")), clock()
    fresh = current is not None and timedelta(0) <= checked - current <= timedelta(hours=24)
    summary = {"complete": bool(fresh and past and not missing), "season_year": year, "observed_at": utc_iso(checked),
               "calendar_due": len(past), "covered": len(past) - len(missing), "secondary_finals": len(supplements),
               "missing": missing, "recent_official_score_discrepancies": discrepancies,
               "schedule_source": BBL_CALENDAR, "supplemental_scores_source": BBL_HISTORY_SOURCE,
               "source_observed_at": previous.get("observed_at"), "calendar_sha256": previous.get("calendar_sha256"),
               "results_sha256": previous.get("results_sha256")}
    cache["bbl_training"] = summary | {"fixtures": supplements}
    return summary


def _europe_research(cache, now, clock, deadline):
    configs, historical, _ = models.euro_parameters()
    year = int(models.nba_season(now).split("-")[0])
    boards = cache.setdefault("boards", {})
    with ThreadPoolExecutor(max_workers=4) as pool:
        tasks = {league: pool.submit(_provider_board, league, year, clock, deadline)
                 for league in sorted(INDEPENDENT_LEAGUES - {"nba"})}
        unavailable = []
        for league, task in tasks.items():
            board = task.result()
            if not board:
                unavailable.append(league)
            else:
                boards[league] = board
                _retain_finals(cache, league, board, year)
    bbl_history = _bbl_training(cache, year, now, clock, deadline)
    result = {}
    for league, name in models.EURO_LEAGUES.items():
        live = record(boards.get(league))
        strict = {}
        for kind, market in record(historical[name].get("clob")).items():
            all_matches = record(market.get("all"))
            strict[kind] = all_matches.get("unique_games", all_matches.get("rows", 0))
        result[league] = {"status": "forward_research" if league in INDEPENDENT_LEAGUES else "source_gap",
                          "model_version": models.EURO_VERSION, "historical_holdout_games": configs[name]["holdout"]["games"],
                          "historical_strict_markets": strict,
                          "live_schedule_state": ("available" if live and league not in unavailable else "unavailable"),
                          "current_verified_final_count": sum(item["state"] == "final" and stamp(item["kickoff"]) < now for item in live.get("fixtures", [])),
                          "observed_at": live.get("observed_at"), "next_evidence": "same_line_two_sided_pregame_forward"}
        if league == "bkbbl":
            recent = record(record(cache.get("europe_finals")).get(league))
            years = [item for item in models.euro_archive("bkbbl") if item["season_year"] == year]
            result[league].update({"history_state": "complete" if bbl_history["complete"] else "partial",
                                   "frozen_results_through": max((item["schedule_date"] for item in years), default=None),
                                   "live_final_starts_at": min((item["kickoff"] for item in recent.values()), default=None),
                                   "retained_verified_final_count": len(recent), "history_coverage": bbl_history})
    return result, unavailable


def refresh_research(now: datetime, source_cache: dict | None = None) -> tuple[dict, dict]:
    """Refresh past-only NBA gates and existing European forward research status."""
    if now.utcoffset() is None:
        raise ValueError("basketball research requires an aware clock")
    now = now.astimezone(UTC)
    clock = common._clock(now)
    deadline = time.monotonic() + 44
    cache = dict(source_cache or {})
    season = models.nba_season(now)
    coverage = _latest_finals(cache, season, now, clock, min(deadline, time.monotonic() + 29))
    games = _nba_games(cache, now)
    frozen, frozen_pm = models.nba_archive(season)
    frozen_keys = {game["event_id"] for game in frozen}
    strict = {key: {kind: market for kind, market in quotes.items() if record(market.get("settlement")).get("scope") == "explicit-full-game-including-OT"}
              for key, quotes in frozen_pm.items()}
    diagnostic = {key: {kind: market for kind, market in quotes.items() if record(market.get("settlement")).get("scope") == "NBA-final-score-OT-not-explicit"}
                  for key, quotes in frozen_pm.items()}
    with ThreadPoolExecutor(max_workers=2) as pool:
        europe_task = pool.submit(_europe_research, cache, now, clock, deadline)
        pm_task = pool.submit(_research_pm, cache, [row for row in games if row["event_id"] not in frozen_keys], now, clock, deadline)
        coverage["polymarket"] = pm_task.result()
        europe, missing_euro = europe_task.result()
    strict.update(record(cache.get("nba_strict_pm")))
    diagnostic.update(record(cache.get("nba_diagnostic_pm")))
    try:
        snapshot = models.nba_snapshot(games, season, now)
        nba, predictions = models.nba_retest(games, snapshot, strict, diagnostic, record(cache.get("nba_predictions")))
    except (ValueError, KeyError, espn_nba.EspnNbaError):
        coverage["nba_snapshot_invalid"] = True
        nba = {"model_version": models.NBA_VERSION, "required_games": models.NBA_RETEST_GAMES,
               "completed_games": len(games), "retest_ready": False}
    else:
        cache["nba_predictions"] = predictions
    nba_ratings = {"model_version": models.NBA_RATINGS_VERSION, "model_status": "input_unavailable"}
    if not coverage.get("nba_snapshot_invalid"):
        try:
            history = models.nba_ratings_history(games, season, cache.get("nba_prior_final_games"))
            nba_ratings = models.nba_ratings_retest(games, snapshot, history, strict, diagnostic, now)
        except (OSError, KeyError, TypeError, ValueError, espn_nba.EspnNbaError):
            coverage["nba_ratings_input_unavailable"] = True
    coverage["europe_sources_unavailable"] = missing_euro
    if coverage.get("nba_snapshot_invalid") or not coverage["overview_ready"]:
        status = "partial"
    else:
        status = "evaluated" if nba.get("retest_ready") or nba_ratings.get("retest_ready") else "waiting"
    report = {"policy_version": POLICY_VERSION, "observed_at": utc_iso(clock()), "status": status,
              "nba_season": season, "nba": nba, "nba_ratings": nba_ratings, "europe": europe, "coverage": coverage}
    admitted = _approved_nba_families(report, clock())
    report["approved_families_by_model"] = {version: sorted(families) for version, families in admitted.items()}
    report["approved_families"] = sorted(set().union(*admitted.values()))
    if models.NBA_RATINGS_VERSION in admitted:
        nba_ratings["model_status"] = "paper_gate_passed"
    cache["research_report"] = report
    return report, cache
