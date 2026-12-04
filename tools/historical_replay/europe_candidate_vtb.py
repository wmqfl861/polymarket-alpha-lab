"""Rebuild the registered VTB comparison from season-addressed official originals."""

from collections import Counter
from datetime import UTC, datetime
import json

from polymarket_alpha_lab.papersim.basketball_study import models


INFO_MEMBERS = {f"VTB-info-{year}.json": year - 1 for year in range(2019, 2026)}
CURRENT_MEMBER = "VTB-api-2027.json"
FREEZE = datetime(2026, 11, 19, tzinfo=UTC)


def _source_rows(bodies):
    for member in (*INFO_MEMBERS, CURRENT_MEMBER):
        if member not in bodies:
            raise ValueError(f"Missing registered VTB member {member}")
        payload = json.loads(bodies[member])
        if member == CURRENT_MEMBER:
            rows = payload["data"]
            count = payload["meta"]["count"]
            if type(count) is not int or not isinstance(rows, list) or len(rows) != count:
                raise ValueError(f"Incomplete VTB season in {member}")
        else:
            rows = payload
        if not isinstance(rows, list) or not all(isinstance(row, dict) for row in rows):
            raise ValueError(f"Invalid VTB season in {member}")
        yield member, rows


def _game_identity(raw, member):
    """Keep the identifying, scope and model fields even if the production parser declines a row."""
    if member == CURRENT_MEMBER:
        if type(raw.get("season")) is not int or raw["season"] != 2027:
            raise ValueError(f"VTB season differs from {member}")
        identity = raw.get("matchId")
        fields = ("competition", "matchStatus", "matchTimeUTC", "isTimeSet", "hostingTeamId", "extraPeriodsUsed")
        competitors = raw.get("competitors")
        if not isinstance(competitors, list):
            competitors = []
        sides = [(item.get("isHomeCompetitor"), item.get("teamId"), item.get("scoreString"))
                 for item in competitors if isinstance(item, dict)]
        # Official side order may vary without changing the home/away assignment.
        sides.sort(key=lambda side: side[0] is not True)
    else:
        identity = raw.get("GameID")
        fields = ("LeagueNameEn", "GameStatus", "GameDate", "HasTime", "GameTimeMsk", "TeamAid", "TeamBid",
                  "ScoreA", "ScoreB", "Periods")
        sides = []
    if identity is None or str(identity).strip() == "":
        raise ValueError(f"Missing VTB match ID in {member}")
    # JSON distinguishes a number from a boolean, and an integer score from 30.0.
    key = [member, *(raw.get(field) for field in fields), sides, raw.get("available_at")]
    return str(identity), json.dumps(key, separators=(",", ":"))


def _classify(raw, member):
    """Return the normalized final and the production/candidate exclusion reasons, if any."""
    if member == CURRENT_MEMBER:
        competition = raw.get("competition")
        league = "vtb"
        if raw.get("matchStatus") != "COMPLETE":
            return None, "not_final", None
        row = models.vtb_fixture(raw)
    else:
        competition = raw.get("LeagueNameEn")
        league = "VTB United League"
        if raw.get("GameStatus") != 1:
            return None, "not_final", None
        row = models._vtb_archive_row(raw, INFO_MEMBERS[member])

    scope_reason = None
    if not isinstance(competition, str) or not competition.strip():
        scope_reason = "unknown_competition"
    elif competition != league:
        scope_reason = f"other_competition/{competition}"
    if row is None:
        # The InfoBasket parser itself rejects other competitions. The current API parser does not.
        reason = scope_reason if member != CURRENT_MEMBER and scope_reason else "production_parser_rejected"
        return None, reason, None
    kickoff = models.stamp(row["kickoff"])
    if kickoff >= FREEZE:
        return None, "kickoff_at_or_after_freeze", None
    row = {**row, "competition": competition, "source_member": member}
    if raw.get("available_at") is not None:
        available = models.stamp(raw["available_at"])
        if available is None or available < kickoff:
            raise ValueError(f"Invalid explicit VTB result availability for {row['id']} in {member}")
        row["available_at"] = models.utc_iso(available)
    if scope_reason:
        return row, None, scope_reason
    if member != CURRENT_MEMBER and not (raw.get("TeamAid") and raw.get("TeamBid")):
        return row, None, "unknown_team"
    if row["home_code"] == row["away_code"]:
        return row, None, "same_team"
    # InfoBasket's production adapter accepts int-coercible values. The registered window is for integers.
    scores = (row["home_score"], row["away_score"]) if member == CURRENT_MEMBER else (raw["ScoreA"], raw["ScoreB"])
    if any(type(score) is not int for score in scores):
        return row, None, "non_integer_score"
    if scores[0] == scores[1]:
        return row, None, "tied_score"
    if min(scores) < 30 or max(scores) > 200:
        return row, None, "score_outside_30_200"
    return row, None, None


def build_inputs(bodies):
    """Return every eligible current target, both final histories, and per-member selection counts."""
    targets, old_history, candidate_history = [], [], []
    seen, by_member = {}, {}
    removed = []
    for member, rows in _source_rows(bodies):
        old_reasons, candidate_reasons = Counter(), Counter()
        old_count = candidate_count = target_count = duplicates = 0
        for raw in rows:
            identity, key = _game_identity(raw, member)
            if identity in seen:
                if seen[identity] != key:
                    raise ValueError(f"Conflicting VTB match ID {identity} in {member}")
                duplicates += 1
                continue
            seen[identity] = key
            row, old_reason, candidate_reason = _classify(raw, member)
            if old_reason:
                old_reasons[old_reason] += 1
                continue
            old_history.append(row)
            old_count += 1
            if candidate_reason:
                candidate_reasons[candidate_reason] += 1
                removed.append({"id": identity, "source_member": member, "reason": candidate_reason,
                                "home_score": row["home_score"], "away_score": row["away_score"]})
                continue
            candidate_history.append(row)
            candidate_count += 1
            if member == CURRENT_MEMBER:
                targets.append(row)
                target_count += 1
        by_member[member] = {"raw_rows": len(rows), "duplicate_rows": duplicates, "old_finals": old_count,
                             "candidate_finals": candidate_count, "targets": target_count,
                             "old_exclusions": dict(sorted(old_reasons.items())),
                             "additional_candidate_exclusions": dict(sorted(candidate_reasons.items()))}

    for group in (targets, old_history, candidate_history):
        group.sort(key=lambda row: (row["kickoff"], row["id"]))
    audit = {"sources": by_member, "old_finals": len(old_history), "candidate_finals": len(candidate_history),
             "targets": len(targets), "candidate_removals": sorted(removed, key=lambda row: row["id"])}
    return targets, old_history, candidate_history, audit
