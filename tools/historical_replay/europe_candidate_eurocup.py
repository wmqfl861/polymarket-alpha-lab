"""Replay the two registered EuroCup rest clocks against the same available finals."""

from collections import Counter
from datetime import UTC, datetime, timedelta
from hashlib import sha256
import json

from polymarket_alpha_lab.papersim.basketball_study.models import (
    EURO_OT_RESULT_DELAY,
    eurocl_fixture,
)
from polymarket_alpha_lab.papersim.basketball_study.public_data import stamp, utc_iso


SEASONS = (*range(2018, 2025), 2026)
ARCHIVE_CUTOFF = datetime(2026, 11, 19, tzinfo=UTC)


def build_inputs(bodies):
    """Read the registered official members and enumerate targets before model coverage."""
    history = []
    targets = []
    members = {}
    for year in SEASONS:
        season_code = f"U{year}"
        member = f"{season_code}.json"
        payload = json.loads(bodies[member])
        rows = payload["data"]
        if not isinstance(rows, list) or payload["total"] != len(rows):
            raise ValueError(f"EuroCup row count differs from source total in {member}")
        seen = {}
        counts = Counter(source_rows=len(rows))
        for raw in rows:
            game_id = raw["identifier"]
            season = raw["season"]
            if (season["code"] != season_code or season["competitionCode"] != "U"
                    or season["year"] != year or not isinstance(game_id, str)
                    or not game_id.startswith(f"{season_code}_")):
                raise ValueError(f"EuroCup source identity mismatch in {member}, game {game_id}")
            if game_id in seen:
                if raw != seen[game_id]:
                    raise ValueError(f"Conflicting EuroCup records for {game_id} in {member}")
                counts["identical_duplicates"] += 1
                continue
            seen[game_id] = raw
            fixture = eurocl_fixture(raw)
            if fixture is None or fixture["state"] != "final":
                counts["not_a_parsed_final"] += 1
                continue
            kickoff = stamp(fixture["kickoff"])
            if kickoff >= ARCHIVE_CUTOFF:
                counts["outside_archive_cutoff"] += 1
                continue
            if raw.get("available_at") is not None:
                available = stamp(raw["available_at"])
                if available is None or available < kickoff:
                    raise ValueError(f"Invalid explicit EuroCup result availability for {game_id} in {member}")
                fixture["available_at"] = utc_iso(available)
            history.append(fixture)
            counts["history_finals"] += 1
            # The production parser already requires distinct clubs and unequal
            # positive integer scores. The target list adds the registered window.
            if year == 2026:
                if all(30 <= fixture[key] <= 200 for key in ("home_score", "away_score")):
                    targets.append(fixture)
                    counts["targets"] += 1
                else:
                    counts["targets_outside_score_window"] += 1
        members[member] = dict(counts)

    # eurocl_fixture normalizes every kickoff to UTC for this provider.
    ordered = tuple(sorted(history, key=lambda game: (game["kickoff"], game["id"])))
    targets = tuple(sorted(targets, key=lambda game: (game["kickoff"], game["id"])))
    ids = "".join(game_id + "\n" for game_id in sorted(game["id"] for game in targets))
    audit = {"members": members, "history_finals": len(ordered), "targets": len(targets),
             "sorted_target_ids_lf_sha256": sha256(ids.encode("utf-8")).hexdigest()}
    return targets, ordered, ordered, audit


def compare_rest(forecast, fixture, known_history, cutoff):
    """Run the frozen formula with its two rest clocks over the actual cutoff's finals."""
    if cutoff.utcoffset() is None:
        raise ValueError("EuroCup prediction cutoff requires a time zone")
    cutoff = cutoff.astimezone(UTC)
    fixture_day = stamp(fixture["kickoff"]).replace(hour=0, minute=0, second=0, microsecond=0)
    if cutoff not in (fixture_day - timedelta(days=1), fixture_day):
        raise ValueError("EuroCup cutoff must be the registered prior or fixture UTC midnight")

    # The formula uses its date for both availability and rest. Seal the input
    # population first so advancing that date cannot admit a new result.
    known = tuple(known_history)
    for row in known:
        ready = stamp(row.get("available_at")) or stamp(row["kickoff"]) + EURO_OT_RESULT_DELAY
        if row["id"] == fixture["id"] or row["state"] != "final" or ready > cutoff:
            raise ValueError(f"EuroCup game {row['id']} is ineligible at the prediction cutoff")
    old = forecast(fixture, known, cutoff)
    candidate = forecast(fixture, known, fixture_day)
    return old, candidate
