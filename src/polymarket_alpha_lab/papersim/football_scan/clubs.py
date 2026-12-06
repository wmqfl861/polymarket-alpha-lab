"""Football scan and queue from the registered football_model source."""
from __future__ import annotations

from ..football_admission.calendar import COMPETITIONS, MODEL_AGE, _calendar_url, details_url
from ..football_evidence.clubs import _prematch_identity, _score, _season
from .calendar_access import CalendarAccess, calendar_failure
from .public_data import clean_label, document_digest, number, numeric_id, public_budget, record, same_team, stamp, team_key, utc_iso
from collections import defaultdict, deque
from datetime import timedelta
from pathlib import Path
from polymarket_alpha_lab.papersim import fotmob, soccer_model, xg
from . import pitchapi as pitchapi_source
import hashlib
import json
import re
import time


SEED_ROOT = Path.home() / "paper-sim"
PUBLIC_SEEDS = (
    SEED_ROOT / "understat_latest.json",
    SEED_ROOT / "championship_20261108" / "xg_fotmob_championship.json",
    SEED_ROOT / "round41" / "raw" / "xg_fotmob_eredivisie.json",
)
CALENDAR_AGE = timedelta(minutes=9)
CALENDAR_RECHECK = timedelta(days=7)
MODEL_REFRESH_SECONDS = 108
HISTORY_REQUEST_LIMIT = 96
HISTORY_RETRY = timedelta(minutes=40)
PITCHAPI_REQUEST_LIMIT = HISTORY_REQUEST_LIMIT
PITCHAPI_CATALOG_AGE = timedelta(days=14)
PITCHAPI_LEAGUE_NAMES = {
    "epl": frozenset(("premierleague", "englishpremierleague")),
    "elc": frozenset(("championship", "eflchampionship", "englishchampionship")),
    "lal": frozenset(("laliga", "spanishlaliga")),
    "bun": frozenset(("bundesliga", "germanbundesliga")),
    "sea": frozenset(("seriea", "italianseriea")),
    "fl1": frozenset(("ligue1", "frenchligue1")),
    "ere": frozenset(("eredivisie", "dutcheredivisie")),
}
PITCHAPI_LEAGUE_COUNTRIES = {
    "epl": "ENG",
    "elc": "ENG",
    "lal": "ESP",
    "bun": "GER",
    "sea": "ITA",
    "fl1": "FRA",
    "ere": "NED",
}
PITCHAPI_REFUSAL_STATUSES = pitchapi_source.REFUSAL_STATUSES
# These exchange names were reconciled against both independent calendars and both team identifiers.
PITCHAPI_TEAM_NAMES = {
    ("bun", "bv borussia 09 dortmund"): ("borussia dortmund", "t_386iz1", "9789"),
    ("sea", "ss lazio"): ("lazio", "t_0KBH0z", "8543"),
    ("ere", "sbv excelsior"): ("excelsior", "t_0YKcf0", "10218"),
}


def _pitchapi_name(value):
    return "".join(character for character in value.casefold() if character.isalnum())


def _pitchapi_league_id(leagues, code):
    expected = PITCHAPI_LEAGUE_NAMES[code]
    expected_country = PITCHAPI_LEAGUE_COUNTRIES[code]
    found = {
        league.league_id
        for league in leagues
        if _pitchapi_name(league.name) in expected
        and league.country_code.casefold() == expected_country.casefold()
    }
    if len(found) != 1:
        raise pitchapi_source.PitchAPIError("pitchapi_league_unavailable")
    return next(iter(found))


def _pitchapi_state(status):
    key = status.casefold().replace("-", "_").replace(" ", "_")
    states = {
        "scheduled": "scheduled", "not_started": "scheduled", "upcoming": "scheduled",
        "finished": "finished", "completed": "finished", "full_time": "finished", "ft": "finished",
        "started": "started", "in_progress": "started", "live": "started",
        "postponed": "postponed", "cancelled": "cancelled", "canceled": "cancelled",
        "abandoned": "cancelled",
    }
    try:
        return states[key]
    except KeyError:
        raise pitchapi_source.PitchAPIError("pitchapi_match_status_invalid") from None


def _pitchapi_calendar(code, year, competition, leagues, cached_catalog, fetch):
    league_id = _pitchapi_league_id(leagues, code)
    url = pitchapi_source.league_matches_url(league_id, f"{year}/{year + 1}", status="all")
    response = fetch(url)
    matches = pitchapi_source.parse_league_matches(response.payload, league_id)
    if not matches or len(matches) > competition.matches_per_season * 2:
        raise pitchapi_source.PitchAPIError("pitchapi_calendar_size_invalid")
    calendar = {}
    for match in matches:
        if match.time_utc is None:
            raise pitchapi_source.PitchAPIError("pitchapi_match_kickoff_missing")
        state = _pitchapi_state(match.status) if match.status is not None else None
        if state is None:
            raise pitchapi_source.PitchAPIError("pitchapi_match_status_invalid")
        if state == "finished" and (match.score_home is None or match.score_away is None):
            raise pitchapi_source.PitchAPIError("pitchapi_finished_score_missing")
        calendar[match.match_id] = {
            "kickoff": utc_iso(match.time_utc), "home_id": match.home_team_id, "away_id": match.away_team_id,
            "home": match.home_team, "away": match.away_team, "home_short": match.home_team,
            "away_short": match.away_team, "round": 0, "state": state,
            "score": [] if match.score_home is None else [match.score_home, match.score_away],
        }
    catalog = cached_catalog
    return {
        "calendar": calendar, "calendar_at": utc_iso(response.received_at),
        "calendar_sha256": response.body_sha256, "calendar_receipt_sha256": response.receipt_sha256,
        "source": url, "provider": "pitchapi", "provider_league_id": league_id,
        "competition_code": code,
        "provider_league_name": next(league.name for league in leagues if league.league_id == league_id),
        "catalog_sha256": catalog["sha256"], "catalog_receipt_sha256": catalog["receipt_sha256"],
    }


def _match_team_key(row, side, provider, competition_code):
    name = team_key(row.get(side))
    team_id = row.get(f"{side}_id")
    for (league, fotmob_name), (pitchapi_name, pitchapi_id, fotmob_id) in PITCHAPI_TEAM_NAMES.items():
        if league != competition_code:
            continue
        if provider == "pitchapi":
            matches = name == pitchapi_name and team_id == pitchapi_id
        else:
            matches = name == fotmob_name and numeric_id(team_id) == fotmob_id
        if matches:
            return ("known-team", league, fotmob_name)
    return name


def _match_key(row, provider="fotmob", competition_code=None):
    at = stamp(row.get("kickoff"))
    home = _match_team_key(row, "home", provider, competition_code)
    away = _match_team_key(row, "away", provider, competition_code)
    return (at, home, away) if at and home and away and home != away else None


def _separate_xg(block):
    """Keep legacy model inputs disjoint from provider-specific shot receipts, including old caches."""
    split = dict(record(block.get("pitchapi_results")))
    registered = {}
    old_sources = record(block.get("result_sources"))
    identified = block.get("provider") != "pitchapi" or block.get("xg_lanes_version") == 1
    for mid, result in record(block.get("results")).items():
        source = record(old_sources.get(mid))
        if source.get("provider") == "pitchapi":
            split.setdefault(mid, {**source, "result": result, "match_id": mid})
        elif identified and source.get("provider") in (None, "fotmob", "understat"):
            registered[mid] = result
    return registered, split


def _remap_cached_results(previous, fetched):
    old_calendar = record(previous.get("calendar"))
    calendar = fetched["calendar"]
    old_results, old_pitch = _separate_xg(previous)
    remapped = {}
    pitch = {}
    retries = {}
    old_retries = record(previous.get("retry"))
    by_identity = defaultdict(list)
    old_counts = defaultdict(int)
    competition_code = fetched.get("competition_code") or previous.get("competition_code")
    previous_provider = previous.get("provider", "fotmob")
    fetched_provider = fetched.get("provider", "fotmob")
    for mid, match in calendar.items():
        by_identity[_match_key(match, fetched_provider, competition_code)].append(mid)
    for match in old_calendar.values():
        old_counts[_match_key(match, previous_provider, competition_code)] += 1
    match_ids, team_ids, reverse_ids = {}, defaultdict(set), defaultdict(set)
    old_match_ids = record(previous.get("fotmob_match_ids"))
    old_team_ids = record(previous.get("fotmob_team_ids"))
    same_provider = fetched_provider == previous_provider
    for old_id, old_match in old_calendar.items():
        identity = _match_key(old_match, previous_provider, competition_code)
        candidates = by_identity[identity]
        if not identity or len(candidates) != 1 or old_counts[identity] != 1:
            continue
        new_id = candidates[0]
        target = calendar[new_id]
        if same_provider and (old_id != new_id or
                any(old_match[side] != target[side] for side in ("home_id", "away_id"))):
            continue
        if fetched.get("provider") == "pitchapi":
            canonical_mid = old_match_ids.get(old_id) if previous.get("provider") == "pitchapi" else old_id
            if numeric_id(canonical_mid):
                match_ids[new_id] = canonical_mid
            for side in ("home_id", "away_id"):
                old_team = old_match[side]
                canonical = old_team_ids.get(old_team) if previous.get("provider") == "pitchapi" else old_team
                if numeric_id(canonical):
                    team_ids[target[side]].add(canonical)
                    reverse_ids[canonical].add(target[side])
        if old_match.get("score") != target.get("score") or target.get("state") != "finished":
            continue
        result = _known_result(old_results.get(old_id), target)
        if result:
            remapped[new_id] = result
        if same_provider and old_id in old_pitch:
            pitch[new_id] = old_pitch[old_id]
        retry_at = old_retries.get(old_id)
        if same_provider and stamp(retry_at):
            retries[new_id] = retry_at
    if fetched.get("provider") == "pitchapi":
        fetched["fotmob_match_ids"] = match_ids
        fetched["fotmob_team_ids"] = {key: next(iter(values)) for key, values in team_ids.items()
                                      if len(values) == 1 and len(reverse_ids[next(iter(values))]) == 1}
    fetched.update(results=remapped, pitchapi_results=pitch, retry=retries, xg_lanes_version=1)


def _calendar(competition, season, deadline, clock):
    raw_digest = None

    def hashed(_, raw):
        nonlocal raw_digest
        raw_digest = hashlib.sha256(raw).hexdigest()

    payload = fotmob.fetch_fotmob_league(competition.fotmob_id, f"{season}/{season + 1}", timeout=7,
                                        allow_public_fetch=True, budget=public_budget(deadline, requests=2),
                                        response_sink=hashed)
    return _calendar_payload(competition, season, payload, raw_digest, clock())


def _calendar_payload(competition, season, payload, raw_digest, observed):
    if numeric_id(record(payload.get("details")).get("id")) != str(competition.fotmob_id):
        raise ValueError("unexpected FotMob league")
    matches = fotmob._parse_league_payload(payload, str(season))
    calendar = {}
    for match in matches:
        rd = numeric_id(match.get("round"))
        if rd is None or not 1 <= int(rd) <= competition.rounds:
            continue
        status = match["status"]
        kickoff = stamp(status.get("utcTime"))
        match_id = numeric_id(match.get("id"))
        home, away = match["home"], match["away"]
        home_id, away_id = numeric_id(home.get("id")), numeric_id(away.get("id"))
        if kickoff is None or match_id is None or home_id is None or away_id is None or home_id == away_id:
            raise ValueError("invalid FotMob fixture identifiers")
        if match_id in calendar:
            raise ValueError("duplicate FotMob fixture identifier")
        state = "scheduled"
        if fotmob._is_cancelled(match):
            state = "cancelled"
        elif status.get("postponed") is True:
            state = "postponed"
        elif status.get("finished") is True:
            state = "finished" if status.get("awarded") is not True else "awarded"
        elif status.get("started") is True:
            state = "started"
        calendar[match_id] = {
            "kickoff": utc_iso(kickoff), "home_id": home_id, "away_id": away_id,
            "home": clean_label(home.get("name")), "away": clean_label(away.get("name")),
            "home_short": clean_label(home.get("shortName")), "away_short": clean_label(away.get("shortName")),
            "round": int(rd),
            "state": state, "score": list(_score(status.get("scoreStr")) or ()),
        }
    if not calendar or raw_digest is None or len(calendar) > competition.matches_per_season * 2:
        raise ValueError("invalid FotMob regular season")
    return {"calendar": calendar, "calendar_at": utc_iso(observed), "calendar_sha256": raw_digest,
            "source": _calendar_url(competition, season)}


def _seed_rows(paths, desired):
    found = {}
    for path in paths:
        try:
            with path.open("rb") as source:
                raw = source.read(12 * 1024**2 + 1)
            if len(raw) > 12 * 1024**2:
                continue
            data = record(json.loads(raw))
        except (OSError, ValueError):
            continue
        digest = hashlib.sha256(raw).hexdigest()
        for key in desired & data.keys():
            rows = record(data[key]).get("dates")
            if isinstance(rows, list) and 0 < len(rows) <= 650:
                found.setdefault(key, (digest, rows))
    return found


def _result(home_xg, away_xg, home_goals, away_goals):
    hxg, axg = number(home_xg), number(away_xg)
    hg, ag = numeric_id(home_goals), numeric_id(away_goals)
    if hxg is None or axg is None or not (0 <= hxg <= 30 and 0 <= axg <= 30 and hg and ag):
        return None
    if int(hg) > 99 or int(ag) > 99:
        return None
    return [hxg, axg, int(hg), int(ag)]


def _seed_verified(seeded, calendar, verified, *, clock_tolerance=timedelta(hours=2)):
    by_pair = defaultdict(list)
    matched_ids = {}
    for source in seeded:
        row = record(source)
        if row.get("isResult") is not True:
            continue
        at = stamp(row.get("datetime"), naive_utc=True)
        goals, expected = record(row.get("goals")), record(row.get("xG"))
        result = _result(expected.get("h"), expected.get("a"), goals.get("h"), goals.get("a"))
        if at is None or result is None:
            continue
        sides = record(row.get("h")), record(row.get("a"))
        left, right = (team_key(side.get("title")) for side in sides)
        if left and right and left != right:
            by_pair[(left, right)].append((at, result))
        if numeric_id(row.get("id")) and all(numeric_id(side.get("id")) for side in sides):
            matched_ids[str(row["id"])] = (at, result, tuple(str(side["id"]) for side in sides))
    for match_id, match in calendar.items():
        if match_id in verified or match["state"] != "finished" or len(match["score"]) != 2:
            continue
        at = stamp(match["kickoff"])
        direct = matched_ids.get(match_id)
        if direct and direct[2] == (match["home_id"], match["away_id"]) and direct[0] == at and direct[1][2:] == match["score"]:
            verified[match_id] = direct[1]
            continue
        # Understat and FotMob use different team IDs. The ordered team names,
        # verified final score, and a unique clock match establish the join.
        choices = [score for kickoff, score in by_pair[(team_key(match["home"]), team_key(match["away"]))]
                   if at is not None and abs(at - kickoff) <= clock_tolerance and score[2:] == match["score"]]
        if len(choices) == 1:
            verified[match_id] = choices[0]


def _historical_result(competition, match_id, match, deadline):
    try:
        raw = fotmob.fetch_match_details(match_id, timeout=7, allow_public_fetch=True,
                                         budget=public_budget(deadline, requests=2))
        general, status, identity = _prematch_identity(raw)
        kickoff = stamp(match["kickoff"])
        if (identity != (match_id, str(competition.fotmob_id), match["home_id"], match["away_id"])
                or stamp(general.get("matchTimeUTCDate")) != kickoff or stamp(status.get("utcTime")) != kickoff
                or status.get("finished") is not True or status.get("awarded") is True
                or fotmob._is_cancelled({"status": status})):
            return None
        expected = fotmob._extract_xg_pair(raw, "Expected goals (xG)")
        goals = fotmob._extract_score(raw)
        if expected is not None and goals is not None and list(goals) == match["score"]:
            return _result(*expected, *goals)
    except fotmob.FotMobSourceRefusal:
        raise
    except Exception:
        return None
    return None


class _PitchAPIRequests:
    def __init__(self, deadline, client=None, connection=None):
        self.deadline = deadline
        self.client = client
        self.connection = connection
        self.calls = 0

    def _client(self):
        if time.monotonic() >= self.deadline:
            raise pitchapi_source.PitchAPIError("pitchapi_refresh_deadline")
        if self.client is None:
            if self.connection is None:
                raise pitchapi_source.PitchAPIError("pitchapi_managed_connection_required")
            self.client = pitchapi_source.PitchAPIClient(self.connection)
        return self.client

    def cached(self, url, after):
        reader = getattr(self._client(), "read_archived", None)
        return reader(url, after=after) if reader else None

    def fetch(self, url):
        if self.calls >= PITCHAPI_REQUEST_LIMIT:
            raise pitchapi_source.PitchAPIError("pitchapi_request_budget_exhausted")
        client = self._client()
        self.calls += 1
        return client.fetch_json(url)


def _pitchapi_cached_catalog(value, as_of):
    if not isinstance(value, dict):
        return None
    at = stamp(value.get("received_at"))
    digest, receipt = value.get("sha256"), value.get("receipt_sha256")
    rows = value.get("leagues")
    if (at is None or not timedelta(0) <= as_of - at <= PITCHAPI_CATALOG_AGE
            or not isinstance(digest, str) or not re.fullmatch(r"[0-9a-f]{64}", digest)
            or not isinstance(receipt, str) or not re.fullmatch(r"[0-9a-f]{64}", receipt)):
        return None
    try:
        leagues = pitchapi_source.parse_league_catalog({"data": {"leagues": rows}})
    except pitchapi_source.PitchAPIError:
        return None
    return {"received_at": utc_iso(at), "sha256": digest, "receipt_sha256": receipt,
            "leagues": [{"id": row.league_id, "name": row.name,
                         "country_code": row.country_code} for row in leagues]}, leagues


def _pitchapi_result(code, match_id, match, block, fetch, *, read_archived=None):
    if len(match.get("score", ())) != 2:
        raise pitchapi_source.PitchAPIError("pitchapi_finished_score_missing")
    expected = pitchapi_source.ExpectedFixture(
        league_id=block["provider_league_id"], match_id=match_id,
        home_team_id=match["home_id"], away_team_id=match["away_id"],
        home_team=match["home"], away_team=match["away"], kickoff=stamp(match["kickoff"]),
        score=tuple(match["score"]), league_name=block["provider_league_name"],
    )
    match_url = pitchapi_source.match_url(match_id)
    match_response = read_archived(match_url, expected.kickoff) if read_archived else None
    if match_response is None or not pitchapi_source._match_identity(
            pitchapi_source._parse_match(match_response.payload), expected):
        match_response = fetch(match_url)
    if not pitchapi_source._match_identity(pitchapi_source._parse_match(match_response.payload), expected):
        return None
    shots_url = pitchapi_source.shots_url(match_id)
    shots_response = read_archived(shots_url, match_response.received_at) if read_archived else None
    if shots_response is None:
        shots_response = fetch(shots_url)
    result = pitchapi_source.result_from_payloads(
        block["provider_league_id"], match_id, expected, match_response.payload, shots_response.payload)
    if result is None:
        return None
    return result, {
        "provider": "pitchapi", "match_sha256": match_response.body_sha256,
        "match_receipt_sha256": match_response.receipt_sha256,
        "match_received_at": utc_iso(match_response.received_at),
        "shots_sha256": shots_response.body_sha256, "shots_receipt_sha256": shots_response.receipt_sha256,
        "shots_received_at": utc_iso(shots_response.received_at),
    }


def _finished(calendar, as_of):
    return {match_id: row for match_id, row in calendar.items()
            if row["state"] == "finished" and stamp(row["kickoff"]) < as_of}


def _known_result(cached, candidate):
    if not isinstance(cached, list) or len(cached) != 4:
        return None
    valid = _result(*cached)
    return valid if valid and valid[2:] == candidate["score"] else None


def _pitch_xg(source, mid, match, as_of):
    source = record(source)
    if source.get("provider") != "pitchapi" or source.get("match_id") != mid:
        return None
    for key in ("match_sha256", "shots_sha256", "match_receipt_sha256", "shots_receipt_sha256"):
        if not isinstance(source.get(key), str) or not re.fullmatch(r"[a-f0-9]{64}", source[key]):
            return None
    match_at, shots_at = (stamp(source.get(key)) for key in ("match_received_at", "shots_received_at"))
    kickoff = stamp(match.get("kickoff"))
    if None in (match_at, shots_at, kickoff) or not kickoff < match_at <= shots_at <= as_of:
        return None
    return _known_result(source.get("result"), match)


def _block(absolute_ids, results, required_teams, team_ids=None):
    team_ids = team_ids or {}
    teams = {team_id: {"title": team_id, "history": []} for team_id in required_teams}
    dates = []
    for match_id, row in sorted(absolute_ids.items(), key=lambda item: (item[1]["kickoff"], item[0])):
        home_xg, away_xg, home_goals, away_goals = results[match_id]
        dates.append({"xG": {"h": home_xg, "a": away_xg}, "isResult": True})
        for team_id, xg_for, xg_against, goals_for, goals_against in (
            (row["home_id"], home_xg, away_xg, home_goals, away_goals),
            (row["away_id"], away_xg, home_xg, away_goals, home_goals),
        ):
            team_id = team_ids.get(team_id, team_id)
            if team_id in teams:
                teams[team_id]["history"].append({"date": row["kickoff"], "xG": xg_for, "xGA": xg_against,
                                                   "scored": goals_for, "missed": goals_against})
    return {"teams": teams, "dates": dates}


def _match_fixture(fixture, calendar, *, pitchapi_block=None):
    kickoff = stamp(fixture["kickoff"])

    def matching(mid, row, side):
        if pitchapi_block is not None:
            if same_team(fixture.get(side), row.get(side)):
                return True
            crosswalk = PITCHAPI_TEAM_NAMES.get((fixture.get("league"), team_key(fixture.get(side))))
            if crosswalk is None:
                return False
            provider_name, pitchapi_team_id, fotmob_team_id = crosswalk
            vendor_id = row[side + "_id"]
            if (provider_name != team_key(row[side]) or pitchapi_team_id != vendor_id):
                return False
            if pitchapi_block.get("provider") == "pitchapi":
                return True
            team_ids = record(pitchapi_block.get("fotmob_team_ids"))
            return (
                numeric_id(record(pitchapi_block.get("fotmob_match_ids")).get(mid))
                and all(numeric_id(team_ids.get(row[k])) for k in ("home_id", "away_id"))
                and team_ids[vendor_id] == fotmob_team_id
            )
        return any(same_team(fixture.get(name), row.get(fotmob_name))
                   for name in (side, f"{side}_alias") for fotmob_name in (side, f"{side}_short"))

    options = [(match_id, row) for match_id, row in calendar.items()
               if stamp(row["kickoff"]) == kickoff and matching(match_id, row, "home") and matching(match_id, row, "away")]
    if len(options) != 1:
        return None
    return options[0]


def _upcoming_teams(fixtures, block, as_of):
    calendar = record(block.get("calendar"))
    pitchapi = block if block.get("provider") == "pitchapi" else None
    teams = set()
    for fixture in fixtures:
        kickoff = stamp(fixture.get("kickoff"))
        if kickoff is None or kickoff <= as_of:
            continue
        match = _match_fixture(fixture, calendar, pitchapi_block=pitchapi)
        if match and match[1]["state"] == "scheduled":
            teams.update((match[1]["home_id"], match[1]["away_id"]))
    return teams


def _fixture_model(fixture, match, setup, current, prior, as_of, *, research=False):
    season, competition = setup
    if research and any(stamp(block.get("calendar_at")) is None or stamp(block["calendar_at"]) > as_of
                        for block in (current, prior)):
        return None
    eligible_prior = _finished(prior.get("calendar", {}), as_of)
    if len(eligible_prior) != competition.matches_per_season:
        return None
    current_ids, prior_ids = (record(block.get("fotmob_team_ids")) for block in (current, prior))
    home_id, away_id = (current_ids.get(match[k], match[k]) for k in ("home_id", "away_id"))
    required = {home_id, away_id}
    if len(required) != 2:
        return None
    if current.get("provider", "fotmob") != prior.get("provider", "fotmob"):
        # A team ID from one vendor must never look like an empty prior for the other.
        if current.get("provider") == "pitchapi" and any(mid not in current_ids for mid in (match["home_id"], match["away_id"])):
            return None
        if prior.get("provider") == "pitchapi" and not required <= set(prior_ids.values()):
            return None
    completed = _finished(current["calendar"], as_of)
    relevant = {match_id: row for match_id, row in completed.items()
                if {current_ids.get(row[k], row[k]) for k in ("home_id", "away_id")} & required}
    sources = {}
    registered_evidence = {}
    resolved = []
    for block, matches in ((prior, eligible_prior), (current, relevant)):
        registered, shots = _separate_xg(block)
        usable = {}
        for mid, row in matches.items():
            result = _known_result(registered.get(mid), row)
            if research and result is not None:
                registered_evidence[mid] = result
            if result is None and research:
                result = _pitch_xg(shots.get(mid), mid, row, as_of)
                if result is not None:
                    sources[mid] = shots[mid]
            if result is None:
                return None
            usable[mid] = result
        resolved.append(usable)
    if research and not sources:
        return None
    league = competition.model_league
    previous = _block(eligible_prior, resolved[0], required, prior_ids)
    recent = _block(relevant, resolved[1], required, current_ids)
    if any(not recent["teams"][team_id]["history"] and not previous["teams"][team_id]["history"] for team_id in required):
        return None
    snapshot = {f"{league}_{season - 1}": previous, f"{league}_{season}": recent}
    variants = soccer_model.fixture_variants(snapshot, home_id, league, away_id, league, season=str(season))
    if variants is None or len(variants) != 10:
        return None
    forms = [xg.recent_form(snapshot, team_id, season=str(season)) for team_id in (home_id, away_id)]
    hits = sum(form.over_2_5_hits for form in forms) if all(form and form.games == 5 for form in forms) else None
    digest = document_digest({"fixture_id": fixture["fixture_id"], "kickoff": fixture["kickoff"], "snapshot": snapshot})
    if research:
        from . import prediction_report
        from ..football_evidence.public_data import _model_quote

        observed = utc_iso(as_of)
        outputs = [variant.outputs for variant in variants]
        evidence = {"observed_at": observed, "sha256": digest}
        result = prediction_report._forecast_row("football-pitchapi-xg-research-v1", "pitchapi_research_xg", evidence,
                                                  lambda market, side: _model_quote(market, side, outputs))
        total = len(eligible_prior) + len(relevant)
        result.update(
            research_only=True, report_only=True, fixture_id=fixture["fixture_id"], kickoff=fixture["kickoff"],
            league=fixture["league"], home=fixture["home"], away=fixture["away"], input_sha256=digest,
            xg_source_counts={"registered_history": total - len(sources), "pitchapi_shots": len(sources)},
            registered_xg_sha256=document_digest(registered_evidence),
            xg_provenance_sha256=document_digest(sources),
            latest_xg_received_at=utc_iso(max(stamp(s["shots_received_at"]) for s in sources.values())),
            calendar_sha256=current.get("calendar_sha256"), calendar_receipt_sha256=current.get("calendar_receipt_sha256"),
            prior_calendar_sha256=prior.get("calendar_sha256"), calendar_observed_at=current["calendar_at"],
            prior_calendar_observed_at=prior["calendar_at"],
            registered_seed_sha256=[block.get("seed_sha256") for block in (prior, current)],
            valid_until=utc_iso(min(stamp(fixture["kickoff"]), stamp(current["calendar_at"]) + MODEL_AGE)),
        )
        del result["sha256"]
        result["sha256"] = document_digest(result)
        return result
    return {"season": str(season), "league": league, "observed_at": current["calendar_at"],
            "source": current["source"], "source_provider": current.get("provider", "fotmob"),
            "calendar_sha256": current.get("calendar_sha256"),
            "calendar_receipt_sha256": current.get("calendar_receipt_sha256"),
            "sha256": digest, "history_count": [len(relevant), len(eligible_prior)],
            "variant_names": [variant.spec.name for variant in variants],
            "lambdas": [list(variant.lambdas) for variant in variants], "over_2_5_hits": hits,
            "fixture_id": fixture["fixture_id"], "team_ids": [home_id, away_id], "kickoff": fixture["kickoff"]}


def refresh_models(fixtures, clock, source_cache, *, calendar_access=None, pitchapi_client=None,
                   pitchapi_connection=None):
    """Attach freshly matched xG inputs and return a portable rolling source cache."""
    access = calendar_access if calendar_access is not None else CalendarAccess()
    as_of = clock()
    touched = defaultdict(list)
    for fixture in fixtures:
        if fixture["league"] in COMPETITIONS and fixture["state"] == "scheduled":
            season = _season(stamp(fixture["kickoff"]))
            touched[(fixture["league"], season)].append(fixture)
    cache = record(source_cache)
    cached = record(cache.get("seasons")) if cache.get("version") == 1 else {}
    deadline = time.monotonic() + MODEL_REFRESH_SECONDS
    pitchapi_requests = _PitchAPIRequests(deadline, pitchapi_client, pitchapi_connection)
    pitchapi_state = record(cache.get("pitchapi_state"))
    if pitchapi_connection is not None and pitchapi_state.get("status") == "paused" and not access.preview:
        try:
            official = pitchapi_source.PitchAPIClient(pitchapi_connection).source_status()
        except pitchapi_source.PitchAPIError as error:
            official = {**pitchapi_state, "archive_error": error.code}
        recovery = official.get("last_recovery")
        if official["status"] == "paused":
            pitchapi_state = official
        elif recovery and (pitchapi_state.get("pause_sha256") == recovery["pause_sha256"] or
                           (stamp(pitchapi_state.get("since_utc")) is not None and
                            stamp(pitchapi_state["since_utc"]) <= stamp(recovery["recovered_utc"]))):
            pitchapi_state = official
    catalog, catalog_leagues = None, None
    # Results and xG feed the domestic study even through byes and gaps in
    # Polymarket listings. Only the fixture modeling loop needs a listing.
    current_keys = set(touched) | {(code, _season(as_of)) for code in COMPETITIONS}
    targets = current_keys | {(code, year - 1) for code, year in current_keys}
    model_inputs = {}
    sources = {}

    def recent_archive(url, age):
        return pitchapi_requests.cached(url, clock() - age) or pitchapi_requests.fetch(url)

    def pitchapi_catalog():
        nonlocal catalog, catalog_leagues
        if catalog is not None:
            return catalog, catalog_leagues
        cached_catalog = _pitchapi_cached_catalog(cache.get("pitchapi_catalog"), as_of)
        if cached_catalog is not None:
            catalog, catalog_leagues = cached_catalog
            return catalog, catalog_leagues
        response = recent_archive(pitchapi_source.league_catalog_url(), PITCHAPI_CATALOG_AGE)
        catalog_leagues = pitchapi_source.parse_league_catalog(response.payload)
        if not catalog_leagues:
            raise pitchapi_source.PitchAPIError("pitchapi_league_catalog_empty")
        catalog = {
            "received_at": utc_iso(response.received_at), "sha256": response.body_sha256,
            "receipt_sha256": response.receipt_sha256,
            "leagues": [{"id": item.league_id, "name": item.name,
                         "country_code": item.country_code} for item in catalog_leagues],
        }
        return catalog, catalog_leagues

    def mark_pitchapi_refusal(error):
        if error.http_status in PITCHAPI_REFUSAL_STATUSES or error.code == "pitchapi_html_refused":
            pitchapi_state.update(status="paused", since_utc=utc_iso(clock()), category=error.code,
                                  http_status=error.http_status, pause_sha256=error.pause_sha256)

    def pitchapi_fallback(key, previous):
        code, year = key
        if key in current_keys:
            if not any(stamp(f["kickoff"]) > clock() for f in touched.get(key, ())):
                return key, previous.copy(), {}
        else:
            next_key = (code, year + 1)
            next_block = model_inputs.get(next_key, {})
            if (not _upcoming_teams(touched.get(next_key, ()), next_block, clock())
                    or access.pause is not None and next_block.get("provider") != "pitchapi"):
                return key, previous.copy(), {}
            # A closed season with its original complete xG needs no alternate calendar or shots.
            completed = _finished(record(previous.get("calendar")), clock())
            if len(completed) == COMPETITIONS[code].matches_per_season and all(
                    _known_result(record(previous.get("results")).get(mid), row) for mid, row in completed.items()):
                return key, previous.copy(), {}
        if pitchapi_state.get("status") == "paused":
            failed = previous.copy()
            failed["source_failure"] = {"provider": "pitchapi", "reason_code": "pitchapi_unavailable",
                                        "category": "pitchapi_paused", "http_status": pitchapi_state.get("http_status")}
            return key, failed, {"error": "pitchapi_paused", "category": pitchapi_state.get("category"),
                                 "http_status": pitchapi_state.get("http_status")}
        try:
            catalog_value, leagues = pitchapi_catalog()
            age = CALENDAR_AGE if key in current_keys else CALENDAR_RECHECK
            fetched = _pitchapi_calendar(key[0], key[1], COMPETITIONS[key[0]], leagues,
                                         catalog_value, lambda url: recent_archive(url, age))
            _remap_cached_results(previous, fetched)
            failures = record(previous.get("source_failures"))
            if access.pause is not None:
                failures["fotmob"] = {"category": access.pause["category"],
                                       "http_status": access.pause["http_status"],
                                       "observed_at": access.pause["failed_utc"]}
            fetched.update(source_failures=failures, seed_sha256=previous.get("seed_sha256"))
            pitchapi_state.update(status="active", last_success_utc=fetched["calendar_at"])
            return key, fetched, {}
        except pitchapi_source.PitchAPIError as error:
            mark_pitchapi_refusal(error)
            category = error.code
            failed = previous.copy()
            failed["source_failure"] = {"provider": "pitchapi", "reason_code": "pitchapi_unavailable",
                                        "category": category,
                                        "http_status": error.http_status, "observed_at": utc_iso(clock())}
            return key, failed, {"error": "pitchapi_unavailable", "category": category,
                                 "http_status": error.http_status}
        except Exception:
            failed = previous.copy()
            failed["source_failure"] = {"provider": "pitchapi", "reason_code": "pitchapi_unavailable",
                                        "category": "pitchapi_invalid_response",
                                        "observed_at": utc_iso(clock())}
            return key, failed, {"error": "pitchapi_unavailable", "category": "pitchapi_invalid_response"}

    def prepare(key):
        code, year = key
        previous = record(cached.get(f"{code}:{year}"))
        prior_at = stamp(previous.get("calendar_at"))
        max_age = CALENDAR_AGE if key in current_keys else CALENDAR_RECHECK
        if access.pause is not None:
            if (key not in current_keys and prior_at is not None and prior_at <= as_of
                    and previous.get("provider", "fotmob") == "fotmob"):
                complete = _finished(record(previous.get("calendar")), as_of)
                if (len(complete) == COMPETITIONS[code].matches_per_season and
                        all(_known_result(record(previous.get("results")).get(mid), row)
                            for mid, row in complete.items())):
                    return key, previous.copy(), {}
            if (previous.get("provider") == "pitchapi" and prior_at is not None and previous.get("calendar")
                    and timedelta(0) <= as_of - prior_at <= max_age):
                return key, previous.copy(), {}
            if access.preview:
                return key, previous.copy(), {"error": "calendar_paused"}
            return pitchapi_fallback(key, previous)
        if (prior_at is not None and previous.get("calendar")
                and (key not in current_keys or access.recovered_at is None or prior_at > access.recovered_at)
                and timedelta(0) <= as_of - prior_at <= max_age):
            return key, previous.copy(), {}
        if access.preview:
            return key, previous.copy(), {"error": "calendar_cache_only"}
        try:
            fetched = _calendar(COMPETITIONS[code], year, deadline, clock)
        except fotmob.FotMobSourceRefusal as error:
            access.record_refusal(code, year, clock(), error)
            return pitchapi_fallback(key, previous)
        except Exception as error:
            failure = calendar_failure(error)
            failed = previous.copy()
            failed["source_failure"] = {
                "provider": "fotmob", "reason_code": failure["error"], "category": failure["category"],
                "http_status": failure.get("http_status"), "observed_at": utc_iso(clock()),
            }
            return key, failed, failure
        _remap_cached_results(previous, fetched)
        fetched["seed_sha256"] = previous.get("seed_sha256")
        return key, fetched, {}

    # One calendar request at a time under the scan lock. A rejection is durable
    # before another league can request the same source. Live fixtures go first.
    for target in sorted(targets, key=lambda key: (key not in touched, key not in current_keys, key)):
        key, block, failure = prepare(target)
        model_inputs[key] = block
        sources[f"{key[0]}:{key[1]}"] = {"error": None, **failure, "scheduled": len(record(block.get("calendar")))}

    lineup_windows = record(cache.get("pitchapi_lineup_windows"))
    if touched and access.pause is not None and not access.preview:
        from .pitchapi_lineups import observe_review_windows

        lineup_windows = observe_review_windows(touched, model_inputs, lineup_windows, _match_fixture,
                                               pitchapi_requests, clock, pitchapi_state, mark_pitchapi_refusal)

    desired = {f"{COMPETITIONS[code].model_league}_{year}" for code, year in targets}
    seed = _seed_rows(PUBLIC_SEEDS, desired)
    model_stamp = clock()
    def missing_results():
        missing_by_league = defaultdict(deque)
        upcoming = {key: _upcoming_teams(group, model_inputs[key], model_stamp) for key, group in touched.items()}
        for key, block in model_inputs.items():
            code, year = key
            calendar = record(block.get("calendar"))
            if not calendar:
                continue
            finished = _finished(calendar, model_stamp)
            past, pitch = _separate_xg(block)
            saved = {match_id: score for match_id, row in finished.items()
                     if (score := _known_result(past.get(match_id), row))}
            inputs = seed.get(f"{COMPETITIONS[code].model_league}_{year}")
            if inputs and len(saved) < len(finished):
                tolerance = timedelta(0) if block.get("provider") == "pitchapi" else timedelta(hours=2)
                _seed_verified(inputs[1], finished, saved, clock_tolerance=tolerance)
                block["seed_sha256"] = inputs[0]
            block["results"] = saved
            block["pitchapi_results"] = {mid: row for mid, row in pitch.items()
                                         if mid not in saved and mid in finished and _pitch_xg(row, mid, finished[mid], model_stamp)}
            block["xg_lanes_version"] = 1
            block.pop("result_sources", None)
            usable = saved.keys() | block["pitchapi_results"].keys()
            retry = record(block.get("retry"))
            block["retry"] = {mid: at for mid, at in retry.items()
                               if mid in finished and mid not in usable and stamp(at)}
            required = upcoming.get(key, set())
            candidates = finished
            if block.get("provider") == "pitchapi":
                needs_full_prior = (upcoming.get((code, year + 1))
                                    and len(finished) == COMPETITIONS[code].matches_per_season)
                if not needs_full_prior:
                    candidates = {mid: row for mid, row in finished.items()
                                  if required.intersection((row["home_id"], row["away_id"]))}
            by_priority = sorted(candidates, key=lambda mid: (
                not bool(required & {finished[mid]["home_id"], finished[mid]["away_id"]}),
                -stamp(finished[mid]["kickoff"]).timestamp(), mid,
            ))
            for mid in by_priority:
                if mid not in usable and (mid not in block["retry"] or stamp(block["retry"][mid]) <= model_stamp):
                    missing_by_league[key].append((key, mid, finished[mid]))
        pending = []
        while not access.preview and missing_by_league and len(pending) < HISTORY_REQUEST_LIMIT:
            for key in list(missing_by_league):
                provider = model_inputs[key].get("provider")
                if (access.pause is not None and provider != "pitchapi"
                        or provider == "pitchapi" and pitchapi_state.get("status") == "paused"):
                    del missing_by_league[key]
                    continue
                pending.append(missing_by_league[key].popleft())
                if not missing_by_league[key]:
                    del missing_by_league[key]
                if len(pending) == HISTORY_REQUEST_LIMIT:
                    break
        return pending

    # Missing rows are round-robined across leagues. A FotMob refusal switches
    # the affected season blocks to the independently archived PitchAPI source.
    pending = missing_results()
    while pending and time.monotonic() < deadline:
        key, mid, match = pending.pop(0)
        code, year = key
        block = model_inputs[key]
        try:
            if block.get("provider") == "pitchapi":
                result = _pitchapi_result(code, mid, match, block, pitchapi_requests.fetch,
                                          read_archived=pitchapi_requests.cached)
                score, provenance = result if result is not None else (None, None)
            else:
                score = _historical_result(COMPETITIONS[code], mid, match, deadline)
                provenance = None
        except fotmob.FotMobSourceRefusal as error:
            access.record_refusal(code, year, clock(), error)
            for fallback_key, previous in list(model_inputs.items()):
                if previous.get("provider") == "pitchapi":
                    continue
                _, replacement, failure = pitchapi_fallback(fallback_key, previous)
                model_inputs[fallback_key] = replacement
                sources[f"{fallback_key[0]}:{fallback_key[1]}"] = {
                    "error": None, **failure, "scheduled": len(record(replacement.get("calendar"))),
                    "fallback_from": "fotmob_detail_refusal",
                }
            pending = missing_results()
            continue
        except pitchapi_source.PitchAPIError as error:
            if error.code in {"pitchapi_request_budget_exhausted", "pitchapi_refresh_deadline"}:
                # The source did not refuse this fixture. Its missing row remains eligible next scan.
                continue
            mark_pitchapi_refusal(error)
            block["source_failure"] = {"provider": "pitchapi", "reason_code": "pitchapi_unavailable",
                                       "category": error.code,
                                       "http_status": error.http_status, "observed_at": utc_iso(clock())}
            block["retry"][mid] = utc_iso(clock() + HISTORY_RETRY)
            if pitchapi_state.get("status") == "paused":
                pitchapi_state["status"] = "paused"
                break
            continue
        if score is not None:
            if provenance:
                block["pitchapi_results"][mid] = {**provenance, "result": score, "match_id": mid}
            else:
                block["results"][mid] = score
            block["retry"].pop(mid, None)
        else:
            block["retry"][mid] = utc_iso(clock() + HISTORY_RETRY)

    observed = clock()
    if touched:
        from .domestic import league_tail_inputs

    for (code, season), group in touched.items():
        competition = COMPETITIONS[code]
        current = model_inputs[(code, season)]
        prior = model_inputs[(code, season - 1)]
        for fixture in group:
            fixture.pop("model", None)
            fixture.pop("pitchapi_research_model", None)
            fixture.pop("pitchapi_calendar", None)
        if isinstance(current.get("source_failure"), dict):
            failure = current["source_failure"]
            fixture_failure = {
                "provider": failure.get("provider"), "reason_code": failure.get("reason_code"),
                "category": failure.get("category"), "http_status": failure.get("http_status"),
                "observed_at": failure.get("observed_at"),
            }
            for fixture in group:
                fixture["source_failure"] = fixture_failure
        calendar = record(current.get("calendar"))
        current_at = stamp(current.get("calendar_at"))
        if (current_at is None or not timedelta(0) <= observed - current_at <= MODEL_AGE
                or (access.recovered_at is not None and current.get("provider") != "pitchapi"
                    and current_at <= access.recovered_at)):
            for fixture in group:
                fixture.update(reason="赛程源暂不可用，仅观察", reason_code="calendar_unavailable")
            continue
        try:
            league_totals = league_tail_inputs(competition, current, prior, observed)
        except (KeyError, TypeError, ValueError, OverflowError):
            league_totals = None
        for fixture in group:
            matching = _match_fixture(fixture, calendar,
                                      pitchapi_block=current if current.get("provider") == "pitchapi" else None)
            if not matching:
                fixture.update(reason="独立赛程未匹配，仅观察", reason_code="independent_fixture_unmatched")
                continue
            match_id, match = matching
            fixture["fixture_id"] = match_id
            fixture["fixture_source"] = current.get("provider", "fotmob")
            if current.get("provider") == "pitchapi":
                fixture.update(provider_home_team_id=match["home_id"], provider_away_team_id=match["away_id"],
                               provider_league_id=current["provider_league_id"], provider_fixture_id=match_id)
                official_match = record(current.get("fotmob_match_ids")).get(match_id)
                official_teams = record(current.get("fotmob_team_ids"))
                for field in ("fotmob_home_id", "fotmob_away_id", "fotmob_league_id"):
                    fixture.pop(field, None)
                if official_match and {match["home_id"], match["away_id"]} <= official_teams.keys():
                    fixture.update(fixture_id=official_match, fotmob_home_id=official_teams[match["home_id"]],
                                   fotmob_away_id=official_teams[match["away_id"]], fotmob_league_id=str(competition.fotmob_id))
            else:
                fixture.update(fotmob_home_id=match["home_id"], fotmob_away_id=match["away_id"],
                               fotmob_league_id=str(competition.fotmob_id))
            if match["state"] != "scheduled":
                fixture.update(state=match["state"] if match["state"] in {"cancelled", "postponed"} else "started",
                               watch=False, reason="独立赛程状态有变")
                continue
            if current.get("provider") == "pitchapi":
                fixture["pitchapi_calendar"] = {
                    "observed_at": current["calendar_at"], "body_sha256": current.get("calendar_sha256"),
                    "receipt_sha256": current.get("calendar_receipt_sha256"),
                }
            if current.get("calendar"):
                try:
                    model = _fixture_model(fixture, match, (season, competition), current, prior, observed)
                except (KeyError, TypeError, ValueError, OverflowError, ZeroDivisionError):
                    fixture.update(reason="球队模型输入或计算出错", reason_code="team_model_computation_error")
                    continue
                if current.get("provider") == "pitchapi" and "fotmob_home_id" not in fixture:
                    model = None
                if model is not None:
                    if league_totals is not None:
                        model["league_totals"] = league_totals | {"observed_at": utc_iso(observed)}
                    fixture.update(model=model, reason="有十变体模型，需核盘口和首发")
                else:
                    fixture.update(reason="两队xG或上季基线不齐，仅观察", reason_code="team_model_history_incomplete")
                    if not (current.get("pitchapi_results") or prior.get("pitchapi_results")):
                        continue
                    try:
                        shadow = _fixture_model(fixture, match, (season, competition), current, prior, observed,
                                                research=True)
                    except (KeyError, TypeError, ValueError, OverflowError, ZeroDivisionError):
                        fixture.update(reason="研究模型输入或计算出错", reason_code="pitchapi_research_model_error")
                        continue
                    if shadow is not None:
                        fixture["pitchapi_research_model"] = shadow
                        fixture.update(reason="已生成含 PitchAPI 射门 xG 的零元研究预测，正式模型所需输入未齐",
                                       reason_code="team_model_registered_xg_missing")

    for (code, year), block in model_inputs.items():
        calendar = record(block.get("calendar"))
        sources[f"{code}:{year}"].update(result_rows=len(block.get("results", {})),
                                         completed=len(_finished(calendar, observed)),
                                         calendar_at=block.get("calendar_at"),
                                         provider=block.get("provider", "fotmob"),
                                         calendar_sha256=block.get("calendar_sha256"),
                                         calendar_receipt_sha256=block.get("calendar_receipt_sha256"),
                                         source_failures=block.get("source_failures", {}),
                                         failure=block.get("source_failure"))
    # Preserve any still-relevant season blocks from leagues with no listings
    # in this scan so that interruptions and byes do not force a cold start.
    oldest = min(year for _, year in targets)
    preserved = {name: value for name, value in cached.items() if re.fullmatch(r"[a-z0-9]+:\d{4}", name)
                 and int(name.rsplit(":", 1)[1]) >= oldest and isinstance(value, dict)}
    preserved.update({f"{code}:{year}": block for (code, year), block in model_inputs.items() if block.get("calendar")})
    refreshed_cache = {"version": 1, "seasons": preserved}
    if lineup_windows:
        refreshed_cache["pitchapi_lineup_windows"] = lineup_windows
    refreshed_cache["pitchapi_state"] = pitchapi_state
    refreshed_cache["pitchapi_catalog"] = catalog or cache.get("pitchapi_catalog")
    if touched and not access.preview and access.pause is None:
        from .lineups import refresh as refresh_starting_xis

        refresh_starting_xis(fixtures, refreshed_cache, cache.get("lineup_history"), clock, deadline, access)
    if (access.preview or access.pause is not None) and "lineup_history" in cache:
        refreshed_cache["lineup_history"] = cache["lineup_history"]
    if access.pause is not None:
        pause = access.pause
        source = sources.get(f"{pause['league']}:{pause['season']}")
        if source is not None:
            source.update(fotmob_status="paused", fotmob_category=pause["category"],
                          fotmob_http_status=pause["http_status"])
            if source.get("provider") != "pitchapi":
                source.update(error="calendar_paused", category=pause["category"], http_status=pause["http_status"])
        for key, group in touched.items():
            use_fallback_model = model_inputs.get(key, {}).get("provider") == "pitchapi"
            for fixture in group:
                if fixture["state"] == "scheduled" and not use_fallback_model:
                    fixture.pop("model", None)
                    fixture.pop("lineup_history", None)
                    fixture["reason"] = "独立赛历来源已暂停，仅观察"
    sources["pitchapi"] = {"status": pitchapi_state.get("status", "inactive"),
                           "http_status": pitchapi_state.get("http_status"),
                           "category": pitchapi_state.get("category"), "requests": pitchapi_requests.calls,
                           "catalog_at": (catalog or cache.get("pitchapi_catalog") or {}).get("received_at")}
    if pitchapi_state.get("archive_error"):
        sources["pitchapi"]["archive_error"] = pitchapi_state["archive_error"]
    return sources, refreshed_cache
