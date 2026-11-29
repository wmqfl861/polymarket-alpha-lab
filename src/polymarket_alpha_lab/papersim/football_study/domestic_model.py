"""Registered football study routines from football_model."""

from __future__ import annotations
from collections import defaultdict
from datetime import timedelta
import hashlib
import json
import os
from pathlib import Path
import re
from polymarket_alpha_lab.papersim import fotmob, soccer_model, xg
from .inputs import (
    clean_label,
    document_digest,
    number,
    numeric_id,
    record,
    stamp,
    team_key,
    utc_iso,
)
from ..football_admission.calendar import COMPETITIONS, _calendar_url


SEED_ROOT = Path(os.environ.get("PAL_FOOTBALL_SEED_ROOT") or Path.home() / "paper-sim").expanduser()


PUBLIC_SEEDS = (
    SEED_ROOT / "understat_latest.json",
    SEED_ROOT / "championship_20261108" / "xg_fotmob_championship.json",
    SEED_ROOT / "round41" / "raw" / "xg_fotmob_eredivisie.json",
)


_SCORE = re.compile(r"(\d{1,2})\s*[-:–]\s*(\d{1,2})")


def _season(kickoff):
    return kickoff.year if kickoff.month >= 7 else kickoff.year - 1


def _score(value):
    matched = _SCORE.fullmatch(value) if isinstance(value, str) else None
    return tuple(map(int, matched.groups())) if matched else None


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


def _seed_verified(seeded, calendar, verified):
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
                   if at is not None and abs(at - kickoff) <= timedelta(hours=2) and score[2:] == match["score"]]
        if len(choices) == 1:
            verified[match_id] = choices[0]


def _finished(calendar, as_of):
    return {match_id: row for match_id, row in calendar.items()
            if row["state"] == "finished" and stamp(row["kickoff"]) < as_of}


def _known_result(cached, candidate):
    if not isinstance(cached, list) or len(cached) != 4:
        return None
    valid = _result(*cached)
    return valid if valid and valid[2:] == candidate["score"] else None


def _block(absolute_ids, results, required_teams):
    teams = {team_id: {"title": team_id, "history": []} for team_id in required_teams}
    dates = []
    for match_id, row in sorted(absolute_ids.items(), key=lambda item: (item[1]["kickoff"], item[0])):
        home_xg, away_xg, home_goals, away_goals = results[match_id]
        dates.append({"xG": {"h": home_xg, "a": away_xg}, "isResult": True})
        for team_id, xg_for, xg_against, goals_for, goals_against in (
            (row["home_id"], home_xg, away_xg, home_goals, away_goals),
            (row["away_id"], away_xg, home_xg, away_goals, home_goals),
        ):
            if team_id in teams:
                teams[team_id]["history"].append({"date": row["kickoff"], "xG": xg_for, "xGA": xg_against,
                                                   "scored": goals_for, "missed": goals_against})
    return {"teams": teams, "dates": dates}


def _fixture_model(fixture, match, setup, current, prior, as_of):
    season, competition = setup
    eligible_prior = _finished(prior.get("calendar", {}), as_of)
    if len(eligible_prior) != competition.matches_per_season or eligible_prior.keys() - prior["results"].keys():
        return None
    required = {match["home_id"], match["away_id"]}
    completed = _finished(current["calendar"], as_of)
    relevant = {match_id: row for match_id, row in completed.items()
                if {row["home_id"], row["away_id"]} & required}
    if relevant.keys() - current["results"].keys():
        return None
    league = competition.model_league
    previous = _block(eligible_prior, prior["results"], required)
    recent = _block(relevant, current["results"], required)
    if any(not recent["teams"][team_id]["history"] and not previous["teams"][team_id]["history"] for team_id in required):
        return None
    snapshot = {f"{league}_{season - 1}": previous, f"{league}_{season}": recent}
    home_id, away_id = match["home_id"], match["away_id"]
    variants = soccer_model.fixture_variants(snapshot, home_id, league, away_id, league, season=str(season))
    if variants is None or len(variants) != 10:
        return None
    forms = [xg.recent_form(snapshot, team_id, season=str(season)) for team_id in (home_id, away_id)]
    hits = sum(form.over_2_5_hits for form in forms) if all(form and form.games == 5 for form in forms) else None
    digest = document_digest({"fixture_id": fixture["fixture_id"], "kickoff": fixture["kickoff"], "snapshot": snapshot})
    return {"season": str(season), "league": league, "observed_at": current["calendar_at"],
            "source": current["source"], "sha256": digest, "history_count": [len(relevant), len(eligible_prior)],
            "variant_names": [variant.spec.name for variant in variants],
            "lambdas": [list(variant.lambdas) for variant in variants], "over_2_5_hits": hits,
            "fixture_id": fixture["fixture_id"], "team_ids": [home_id, away_id], "kickoff": fixture["kickoff"]}
