"""Football evidence collection from the registered football_lineup_history source."""
from __future__ import annotations

from .clubs import details_url
from .public_data import BOOK_AGE, CONFIRMED_LINEUPS, clean_label, document_digest, numeric_id, record, stamp, utc_iso
from collections import Counter
from datetime import timedelta
import re


POLICY = "fotmob-last-five-league-starting-xis-v1"
HISTORY_GAMES = 5
COMPLETION_LAG = timedelta(hours=3)
_DIGEST = re.compile(r"[0-9a-f]{64}")
_SIDES = ("home", "away")


def _ids(values, length):
    return (isinstance(values, list) and len(values) == length
            and all(isinstance(player, str) and numeric_id(player) == player and int(player) > 0 for player in values)
            and len(set(values)) == length)


def _has_signature(doc):
    return (isinstance(doc, dict) and bool(doc.get("sha256"))
            and doc["sha256"] == document_digest({k: v for k, v in doc.items() if k != "sha256"}))


def _target(fixture):
    return {"fixture_id": fixture.get("fixture_id"), "fixture_key": fixture.get("id"),
            "league_id": fixture.get("fotmob_league_id"), "competition": fixture.get("league"),
            "team_ids": [fixture.get("fotmob_home_id"), fixture.get("fotmob_away_id")],
            "kickoff": fixture.get("kickoff")}


def _valid_match(row, spec, as_of):
    r = record(row)
    observed, kickoff = stamp(r.get("observed_at")), stamp(r.get("kickoff"))
    sides = r.get("lineups")
    return (all(r.get(k) == v for k, v in spec.items()) and _has_signature(r)
            and r.get("source") == details_url(spec["fixture_id"]) and clean_label(r.get("provider"))
            and _DIGEST.fullmatch(str(r.get("raw_sha256") or "")) is not None
            and observed is not None and kickoff is not None and kickoff + COMPLETION_LAG <= observed <= as_of
            and isinstance(sides, list) and len(sides) == 2
            and all(isinstance(s, dict) and _ids(s.get("starters"), 11) and s.get("goalkeeper") in s["starters"] for s in sides)
            and not (set(sides[0]["starters"]) & set(sides[1]["starters"])))


def _bound(context, fixture):
    data = record(context)
    return (data.get("fixture_id") == fixture.get("fixture_id") and bool(data.get("fixture_id"))
            and data.get("team_ids") == [fixture.get("fotmob_home_id"), fixture.get("fotmob_away_id")]
            and data.get("kickoff") == fixture.get("kickoff")
            and data.get("source") == details_url(fixture["fixture_id"]) and _has_signature(data)
            and isinstance(data.get("lineups"), list) and len(data["lineups"]) == 2
            and all(isinstance(team, dict) for team in data["lineups"]))


def _complete(team):
    starters = team.get("starters")
    formation = str(team.get("formation") or "").split("-")
    return (_ids(starters, 11) and team.get("goalkeeper") in starters
            and all(part.isascii() and part.isdigit() and 0 < len(part) < 3 for part in formation)
            and sum(map(int, formation)) == 10)


def _rotation(current, before, history):
    previous = [set(s["starters"]) for s in history]
    differences = [len(b-a) for a,b in zip(previous,previous[1:])]
    current_turnover = len(set(current["starters"])-previous[-1])
    known_keepers = {s["goalkeeper"] for s in history}
    prior_starts = Counter(p for s in previous for p in s)
    new_absences = sorted(current["absences"].keys() - before["absences"].keys())
    newly_missing = [p for p in new_absences if prior_starts[p] > HISTORY_GAMES // 2]
    issues = []
    if current["goalkeeper"] not in known_keepers:
        issues.append("unfamiliar_starting_goalkeeper")
    if current_turnover > max(differences):
        issues.append("abnormal_starting_xi_turnover")
    if newly_missing:
        issues.append("newly_unavailable_regular")
    return {"reasons": issues, "recent_turnovers": differences, "current_turnover": current_turnover,
            "starting_goalkeeper": current["goalkeeper"], "recent_goalkeepers": sorted(known_keepers),
            "new_absences": {p: prior_starts[p] for p in new_absences}, "newly_unavailable_regulars": newly_missing}


def evaluate(fixture, context, before, as_of):
    """Return (passes, reason, evidence). This route requires a fresh confirmed XI and genuine prior capture."""
    ctx, baseline, reference = record(context), record(before), record(fixture.get("lineup_history"))
    trace = {"policy": POLICY, "as_of": utc_iso(as_of), "target": _target(fixture), "teams": {},
             "current_sha256": ctx.get("sha256"), "baseline_sha256": baseline.get("sha256"),
             "reference_sha256": reference.get("sha256"), "reference_compiled_at": reference.get("compiled_at")}
    at, older, kickoff = stamp(ctx.get("observed_at")), stamp(baseline.get("observed_at")), stamp(fixture.get("kickoff"))
    if (not _bound(ctx, fixture) or not _bound(baseline, fixture) or not at or not older or not kickoff
            or not older < at <= as_of < kickoff or as_of - at > BOOK_AGE or at - older > timedelta(hours=7)):
        return False, "history_lineup_identity_or_clock_invalid", trace
    if (ctx.get("lineup_type") not in CONFIRMED_LINEUPS or not clean_label(ctx.get("lineup_provider"))
            or not all(_complete(side) for side in ctx["lineups"])
            or set(ctx["lineups"][0]["starters"]) & set(ctx["lineups"][1]["starters"])):
        return False, "history_current_xi_unconfirmed", trace
    if not all(team.get("absences_complete") is True and isinstance(team.get("absences"), dict)
               for observed in (ctx, baseline) for team in observed["lineups"]):
        return False, "history_availability_unknown", trace
    if any(set(team["starters"]) & team["absences"].keys() for team in ctx["lineups"]):
        return False, "history_starter_unavailable", trace
    if baseline.get("lineup_type") in CONFIRMED_LINEUPS:
        for a, b in zip(baseline["lineups"], ctx["lineups"]):
            if not _ids(a.get("starters"), 11):
                if a.get("starters_unpublished") is not True:
                    return False, "history_previous_confirmed_xi_incomplete", trace
                continue
            if (set(a["starters"]) != set(b["starters"]) or (a.get("formation") and a["formation"] != b["formation"])
                    or a["absences"] != b["absences"]
                    or (a.get("goalkeeper") is not None and a["goalkeeper"] != b["goalkeeper"])):
                return False, "history_confirmed_lineup_changed", trace

    compiled, cal_at = stamp(reference.get("compiled_at")), stamp(reference.get("calendar_observed_at"))
    sides, matches = reference.get("chronological_ids"), record(reference.get("matches"))
    if (not _has_signature(reference) or reference.get("policy") != POLICY or reference.get("target") != _target(fixture)
            or compiled is None or cal_at is None or not cal_at <= compiled <= as_of
            or not _DIGEST.fullmatch(str(reference.get("calendar_sha256") or ""))
            or not isinstance(sides, list) or len(sides) != 2
            or not all(_ids(group, HISTORY_GAMES) for group in sides)):
        return False, "history_reference_unavailable", trace
    for i, side in enumerate(_SIDES):
        team_id = ctx["team_ids"][i]
        records, dates = [], []
        for mid in sides[i]:
            r = record(matches.get(mid))
            teams = r.get("team_ids")
            spec = {"fixture_id": mid, "league_id": fixture.get("fotmob_league_id"),
                    "kickoff": r.get("kickoff"), "team_ids": teams}
            if (mid == ctx["fixture_id"] or not _ids(teams, 2) or team_id not in teams
                    or not _valid_match(r, spec, compiled) or stamp(r["kickoff"]) + COMPLETION_LAG > cal_at):
                return False, "history_prior_fixture_or_clock_invalid", trace
            dates.append(stamp(r["kickoff"]))
            records.append(r["lineups"][teams.index(team_id)])
        if dates != sorted(set(dates)):
            return False, "history_prior_order_ambiguous", trace
        trace["teams"][side] = _rotation(ctx["lineups"][i], baseline["lineups"][i], records) | {
            "fixture_ids": sides[i], "source_sha256": [matches[mid]["raw_sha256"] for mid in sides[i]],
            "observed_at": [matches[mid]["observed_at"] for mid in sides[i]]}
    issues = [why for side in _SIDES for why in trace["teams"][side]["reasons"]]
    return (False, "history_"+issues[0], trace) if issues else (True, "verified_lineup_history", trace)
