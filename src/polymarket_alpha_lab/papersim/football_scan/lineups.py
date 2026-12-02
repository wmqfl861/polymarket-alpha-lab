"""Football scan and queue from the registered football_lineup_history source."""
from __future__ import annotations

from ..football_evidence.lineups import COMPLETION_LAG, HISTORY_GAMES, POLICY, _DIGEST, _SIDES, _ids, _target, _valid_match
from .calendar_access import CalendarAccess
from .clubs import details_url
from .public_data import CONFIRMED_LINEUPS, clean_label, document_digest, numeric_id, public_budget, record, stamp, utc_iso
from datetime import timedelta
from polymarket_alpha_lab.papersim import fotmob
import hashlib
import json
import time


REQUESTS_PER_SCAN = 20
COLLECTION_SECONDS = 12
RETRY_DELAY = timedelta(minutes=30)
SOURCE_CACHE_LIMIT = 2_000_000  # football_store.save_source_cache caps the entire feed/1 document.


def _signed(doc):
    return doc | {"sha256": document_digest(doc)}


def _match(match_id, row, league_id):
    return {"fixture_id": match_id, "league_id": league_id, "kickoff": row.get("kickoff"),
            "team_ids": [row.get("home_id"), row.get("away_id")]}


def _roster(team):
    players = team.get("starters")
    if not isinstance(players, list) or len(players) != 11 or not all(isinstance(p, dict) for p in players):
        return None
    starters = [numeric_id(player.get("id")) for player in players]
    keepers = [numeric_id(player.get("id")) for player in players if numeric_id(player.get("positionId")) == "11"]
    if not _ids(starters, 11) or len(keepers) != 1:
        return None
    return {"starters": sorted(starters), "goalkeeper": keepers[0]}


def _fetch(spec, clock, deadline):
    """Return only verified prior starting rosters, with their actual retrieval timestamp."""
    from .clubs import _prematch_identity

    if time.monotonic() >= deadline:
        return None
    raw_hash = None

    def on_bytes(_, data):
        nonlocal raw_hash
        raw_hash = hashlib.sha256(data).hexdigest()

    try:
        payload = fotmob.fetch_match_details(spec["fixture_id"], allow_public_fetch=True, timeout=4,
                                             budget=public_budget(deadline, requests=2), response_sink=on_bytes)
        at = clock()
        general, status, identity = _prematch_identity(payload)
        teams = spec["team_ids"]
        kickoff = stamp(spec["kickoff"])
        if (identity != (spec["fixture_id"], spec["league_id"], *teams)
                or kickoff is None or at - kickoff < COMPLETION_LAG
                or stamp(general.get("matchTimeUTCDate")) != kickoff or stamp(status.get("utcTime")) != kickoff
                or status.get("finished") is not True or status.get("awarded") is True
                or status.get("postponed") is True or fotmob._is_cancelled({"status": status})):
            return None
        lineup = record(record(payload.get("content")).get("lineup"))
        provider = clean_label(lineup.get("source"))
        ordered = [record(lineup.get(side + "Team")) for side in _SIDES]
        records = [_roster(team) for team in ordered]
        if (not raw_hash or not provider or lineup.get("lineupType") not in CONFIRMED_LINEUPS
                or numeric_id(lineup.get("matchId")) != spec["fixture_id"]
                or [numeric_id(team.get("id")) for team in ordered] != teams or not all(records)
                or set(records[0]["starters"]) & set(records[1]["starters"])):
            return None
        return _signed(spec | {"lineups": records, "source": details_url(spec["fixture_id"]), "provider": provider,
                               "observed_at": utc_iso(at), "raw_sha256": raw_hash})
    except fotmob.FotMobSourceRefusal:
        raise
    except Exception:
        # An unavailable or changing public feed leaves the normal model and its direct lineup path usable.
        return None


def _last_five(fixture, calendar, as_of):
    target = _target(fixture)
    mid, teams, kickoff = target["fixture_id"], target["team_ids"], stamp(target["kickoff"])
    official = record(calendar.get(mid))
    if (not numeric_id(mid) or not numeric_id(target["league_id"]) or not _ids(teams, 2)
            or not kickoff or as_of >= kickoff or official.get("state") != "scheduled"
            or stamp(official.get("kickoff")) != kickoff or [official.get("home_id"), official.get("away_id")] != teams):
        return None
    output = []
    for team_id in teams:
        previous = []
        for prior_id, value in calendar.items():
            row = record(value)
            if (row.get("state") != "finished" or team_id not in (row.get("home_id"), row.get("away_id"))
                    or not numeric_id(prior_id) or mid == prior_id):
                continue
            at = stamp(row.get("kickoff"))
            if at and at <= as_of - COMPLETION_LAG:
                previous.append((at, prior_id, row))
        selected = sorted(previous, key=lambda item: (item[0], item[1]))[-HISTORY_GAMES:]
        if len(selected) != HISTORY_GAMES or len({item[0] for item in selected}) != HISTORY_GAMES:
            return None
        output.append([_match(i, row, target["league_id"]) for _, i, row in selected])
    return output


def _size(doc):
    return len(json.dumps(doc, ensure_ascii=False, allow_nan=False).encode("utf-8"))


def refresh(fixtures, source_cache, old, clock, model_deadline, calendar_access=None):
    """Prepare nearby fixtures after the ordinary xG model, within the same scan deadline."""
    from .clubs import COMPETITIONS, MODEL_AGE, _season

    access = calendar_access if calendar_access is not None else CalendarAccess()
    if access.preview or access.pause is not None:
        return
    now = clock()
    groups, needed = [], {}
    cache = record(old)
    prior = record(cache.get("matches")) if cache.get("policy") == POLICY else {}
    retry = record(cache.get("retry")) if cache.get("policy") == POLICY else {}
    seasons = record(source_cache.get("seasons"))
    for fixture in sorted(fixtures, key=lambda f: str(f.get("kickoff") or "")):
        code = fixture.get("league")
        kickoff = stamp(fixture.get("kickoff"))
        if code not in COMPETITIONS or fixture.get("state") != "scheduled" or not kickoff or not fixture.get("model"):
            continue
        comp = COMPETITIONS[code]
        season = _season(kickoff)
        block = record(seasons.get(f"{code}:{season}"))
        cal_at, cal_hash = stamp(block.get("calendar_at")), block.get("calendar_sha256")
        if (cal_at is None or not timedelta(0) <= now - cal_at <= MODEL_AGE
                or not _DIGEST.fullmatch(str(cal_hash or "")) or fixture.get("fotmob_league_id") != str(comp.fotmob_id)):
            continue
        reference = _last_five(fixture, record(block.get("calendar")), cal_at)
        if reference:
            groups.append((fixture, reference, block["calendar_at"], cal_hash))
            for side in reference:
                for match in side:
                    needed.setdefault(match["fixture_id"], (code, season, match))

    valid, delays, pending = {}, {}, []
    for mid, (code, season, spec) in needed.items():
        if _valid_match(prior.get(mid), spec, now):
            valid[mid] = prior[mid]
        elif (retry_at := stamp(retry.get(mid))) and now < retry_at <= now + RETRY_DELAY:
            delays[mid] = retry[mid]
        elif len(pending) < REQUESTS_PER_SCAN:
            pending.append((code, season, spec))
    deadline = min(model_deadline, time.monotonic() + COLLECTION_SECONDS)
    for code, season, spec in pending:
        if time.monotonic() >= deadline:
            break
        mid = spec["fixture_id"]
        try:
            response = _fetch(spec, clock, deadline)
        except fotmob.FotMobSourceRefusal as error:
            access.record_refusal(code, season, clock(), error)
            return
        if response:
            valid[mid] = response
        else:
            delays[mid] = utc_iso(clock() + RETRY_DELAY)
    at = clock()
    for fixture, histories, calendar_at, calendar_hash in groups:
        ids = [[item["fixture_id"] for item in side] for side in histories]
        required = dict.fromkeys(mid for side in ids for mid in side)
        if all(mid in valid for mid in required) and at < stamp(fixture["kickoff"]):
            fixture["lineup_history"] = _signed({"policy": POLICY, "target": _target(fixture),
                "compiled_at": utc_iso(at), "calendar_observed_at": calendar_at, "calendar_sha256": calendar_hash,
                "chronological_ids": ids, "matches": {mid: valid[mid] for mid in required}})

    # The optional reference must never make an otherwise usable complete season cache unsavable.
    if valid or delays:
        saved = {"policy": POLICY, "matches": {}, "retry": delays}
        capacity = SOURCE_CACHE_LIMIT - _size(source_cache) - _size(saved) - 64
        for mid in needed:
            if mid not in valid:
                continue
            cost = _size({mid: valid[mid]}) + 2
            if cost <= capacity:
                saved["matches"][mid] = valid[mid]
                capacity -= cost
        if capacity >= 0:
            source_cache["lineup_history"] = saved
