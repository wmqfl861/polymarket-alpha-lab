"""Read the registered EPL and La Liga ESPN research result collector without writing to it."""

import json
import re
import zlib
from urllib.parse import parse_qs, urlsplit

from .basketball_scan.prediction_report import _instant
from .basketball_study.public_data import document_digest, numeric_id, record, utc_iso
from .euro_soccer_store import source_state
from .source_pauses import CacheEvents
from .football_scan.espn_research_evidence import (
    LEAGUES,
    WIRE_PREFIX,
    bind_event,
    read_wire,
    stored_team_identity_matches,
    verify_observations,
)
from .football_scan.research_finals import MAX_BYTES, PREFIX
from .football_scan.research_finals import SCOPE as COLLECTION_SCOPE

BASIS = "espn_research_final"
SCOPE = "regulation_90_plus_stoppage"
HASH_FIELDS = ("scoreboard_sha256", "scoreboard_receipt_sha256", "summary_sha256", "summary_receipt_sha256")
MESSAGES = {
    "scheduled": "赛程来源仍列为待开赛，等待更新。",
    "in_progress": "比赛尚在进行，尚未公布终场比分。",
    "postponed": "赛事已延期，等待确定新的开赛时间。",
    "cancelled": "赛事已取消。",
    "no_binding": "开赛前没有核实同一比赛和两队身份。",
    "source_failure": "本轮未能取得可用的来源响应。",
    "conflict": "来源身份、赛前绑定或终场证据不一致，需要核查。",
    "no_verified_final": "尚未核实两份相符的终场比分原件。",
}


def _notice(state, reason=None, observed=None, recorded=None):
    result = {
        "state": state,
        "verified": False,
        "research_only": True,
        "basis": "espn_research_status",
        "reason": reason or state,
        "description": MESSAGES[state],
    }
    if observed:
        result["observed_at"] = utc_iso(observed)
    if recorded:
        result["recorded_at"] = utc_iso(recorded)
    return result


def _identity(doc, row):
    info = row["info"]
    return (
        doc.get("fixture_id") == row["id"]
        and type(doc.get("revision")) is int
        and doc["revision"] == row["revision"]
        and _instant(doc.get("kickoff")) == row["kickoff"]
        and all(doc.get(k) == info[k] for k in ("league", "home", "away"))
    )


def _espn_ids(doc, info):
    return (
        (doc.get("espn_league"), doc.get("espn_league_id")) == LEAGUES[info["league"]]
        and all(
            isinstance(doc.get(k), str) and numeric_id(doc[k]) for k in ("official_event_id", "home_id", "away_id")
        )
        and doc["home_id"] != doc["away_id"]
    )


def _hashes(doc):
    hashes = [doc.get(k) for k in HASH_FIELDS]
    if all(isinstance(h, str) and re.fullmatch("[0-9a-f]{64}", h) for h in hashes) and len(set(hashes)) == 4:
        return hashes
    return []


def _visible(doc, now):
    recorded = _instant(doc.get("recorded_at"))
    return bool(recorded and recorded <= now)


def _decode_wire(doc):
    try:
        if type(doc.get("bytes")) is not int or not 0 < doc["bytes"] <= MAX_BYTES:
            return None
        raw = read_wire(doc)
        body = json.loads(raw)
        return (len(raw), body) if isinstance(body, dict) else None
    except (ValueError, TypeError, KeyError, OSError, EOFError, zlib.error, RecursionError):
        return None


def _observation(doc, wires, route, row):
    body_sha, receipt_sha = doc[route + "_sha256"], doc[route + "_receipt_sha256"]
    size, payload = wires[body_sha]
    _, receipt = wires[receipt_sha]
    received = _instant(receipt.get("received_at"))
    requested = _instant(receipt.get("requested_at"))
    url = urlsplit(receipt.get("url", ""))
    league, identity = doc["espn_league"], doc["official_event_id"]
    query = (
        {"dates": [row["kickoff"].strftime("%Y%m%d")], "limit": ["100"]}
        if route == "scoreboard"
        else {"event": [identity]}
    )
    if (
        url.scheme != "https"
        or url.netloc != "site.api.espn.com"
        or url.fragment
        or url.path != f"/apis/site/v2/sports/soccer/{league}/{route}"
        or parse_qs(url.query, strict_parsing=True) != query
        or receipt.get("sha256") != body_sha
        or type(receipt.get("bytes")) is not int
        or receipt["bytes"] != size
        or requested is None
        or received is None
        or requested > received
        or received != _instant(doc[route + "_observed_at"])
    ):
        raise ValueError("espn_wire_receipt_mismatch")
    return payload


def _pair(row, pre, final, wires, now):
    tip, info = row["kickoff"], row["info"]
    stamp = _instant(final.get("observed_at"))
    filed = _instant(final.get("recorded_at"))
    conflict = _notice(
        "conflict", "research_final_evidence_conflict", stamp if stamp and stamp <= now else None, filed
    )
    if not (
        _identity(pre, row)
        and _identity(final, row)
        and _espn_ids(pre, info)
        and _espn_ids(final, info)
        and all(pre[k] == final[k] for k in ("official_event_id", "home_id", "away_id"))
        and pre.get("basis") == "espn_research_binding"
        and final.get("basis") == BASIS
        and final.get("result_scope") == SCOPE
        and final.get("research_only") is True
    ):
        return conflict
    pre_hashes, post_hashes = _hashes(pre), _hashes(final)
    if (
        not pre_hashes
        or not post_hashes
        or len(set(pre_hashes + post_hashes)) != 8
        or not all(h in wires for h in pre_hashes + post_hashes)
        or final.get("binding_sha256") != document_digest(pre)
    ):
        return conflict
    pre_saved = _instant(pre.get("recorded_at"))
    pa, pb, fa, fb = (
        _instant(doc.get(k)) for doc in (pre, final) for k in ("scoreboard_observed_at", "summary_observed_at")
    )
    first_seen = _instant(row.get("first_seen"))
    if first_seen and pre_saved and first_seen > pre_saved:
        return conflict
    if not (
        pa
        and pb
        and fa
        and fb
        and pre_saved
        and stamp
        and filed
        and max(pa, pb) <= pre_saved < tip < min(fa, fb)
        and stamp == max(fa, fb) <= filed <= now
    ):
        return conflict
    home, away = final.get("home_score"), final.get("away_score")
    if type(home) is not int or type(away) is not int or min(home, away) < 0:
        return conflict
    try:
        identity = bind_event(
            row,
            _observation(pre, wires, "scoreboard", row),
            _observation(pre, wires, "summary", row),
            identity_as_of=min(pa, pb),
        )
        if any(
            identity.get(k) != pre.get(k)
            for k in (
                "espn_league",
                "espn_league_id",
                "official_event_id",
                "home_id",
                "away_id",
                "registered_team_identity",
            )
        ):
            return conflict
        score = verify_observations(
            row,
            pre,
            _observation(final, wires, "scoreboard", row),
            _observation(final, wires, "summary", row),
            identity_as_of=min(pa, pb),
        )
        if score != {"home": home, "away": away}:
            return conflict
    except (ValueError, TypeError, LookupError, AttributeError):
        return conflict
    return {
        "state": "final",
        "verified": True,
        "research_only": True,
        "basis": BASIS,
        "result_scope": SCOPE,
        "home_score": home,
        "away_score": away,
        "official_id": final["official_event_id"],
        "home_id": final["home_id"],
        "away_id": final["away_id"],
        "source": "sealed_espn_scoreboard_and_summary",
        "observed_at": utc_iso(stamp),
        "recorded_at": utc_iso(filed),
        "binding_sha256": final["binding_sha256"],
        **{k: final[k] for k in HASH_FIELDS},
    }


def _status(doc, row, now):
    if not doc or not _visible(doc, now):
        return None
    seen, filed = _instant(doc.get("observed_at")), _instant(doc.get("recorded_at"))
    if not (seen and seen <= filed and _identity(doc, row)):
        return _notice("conflict", "research_status_identity_or_time_invalid", recorded=filed)
    state = doc.get("state")
    if state == "final":
        state = "no_verified_final"
    if not isinstance(state, str) or state not in MESSAGES:
        return _notice("conflict", "research_status_invalid", seen, filed)
    if state == "in_progress" and seen < row["kickoff"]:
        return _notice("conflict", "progress_before_registered_kickoff", seen, filed)
    reason = doc.get("reason")
    status = _notice(state, reason if isinstance(reason, str) else None, seen, filed)
    retry = _instant(doc.get("next_attempt_at"))
    if retry and retry > seen:
        status["next_attempt_at"] = utc_iso(retry)
    return status


def _packets(connection, fixtures, now, kinds):
    keys = {PREFIX + kind + "/" + key[0] + "/" + str(key[1]): (key, kind) for key in fixtures for kind in kinds}
    docs = {key: {} for key in fixtures}
    pause_key = PREFIX + "source-pause"
    _, pause, _, _ = source_state(CacheEvents(connection), pause_key, as_of=now)
    for row in connection.execute(
        "SELECT cache_key,payload FROM football_notify.source_cache WHERE cache_key=ANY(%s)", (list(keys),)
    ):
        key, kind = keys[row["cache_key"]]
        docs[key][kind] = record(row["payload"])

    future = {
        PREFIX + "status-history/" + key[0] + "/" + str(key[1]) + "/": key
        for key, packet in docs.items()
        if (at := _instant(packet.get("status", {}).get("recorded_at"))) and at > now
    }
    if future:
        for historic in connection.execute(
            """
            SELECT prefix,cache_key,payload FROM unnest(%s::text[]) prefixes(prefix)
            CROSS JOIN LATERAL (
                SELECT cache_key,payload FROM football_notify.source_cache
                WHERE cache_key LIKE prefix||'%%' AND pg_input_is_valid(payload->>'recorded_at','timestamptz')
                AND CASE WHEN pg_input_is_valid(payload->>'recorded_at','timestamptz')
                         THEN (payload->>'recorded_at')::timestamptz <= %s ELSE FALSE END
                ORDER BY (payload->>'recorded_at')::timestamptz DESC,cache_key DESC LIMIT 1
            ) saved
            """,
            (list(future), now),
        ):
            doc = record(historic["payload"])
            if historic["cache_key"].rsplit("/", 1)[-1] == document_digest(doc):
                docs[future[historic["prefix"]]]["status"] = doc
    return docs, pause or {}


def _pause_notice(pause, now):
    seen, filed = _instant(pause.get("observed_at")), _instant(pause.get("recorded_at"))
    if (
        pause.get("state") == "paused"
        and pause.get("scope") == COLLECTION_SCOPE
        and pause.get("reason") in ("http_refused", "html_response")
        and seen
        and filed
        and seen <= filed <= now
    ):
        return _notice("source_failure", "source_paused_" + pause["reason"], seen, filed) | {
            "http_status": pause.get("http_status")
        }
    return None


def _bound_at(doc, row, now):
    filed = _instant(doc.get("recorded_at"))
    board, summary = (_instant(doc.get(k + "_observed_at")) for k in ("scoreboard", "summary"))
    return bool(
        filed
        and filed <= now
        and board
        and summary
        and max(board, summary) <= filed < row["kickoff"]
        and doc.get("basis") == "espn_research_binding"
        and _identity(doc, row)
        and _espn_ids(doc, row["info"])
        and stored_team_identity_matches(doc, row["info"], min(board, summary))
        and _hashes(doc)
    )


def upcoming_status(connection, fixtures, now):
    """Pregame tracking only. No final or wire keys are read and no score fields are returned."""
    now = _instant(now)
    if not now:
        raise ValueError("fixture_result_time_invalid")
    eligible = {}
    for row in fixtures:
        info = record(row.get("info"))
        tip = _instant(row.get("kickoff"))
        first = _instant(row.get("first_seen"))
        if (
            tip
            and first
            and first <= now < tip
            and type(row.get("revision")) is int
            and row["revision"] > 0
            and isinstance(row.get("id"), str)
            and info.get("id") == row["id"]
            and _instant(info.get("kickoff")) == tip
            and info.get("sport", "football") == "football"
            and info.get("league") in LEAGUES
        ):
            eligible[row["id"], row["revision"]] = dict(row, kickoff=tip)
    if not eligible:
        return {}
    packets, pause = _packets(connection, eligible, now, ("binding", "status"))
    source_failure = _pause_notice(pause, now)
    output = {}
    for key, row in eligible.items():
        pre = packets[key].get("binding", {})
        status = _status(packets[key].get("status", {}), row, now)
        bound = _bound_at(pre, row, now) and _instant(row["first_seen"]) <= _instant(pre.get("recorded_at"))
        if _visible(pre, now) and not bound:
            status = _notice(
                "conflict", "research_binding_identity_invalid", recorded=_instant(pre.get("recorded_at"))
            )
        if bound and status and status["state"] == "no_binding":
            status = _notice(
                "conflict", "research_binding_and_status_conflict", recorded=_instant(status["recorded_at"])
            )
        if status and status["state"] in ("no_verified_final", "in_progress"):
            status = _notice(
                "conflict", "terminal_or_live_status_before_kickoff", recorded=_instant(status["recorded_at"])
            )
        if source_failure and (not status or status["state"] not in ("conflict", "postponed", "cancelled")):
            status = source_failure
        track = {
            "state": "not_started",
            "research_only": True,
            "binding_state": "bound"
            if bound
            else "no_binding"
            if status and status["state"] == "no_binding"
            else "conflict"
            if status and status["state"] == "conflict"
            else "awaiting_binding",
            "collection_state": status["state"] if status else "scheduled" if bound else "awaiting_check",
            "description": status["description"]
            if status
            else "已核对赛前赛历与单场资料，等待开赛。"
            if bound
            else "等待赛前核对双方球队和开球时间。",
        }
        if bound:
            track.update(
                official_id=pre["official_event_id"], binding_recorded_at=utc_iso(_instant(pre["recorded_at"]))
            )
        if status:
            track.update(
                {
                    k: status[k]
                    for k in ("reason", "observed_at", "recorded_at", "next_attempt_at", "http_status")
                    if k in status
                }
            )
        output[key] = track
    return output


def ongoing_results(connection, fixtures, now):
    if not fixtures:
        return {}
    docs, pause = _packets(connection, fixtures, now, ("binding", "verified", "status"))
    used = set()
    for packet in docs.values():
        if _visible(packet.get("verified", {}), now):
            for kind in ("binding", "verified"):
                used.update(_hashes(packet.get(kind, {})))
    wires = {}
    if used:
        for row in connection.execute(
            """
                SELECT cache_key,payload FROM football_notify.source_cache
                WHERE cache_key=ANY(%s) AND cache_key=%s||(payload->>'sha256')
                """,
            ([WIRE_PREFIX + h for h in used], WIRE_PREFIX),
        ):
            decoded = _decode_wire(row["payload"])
            if decoded:
                wires[row["cache_key"][len(WIRE_PREFIX) :]] = decoded
    result = {}
    source_failure = _pause_notice(pause, now)
    for key, packet in docs.items():
        row = fixtures[key]
        bound = packet.get("binding", {})
        verified = packet.get("verified", {})
        status = _status(packet.get("status", {}), row, now)
        if _visible(verified, now):
            final = _pair(row, bound, verified, wires, now)
            contradictory = (
                status
                and status["state"] in ("conflict", "postponed", "cancelled")
                and _instant(status["recorded_at"]) >= _instant(verified["recorded_at"])
            )
            result[key] = (
                _notice(
                    "conflict", "collector_reports_conflicting_result", recorded=_instant(status["recorded_at"])
                )
                if contradictory
                else final
            )
        elif status and status["state"] in ("conflict", "postponed", "cancelled"):
            result[key] = status
        elif source_failure:
            result[key] = source_failure
        elif status:
            result[key] = status
        elif _visible(bound, now):
            result[key] = (
                _notice("no_verified_final", "awaiting_final_evidence")
                if _identity(bound, row) and _espn_ids(bound, row["info"])
                else _notice("conflict", "research_binding_identity_invalid")
            )
    return result
