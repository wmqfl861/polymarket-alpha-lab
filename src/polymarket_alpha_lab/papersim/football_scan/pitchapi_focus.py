"""Recheck the scan's immutable PitchAPI fixture receipts for the pregame price screen."""
from __future__ import annotations

from datetime import timedelta
from functools import lru_cache
import re

from ..football_admission.calendar import COMPETITIONS, MODEL_AGE
from ..football_evidence.clubs import _season
from ..store_psycopg import optional_driver_errors
from . import clubs, pitchapi
from .public_data import document_digest, record, stamp, utc_iso


def _eligible(row, now):
    info = row["info"]
    anchor = record(info.get("pitchapi_calendar"))
    at = stamp(anchor.get("observed_at"))
    return (info.get("fixture_source") == "pitchapi" and info.get("league") in COMPETITIONS
            and info.get("id") in {row["id"], row.get("registered_source_id")} and info.get("id")
            and info.get("state") == row["fixture_state"] == "scheduled"
            and type(row["revision"]) is int and row["revision"] > 0
            and type(anchor.get("fixture_revision")) is int and anchor["fixture_revision"] == row["revision"]
            and row["first_seen"] <= row["last_seen"] <= now < row["kickoff"] == stamp(info.get("kickoff"))
            and at and at <= row["last_seen"] and timedelta(0) <= now - at <= MODEL_AGE
            and (row["revision"] == 1 or at >= row["first_seen"])
            and all(re.fullmatch(r"[a-f0-9]{64}", str(anchor.get(k))) for k in ("body_sha256", "receipt_sha256")))


def _binding(row, matches):
    info = row["info"]
    mid = info.get("provider_fixture_id")
    home, away = info.get("provider_home_team_id"), info.get("provider_away_team_id")
    teams = {home: info.get("fotmob_home_id"), away: info.get("fotmob_away_id")}
    crosswalk = {"fotmob_match_ids": {mid: info.get("fixture_id")}, "fotmob_team_ids": teams}
    bound = clubs._match_fixture(info, matches, pitchapi_block=crosswalk)
    if not bound or bound[0] != mid:
        return False
    match = bound[1]
    return (match["state"] == "scheduled" and match["score"] == (None, None)
            and (match["home_id"], match["away_id"]) == (home, away))


def verified_calendars(rows, now, read):
    """Only exact registered receipts and the latest unchanged fixture can qualify."""
    result = {}
    rows = [r for r in rows if _eligible(r, now)]
    if not rows:
        return result

    @lru_cache(maxsize=32)
    def league_at(url, league_id, until):
        response = read(url, until, now - MODEL_AGE)
        if response is None:
            return None, {}
        parsed = pitchapi.parse_league_matches(response.payload, league_id)
        return response, {m.match_id: {"kickoff": utc_iso(m.time_utc), "home": m.home_team, "away": m.away_team,
                                      "home_id": m.home_team_id, "away_id": m.away_team_id,
                                      "score": (m.score_home, m.score_away),
                                      "state": clubs._pitchapi_state(m.status) if m.status else None}
                          for m in parsed if m.time_utc is not None}

    catalog = read(pitchapi.league_catalog_url(), now, now - clubs.PITCHAPI_CATALOG_AGE)
    if catalog is None:
        return result
    leagues = pitchapi.parse_league_catalog(catalog.payload)
    for row in rows:
        info = row["info"]
        anchor = info["pitchapi_calendar"]
        at = stamp(anchor["observed_at"])
        try:
            league_id = clubs._pitchapi_league_id(leagues, info["league"])
            if league_id != info.get("provider_league_id"):
                continue
            season = _season(row["kickoff"])
            url = pitchapi.league_matches_url(league_id, f"{season}/{season + 1}")
            sealed, matches = league_at(url, league_id, at)
            if (sealed is None or sealed.body_sha256 != anchor["body_sha256"]
                    or sealed.receipt_sha256 != anchor["receipt_sha256"] or sealed.received_at != at
                    or not _binding(row, matches)):
                continue
            latest, latest_matches = league_at(url, league_id, now)
            if latest is None or latest.received_at < at or not _binding(row, latest_matches):
                continue
            witness = {"fixture_key": row["id"], "fixture_revision": row["revision"], "league": info["league"],
                       "provider_fixture_id": info["provider_fixture_id"], "provider_league_id": league_id,
                       "home_team_id": info["provider_home_team_id"], "away_team_id": info["provider_away_team_id"],
                       "kickoff": utc_iso(row["kickoff"]), "http_received_at": utc_iso(at),
                       "body_sha256": sealed.body_sha256, "receipt_sha256": sealed.receipt_sha256}
            result[row["id"]] = {**witness, "source": "pitchapi", "snapshot_sha256": document_digest(witness),
                                 "valid_until": utc_iso(min(row["kickoff"], at + MODEL_AGE))}
        except pitchapi.PitchAPIError:
            continue
    return result


def attach_calendars(rows, now):
    candidates = [r for r in rows if record(r["info"].get("pitchapi_calendar")) and _eligible(r, now)]
    if not candidates:
        return
    from .__main__ import _pitchapi_archive

    try:
        with _pitchapi_archive() as db:
            if db is None:
                return
            with db.transaction():
                db.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")

                def read(url, until, after):
                    return pitchapi.PitchAPIClient(db, clock=lambda: until).read_archived(url, after=after)

                verified = verified_calendars(candidates, now, read)
        for row in candidates:
            if row["id"] in verified:
                row["verified_pitchapi_calendar"] = verified[row["id"]]
    except (pitchapi.PitchAPIError, *optional_driver_errors()):
        return
