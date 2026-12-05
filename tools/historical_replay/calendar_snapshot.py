"""Bind a derived calendar receipt to one market fixture and its original observation clock."""

import re
from datetime import timedelta

from polymarket_alpha_lab.papersim.fixture_predictions import _digest, _time
from polymarket_alpha_lab.papersim.football_admission.calendar import COMPETITIONS, MODEL_AGE


PREFIX = "sports/approved-calendar/v1/"
SHA256 = re.compile(r"[0-9a-f]{64}")


def _http_clock(receipt, cutoff, *, openligadb_native_prior=False):
    if not isinstance(receipt, dict):
        return None
    requested = _time(receipt.get("http_requested_at"))
    received = _time(receipt.get("http_received_at"))
    published = _time(receipt.get("center_published_at"))
    attested = _time(receipt.get("http_evidence_center_published_at", receipt.get("center_published_at")))
    status = receipt.get("http_status")
    # Batch 57 binds two earlier native requests to a verified OpenLigaDB member. It records no status code.
    native = (openligadb_native_prior and status is None and receipt.get("http_evidence_batch_id") == 57
              and receipt.get("http_evidence_dataset") == "peer-football-source-receipts-s2"
              and receipt.get("http_evidence_version") == "source-778449c9b1e1b7159e00"
              and receipt.get("http_evidence_manifest_sha256") == "bc77ac2b9f08229691e2ad535a2f3558ef6be03a22564054ca527e34354cc1c6"
              and receipt.get("http_receipt_sha256") == "cb0ec29a402159f247d9af9b89dee0e1c564761b3df8bece26588e53cbc7c911"
              and isinstance(receipt.get("http_event_receipt_id"), str)
              and re.fullmatch(r"pm861-openligadb-native-v1:[0-9a-f]{64}", receipt["http_event_receipt_id"]))
    if (not (native or type(status) is int and status == 200) or not all((requested, received, published, attested))
            or not requested <= received <= attested <= cutoff or published > cutoff
            or not all(isinstance(receipt.get(k), str) and SHA256.fullmatch(receipt[k])
                       for k in ("sha256", "manifest_sha256", "http_receipt_sha256"))
            or not all(isinstance(receipt.get(k), str) and receipt[k] for k in ("dataset", "version", "path"))
            or any(type(receipt.get(k)) is not int or receipt[k] <= 0 for k in ("batch_id", "bytes"))):
        return None
    return received


def _revision_clock(receipt):
    """Bind a retained OpenFootball branch observation to the later immutable body request."""
    verified = _time(receipt.get("upstream_revision_verified_at"))
    requested = _time(receipt.get("http_requested_at"))
    received = _time(receipt.get("http_received_at"))
    if (verified and requested and received and verified <= requested <= received
            and received - verified <= MODEL_AGE
            and isinstance(receipt.get("upstream_revision"), str)
            and re.fullmatch(r"[a-f0-9]{40}", receipt["upstream_revision"])
            and isinstance(receipt.get("upstream_head_path"), str) and receipt["upstream_head_path"]
            and isinstance(receipt.get("upstream_head_sha256"), str)
            and SHA256.fullmatch(receipt["upstream_head_sha256"])):
        return verified
    return None


def _at_read(name, source, evaluated, now, kickoff):
    """Freshness may expire between the scheduled sync and the final recommendation check."""
    state = source.get("state")
    if state not in {"fresh", "historical", "unchecked"} or not isinstance(source.get("reasons"), list):
        return {"state": "unchecked", "reasons": ["invalid_source_assessment"]}
    result = dict(source)
    result.pop("valid_until", None)
    clock = _http_clock(source.get("receipt"), evaluated)
    if clock:
        result["age_seconds"] = (now - clock).total_seconds()
        result["freshness"] = "fresh" if now - clock <= MODEL_AGE else "expired"
    if state != "fresh":
        if clock and now - clock > MODEL_AGE and "expired_source_http_receipt" not in source["reasons"]:
            result["reasons"] = [*source["reasons"], "expired_source_http_receipt"]
        return result
    prior = _http_clock(source.get("previous_receipt"), evaluated, openligadb_native_prior=name == "openligadb")
    if (not clock or not prior or prior >= clock or source["reasons"]
            or source.get("identity") != "same_home_away" or source.get("clock") != "exact"
            or _time(source.get("kickoff_utc")) != kickoff or source.get("unplayed") is not True
            or source.get("reschedule") not in {"unchanged", "changed"}):
        result.update(state="unchecked", reasons=["invalid_fresh_calendar_evidence"])
    elif not timedelta() <= now - clock <= MODEL_AGE:
        result.update(state="historical", freshness="expired", reasons=["expired_source_http_receipt"])
    elif now >= kickoff:
        result.update(state="historical", reasons=["kickoff_reached"])
    else:
        expires = min(kickoff, clock + MODEL_AGE)
        if name == "openfootball":
            head = _revision_clock(source["receipt"])
            if not head or not _revision_clock(source["previous_receipt"]):
                return {**result, "state": "unchecked", "reasons": ["missing_current_revision_evidence"]}
            if now - head > MODEL_AGE:
                return {**result, "state": "historical", "reasons": ["current_revision_evidence_expired"]}
            expires = min(expires, head + MODEL_AGE)
        result["valid_until"] = expires.isoformat()
    return result


def bound_snapshot(payload, fixture, now):
    """Return a read-time view of a verified private-cache document, retaining its original digest."""
    if not isinstance(payload, dict) or not isinstance(fixture, dict):
        return None
    try:
        info = fixture.get("info", fixture)
        kickoff = _time(fixture.get("kickoff"))
        evaluated = _time(payload.get("evaluated_at"))
        now = _time(now)
        league = info.get("league")
        if (not now or not evaluated or evaluated > now or not kickoff or evaluated >= kickoff
                or league not in COMPETITIONS or info.get("sport", "football") != "football"
                or payload.get("fixture_id") != fixture.get("id", fixture.get("fixture_id"))
                or not isinstance(payload.get("fixture_id"), str) or not payload["fixture_id"]
                or type(fixture.get("revision")) is not int or type(payload.get("revision")) is not int
                or payload["revision"] != fixture["revision"] or _time(payload.get("kickoff")) != kickoff
                or any(not isinstance(info.get(k), str) or not info[k] or payload.get(k) != info[k]
                       for k in ("league", "home", "away")) or info["home"] == info["away"]
                or payload.get("sha256") != _digest({k: v for k, v in payload.items() if k != "sha256"})):
            return None
        permitted = {"openfootball", "openligadb"} if league == "epl" else {"openfootball"}
        sources = payload["sources"]
        if not isinstance(sources, dict) or set(sources) != permitted:
            return None
        return {**payload, "read_as_of": now.isoformat(), "sources": {
            name: _at_read(name, item, evaluated, now, kickoff) if isinstance(item, dict) else
            {"state": "unchecked", "reasons": ["invalid_source_assessment"]} for name, item in sources.items()}}
    except (AttributeError, KeyError, TypeError, ValueError, OverflowError):
        return None


def _primary_calendar_for_report(connection, now):
    from hashlib import sha256
    from polymarket_alpha_lab.papersim import euro_soccer_store as archive
    from polymarket_alpha_lab.papersim.football_scan.database import CalendarEvents

    key, pause, _, _ = archive.source_state(CalendarEvents(connection), archive._CALENDAR_PAUSE, as_of=now)
    if not pause or _time(pause["failed_utc"]) > now:
        return {"status": "active"}
    return {"status": "paused", "since_utc": pause["failed_utc"], "category": pause["category"],
            "http_status": pause["http_status"], "pause_sha256": sha256(archive.document_bytes(key, pause)).hexdigest()}


def _report_model_inputs(entry, original, seasons, now):
    from polymarket_alpha_lab.papersim.football_scan.prediction_report import archived_football_prediction

    forecast = entry["forecast"]
    basis = forecast.get("basis")
    if basis == "archived_team_model":
        return {"state": "archived_team_model", "basis": basis,
                "reason": "current_team_model_unavailable", "archive_reason": "verified_at_original_cutoff"}
    if basis == "attached_team_model" and forecast.get("probabilities"):
        return {"state": "current_team_model", "basis": basis}
    result = {"state": "current_team_model_unavailable", "basis": basis,
              "reason": forecast.get("team_model_reason") or forecast.get("reason_code") or forecast.get("reason")}
    if forecast.get("archive_reason"):
        result["archive_reason"] = forecast["archive_reason"]
    elif basis == "market_reference" and original and seasons:
        # The ordinary report substitutes the market forecast for a missing team forecast.
        # Recover its archive diagnostic only from this fixture revision and the original local inputs.
        try:
            history = archived_football_prediction(original, as_of=now, seasons=seasons)
        except (KeyError, TypeError, ValueError, ArithmeticError):
            result["archive_reason_code"] = "archive_inputs_unverified"
        else:
            if history.get("reason_code"):
                result["archive_reason_code"] = history["reason_code"]
                result["archive_reason"] = history["reason"]
    return result


def append_calendar_report(connection, report, now):
    entries = [entry for entry in report.get("fixtures", ())
               if entry.get("sport") == "football" and entry.get("league") in COMPETITIONS
               and entry.get("final_result", {}).get("state") not in {"cancelled", "postponed"}
               and (kickoff := _time(entry.get("kickoff"))) is not None and now < kickoff]
    if not entries:
        return report

    idle = connection.info.transaction_status.name == "IDLE"
    with connection.transaction():
        if idle:
            connection.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
        rows = connection.execute("""
            SELECT wanted.id, wanted.revision, snapshot.payload, f.info, f.kickoff
              FROM unnest(%(ids)s::text[], %(revisions)s::integer[]) AS wanted(id, revision)
              LEFT JOIN football_notify.source_cache snapshot ON snapshot.cache_key =
                    'sports/approved-calendar/v1/fixture/' || wanted.id || '/' || wanted.revision::text
              LEFT JOIN football_notify.fixture f ON f.id=wanted.id AND f.revision=wanted.revision
                                                   AND f.last_seen<=%(now)s AND f.fixture_state='scheduled'
            """, {"ids": [e["fixture_id"] for e in entries], "revisions": [e["revision"] for e in entries],
                  "now": now})
        cached = {(row["id"], row["revision"]): row for row in rows}
        primary = _primary_calendar_for_report(connection, now)
        seasons = {}
        if any(e["forecast"].get("basis") == "market_reference" and not e["forecast"].get("archive_reason")
               for e in entries):
            row = connection.execute("SELECT payload->'seasons' AS seasons FROM football_notify.source_cache "
                                     "WHERE cache_key='feed/1'").fetchone()
            seasons = row["seasons"] if row else {}

    supplements = {}
    for entry in entries:
        key = (entry["fixture_id"], entry["revision"])
        row = cached.get(key) or {}
        kickoff = _time(entry["kickoff"])
        fixture = {"id": key[0], "fixture_id": key[0], "revision": key[1], "kickoff": kickoff,
                   "info": {k: entry[k] for k in ("league", "home", "away")}}
        fixture.update(fixture["info"])
        original = row.get("info") or {}
        if row.get("kickoff") != kickoff or any(original.get(k) != entry[k] for k in ("league", "home", "away")):
            original = None
        payload = row.get("payload")
        accepted = None
        if payload is not None:
            try:
                accepted = bound_snapshot(payload, fixture, now)
            except (KeyError, TypeError, ValueError, OverflowError):
                pass
        supplement = {"report_only": True, "primary": primary, "sources": {},
                      "model_inputs": _report_model_inputs(entry, original, seasons, now)}
        if accepted is None:
            supplement["state"] = "unchecked"
            supplement["reason"] = "snapshot_not_received" if payload is None else "snapshot_unverified"
        else:
            sources = accepted["sources"]
            states = {source["state"] for source in sources.values()}
            supplement.update(state=next((s for s in ("fresh", "historical") if s in states), "unchecked"),
                              sources=sources, snapshot_sha256=accepted["sha256"], evaluated_at=accepted["evaluated_at"])
            if (primary["status"] == "paused" and supplement["state"] == "fresh"
                    and supplement["model_inputs"]["state"] != "current_team_model"):
                supplement["assessment"] = "verified_calendar_model_inputs_missing"
        supplements[key] = supplement
    displayed = []
    for entry in report["fixtures"]:
        extra = supplements.get((entry.get("fixture_id"), entry.get("revision")))
        displayed.append(dict(entry, approved_calendar=extra) if extra is not None else entry)
    return {**report, "fixtures": displayed}
