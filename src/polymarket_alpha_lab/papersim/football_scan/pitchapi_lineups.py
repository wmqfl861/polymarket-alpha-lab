"""Read PitchAPI starting lineups as timed research observations for matched fixtures."""
from __future__ import annotations

import re
from datetime import timedelta

from ..football_admission.calendar import MODEL_AGE
from ..football_evidence.public_data import CONFIRMED_BASELINE, published_lineup_time
from ..store_psycopg import optional_driver_errors
from . import pitchapi
from .public_data import document_digest, record, stamp, utc_iso
from .service import historical_owner, stage_windows


_PLAYER = re.compile(r"p_[A-Za-z0-9]{6}\Z")
_SHA = re.compile(r"[0-9a-f]{64}\Z")


def _side(raw):
    if raw is None:
        return {"confirmed": None, "starter_count": 0, "lineup_type": None}, set()
    if not isinstance(raw, dict) or type(raw.get("confirmed")) is not bool:
        raise pitchapi.PitchAPIError("pitchapi_lineup_confirmation_invalid")
    starters = raw.get("starters")
    if not isinstance(starters, list) or len(starters) > 11:
        raise pitchapi.PitchAPIError("pitchapi_lineup_starters_invalid")
    players = set()
    for player in starters:
        player_id = record(player).get("player_id")
        if not isinstance(player_id, str) or not _PLAYER.fullmatch(player_id) or player_id in players:
            raise pitchapi.PitchAPIError("pitchapi_lineup_player_identity_invalid")
        players.add(player_id)
    confirmed = raw["confirmed"]
    kind = raw.get("lineup_type")
    if (kind not in (None, "standard", "predicted", "confirmed")
            or (kind == "predicted" and confirmed) or (kind == "confirmed" and not confirmed)):
        raise pitchapi.PitchAPIError("pitchapi_lineup_confirmation_invalid")
    return {"confirmed": confirmed, "starter_count": len(players), "lineup_type": kind}, players


def _lineup_status(home, away):
    if home["starter_count"] == away["starter_count"] == 0:
        return "unpublished"
    if home["starter_count"] == away["starter_count"] == 11:
        if home["confirmed"] and away["confirmed"]:
            return "confirmed"
        if not home["confirmed"] and not away["confirmed"]:
            return "predicted" if home["lineup_type"] == away["lineup_type"] == "predicted" else "unconfirmed"
    return "partial"


def observation(response, binding, calendar, window, now):
    stage, opening, closing = window
    calendar_at = stamp(calendar.get("calendar_at"))
    if (calendar_at is None or calendar_at > now
            or not opening <= response.requested_at <= response.received_at < closing
            or response.received_at > now):
        raise pitchapi.PitchAPIError("pitchapi_lineup_window_invalid")
    data = pitchapi._envelope_data(response.payload)
    if (data.get("match_id") != binding["provider_fixture_id"]
            or pitchapi._team(data.get("home_team"))[0] != binding["provider_home_team_id"]
            or pitchapi._team(data.get("away_team"))[0] != binding["provider_away_team_id"]
            or binding["provider_home_team_id"] == binding["provider_away_team_id"]):
        raise pitchapi.PitchAPIError("pitchapi_lineup_match_identity_invalid")
    if "home" not in data or "away" not in data:
        raise pitchapi.PitchAPIError("pitchapi_lineup_sides_missing")
    home, home_players = _side(data["home"])
    away, away_players = _side(data["away"])
    if home_players & away_players:
        raise pitchapi.PitchAPIError("pitchapi_lineup_player_identity_invalid")
    return {
        **binding, "provider": "pitchapi", "research_only": True, "stage": stage,
        "status": _lineup_status(home, away), "home": home, "away": away,
        "observed_at": utc_iso(response.received_at), "requested_at": utc_iso(response.requested_at),
        "available_at": utc_iso(max(calendar_at, response.received_at)),
        "body_sha256": response.body_sha256, "receipt_sha256": response.receipt_sha256,
        "calendar_sha256": calendar["calendar_sha256"], "calendar_receipt_sha256": calendar["calendar_receipt_sha256"],
        "calendar_observed_at": utc_iso(calendar_at), "goalkeepers_verified": False, "absences_available": False,
    }


def _read(requests, mid, opening):
    try:
        url = pitchapi.lineups_url(mid)
        return requests.cached(url, opening) or requests.fetch(url)
    except optional_driver_errors():
        raise pitchapi.PitchAPIError("pitchapi_archive_read_failed") from None


def bind_revision(info, old, revision, observed, *, unchanged):
    """Keep evidence of this occurrence, including through scans between its two review windows."""
    key = "pitchapi_lineup_observation"
    candidate = info.pop(key, None)
    prior = record(old["info"].get(key)) if old and unchanged else {}
    for value in (candidate, prior):
        item = record(value)
        when = stamp(item.get("observed_at") or item.get("attempted_at"))
        if (not item or info.get("state") != "scheduled" or when is None or when > observed
                or item.get("fixture_revision", revision) != revision or item.get("fixture_key") != info.get("id")
                or stamp(item.get("kickoff")) != stamp(info.get("kickoff"))
                or any(not info.get(k) or item.get(k) != info[k]
                       for k in ("league", "provider_fixture_id", "provider_home_team_id", "provider_away_team_id"))
                or item.get("sha256") != document_digest({k: v for k, v in item.items() if k != "sha256"})):
            continue
        if old and not unchanged and when <= old["last_seen"]:
            continue
        if (revision > 1 and unchanged and when < old["first_seen"]
                and not (prior.get("fixture_revision") == revision and prior.get("stage") == item.get("stage")
                         and prior.get("observed_at") == item.get("observed_at")
                         and prior.get("attempted_at") == item.get("attempted_at")
                         and prior.get("receipt_sha256") == item.get("receipt_sha256"))):
            continue
        body = {k: v for k, v in item.items() if k != "sha256"}
        body["fixture_revision"] = revision
        info[key] = {**body, "sha256": document_digest(body)}
        break


def observe_review_windows(touched, seasons, previous, match_fixture, requests, clock, source_state, on_error):
    """Use each existing T90/T30 window once, sharing the calendar/shot request budget."""
    saved, attempts = {}, {}
    for key, group in touched.items():
        season = seasons[key]
        if season.get("provider") != "pitchapi":
            continue
        calendar = record(season.get("calendar"))
        for fixture in group:
            fixture.pop("pitchapi_lineup_observation", None)
            now = clock()
            kickoff = stamp(fixture.get("kickoff"))
            if not fixture.get("id") or kickoff is None or now >= kickoff or fixture.get("state") != "scheduled":
                continue
            windows = stage_windows(kickoff, fixture.get("watch") is True, historical_owner(fixture, kickoff))
            window = next((w for w in windows if w[0] in {"t90", "t30"} and w[1] <= now < w[2]), None)
            fixture_key = fixture["id"]
            existing = record(saved.get(fixture_key) or record(previous).get(fixture_key))
            if not window and not existing:
                continue
            matched = match_fixture(fixture, calendar, pitchapi_block=season)
            if not matched:
                continue
            mid, match = matched
            if match["state"] != "scheduled" or stamp(match["kickoff"]) != kickoff:
                continue
            binding = {"fixture_key": fixture_key, "league": fixture["league"], "kickoff": utc_iso(kickoff),
                       "provider_fixture_id": mid, "provider_league_id": season["provider_league_id"],
                       "provider_home_team_id": match["home_id"], "provider_away_team_id": match["away_id"]}
            request_key = (mid, kickoff, window[0]) if window else None
            existing_at = stamp(existing.get("available_at") or existing.get("attempted_at"))
            if (all(existing.get(k) == v for k, v in binding.items()) and existing_at and existing_at <= now
                    and existing.get("sha256") == document_digest({k: v for k, v in existing.items() if k != "sha256"})):
                saved[fixture_key] = fixture["pitchapi_lineup_observation"] = existing
                if not window or window[0] == existing.get("stage"):
                    if request_key:
                        attempts[request_key] = existing
                    continue
            calendar_at = stamp(season.get("calendar_at"))
            confirmed_at = (published_lineup_time(fixture, fixture[CONFIRMED_BASELINE])
                            if fixture.get("fixture_id") and fixture.get(CONFIRMED_BASELINE) else None)
            if (not window or source_state.get("status") == "paused" or not calendar_at
                    or (confirmed_at is not None and confirmed_at <= now)
                    or not timedelta(0) <= now - calendar_at <= MODEL_AGE
                    or not all(_SHA.fullmatch(str(season.get(k))) for k in ("calendar_sha256", "calendar_receipt_sha256"))):
                continue
            if request_key in attempts:
                earlier = attempts[request_key]
                if any(earlier.get(k) != v for k, v in binding.items() if k != "fixture_key"):
                    continue
                report = {k: v for k, v in earlier.items() if k != "sha256"}
                report["fixture_key"] = fixture_key
            else:
                try:
                    report = observation(_read(requests, mid, window[1]), binding, season, window, clock())
                except pitchapi.PitchAPIError as error:
                    on_error(error)
                    if error.code in {"pitchapi_request_budget_exhausted", "pitchapi_refresh_deadline",
                                      "pitchapi_managed_connection_required"}:
                        continue
                    report = {**binding, "provider": "pitchapi", "research_only": True, "stage": window[0],
                              "status": "source_error", "reason_code": error.code, "http_status": error.http_status,
                              "attempted_at": utc_iso(now)}
            report["sha256"] = document_digest(report)
            attempts[request_key] = report
            saved[fixture_key] = fixture["pitchapi_lineup_observation"] = report
    return saved
