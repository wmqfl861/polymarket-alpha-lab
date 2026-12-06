"""Bind a derived calendar receipt to one market fixture and its original observation clock."""

import re
from dataclasses import dataclass
from datetime import timedelta

from polymarket_alpha_lab.papersim.euro_soccer_sources import LEAGUES as EUROPEAN_STUDIES
from polymarket_alpha_lab.papersim.fixture_predictions import _digest, _time
from polymarket_alpha_lab.papersim.football_admission.calendar import COMPETITIONS, MODEL_AGE


PREFIX = "sports/approved-calendar/v1/"
SHA256 = re.compile(r"[0-9a-f]{64}")
SOURCE_POLICY = "verified-calendar-competitions/v2"
NO_SOURCE = "no_verified_calendar_source"
OPENFOOTBALL_LEAGUES = frozenset(("epl", "lal", "sea", "bun", "fl1", "elc", "ere"))
CALENDAR_LEAGUES = OPENFOOTBALL_LEAGUES | frozenset(EUROPEAN_STUDIES)


@dataclass(frozen=True)
class OpenLigaSeason:
    shortcut: str
    league_id: int
    year: int
    rounds: int

    @property
    def source_path(self):
        return f"getmatchdata/{self.shortcut.lower()}/{self.year}"


OPENLIGADB_SEASONS = {
    "epl": OpenLigaSeason("pl", 5996, 2026, 38),
    "bun": OpenLigaSeason("bl1", 4937, 2026, 34),
    "ere": OpenLigaSeason("ERE", 6027, 2026, 34),
}
OPENLIGADB_LEAGUES = frozenset(OPENLIGADB_SEASONS)
OPENLIGADB_ELEVEN_PIN = ("peer-openligadb-eleven-calendar", "delta-20261205-b8b90b3d0918",
                        "d44fcb260a6d3436bad17d0bb61b17b0fb961ee7539d62bf88e409783ba9aa91")
OPENLIGADB_ELEVEN_PUBLISHED_AT = "2026-12-05T13:04:33.458615Z"
# Earlier receipts have no source policy marker. Their exact provider sets are frozen.
LEGACY_OPENLIGADB_LEAGUES = frozenset(("epl",))


def calendar_sources(league):
    """Return providers with verified originals for this competition in this release."""
    providers = ("openfootball",) if league in OPENFOOTBALL_LEAGUES else ()
    return (*providers, "openligadb") if league in OPENLIGADB_LEAGUES else providers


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


def _openliga_competition(receipt, league):
    season = OPENLIGADB_SEASONS[league]
    expected = {"league": league, "league_id": season.league_id, "shortcut": season.shortcut, "season": season.year}
    if "source_competition" in receipt or league not in LEGACY_OPENLIGADB_LEAGUES:
        competition = receipt.get("source_competition")
        if (competition != expected or type(competition["league_id"]) is not int
                or type(competition["season"]) is not int):
            return False
    source_url = receipt.get("source_url")
    if "source_url" not in receipt and league in LEGACY_OPENLIGADB_LEAGUES:
        return True
    if not isinstance(source_url, str):
        return False
    base = re.escape("https://api.openligadb.de/" + season.source_path)
    match = re.fullmatch(base + r"(?:/([1-9][0-9]?))?/?", source_url)
    if match is None or match[1] is not None and int(match[1]) > season.rounds:
        return False
    if league in LEGACY_OPENLIGADB_LEAGUES:
        return True
    source_path = season.source_path + ("/" + match[1] if match[1] else "")
    pin = receipt["dataset"], receipt["version"], receipt["manifest_sha256"]
    if pin[0] != OPENLIGADB_ELEVEN_PIN[0] or receipt["path"] != f"versions/{receipt['sha256']}/{source_path}.json":
        return False
    # New releases from this publisher are verified against their own original manifest by the writer.
    if pin[1] == OPENLIGADB_ELEVEN_PIN[1] or pin[2] == OPENLIGADB_ELEVEN_PIN[2] or receipt["batch_id"] == 76:
        return (pin == OPENLIGADB_ELEVEN_PIN and receipt["batch_id"] == 76
                and _time(receipt["center_published_at"]) == _time(OPENLIGADB_ELEVEN_PUBLISHED_AT))
    return True


def _at_read(name, source, evaluated, now, kickoff, *, league):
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
    prior = _http_clock(source.get("previous_receipt"), evaluated,
                        openligadb_native_prior=name == "openligadb" and league in LEGACY_OPENLIGADB_LEAGUES)
    if (not clock or not prior or prior >= clock or source["reasons"]
            or source.get("identity") != "same_home_away" or source.get("clock") != "exact"
            or _time(source.get("kickoff_utc")) != kickoff or source.get("unplayed") is not True
            or source.get("reschedule") not in {"unchanged", "changed"}):
        result.update(state="unchecked", reasons=["invalid_fresh_calendar_evidence"])
    elif name == "openligadb" and not all(_openliga_competition(source[key], league) for key in ("receipt", "previous_receipt")):
        result.update(state="unchecked", reasons=["source_competition_unverified"])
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
                or league not in CALENDAR_LEAGUES or info.get("sport", "football") != "football"
                or payload.get("fixture_id") != fixture.get("id", fixture.get("fixture_id"))
                or not isinstance(payload.get("fixture_id"), str) or not payload["fixture_id"]
                or type(fixture.get("revision")) is not int or type(payload.get("revision")) is not int
                or payload["revision"] != fixture["revision"] or _time(payload.get("kickoff")) != kickoff
                or any(not isinstance(info.get(k), str) or not info[k] or payload.get(k) != info[k]
                       for k in ("league", "home", "away")) or info["home"] == info["away"]
                or payload.get("sha256") != _digest({k: v for k, v in payload.items() if k != "sha256"})):
            return None
        if "source_policy" not in payload and league in OPENFOOTBALL_LEAGUES:
            permitted = {"openfootball", "openligadb"} if league in LEGACY_OPENLIGADB_LEAGUES else {"openfootball"}
        elif payload.get("source_policy") == SOURCE_POLICY:
            permitted = set(calendar_sources(league))
        else:
            return None
        sources = payload["sources"]
        if (not isinstance(sources, dict) or set(sources) != permitted
                or not permitted and payload.get("reason") != NO_SOURCE):
            return None
        return {**payload, "read_as_of": now.isoformat(), "sources": {
            name: _at_read(name, item, evaluated, now, kickoff, league=league) if isinstance(item, dict) else
            {"state": "unchecked", "reasons": ["invalid_source_assessment"]} for name, item in sources.items()}}
    except (AttributeError, KeyError, TypeError, ValueError, OverflowError):
        return None


def calendar_summary(payload, fixture, now):
    """Describe exactly what the registered market fixture can establish at this cutoff."""
    result = {"report_only": True, "state": "unchecked", "sources": {}}
    if payload is None:
        league = fixture.get("info", fixture).get("league")
        if league in CALENDAR_LEAGUES and not calendar_sources(league):
            return {**result, "reason": NO_SOURCE, "snapshot_state": "not_received"}
        return {**result, "reason": "snapshot_not_received"}
    view = bound_snapshot(payload, fixture, now)
    if view is None:
        return {**result, "reason": "snapshot_unverified"}
    states = {item["state"] for item in view["sources"].values()}
    result.update(state=next((s for s in ("fresh", "historical") if s in states), "unchecked"),
                  sources=view["sources"], snapshot_sha256=view["sha256"], evaluated_at=view["evaluated_at"])
    if not view["sources"]:
        result["reason"] = view["reason"]
    return result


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
    if basis in {"attached_team_model", "verified_domestic_team_model"} and forecast.get("probabilities"):
        return {"state": "current_team_model", "basis": basis}
    if basis == "epl_score_research" and forecast.get("probabilities") and forecast.get("report_only") is True:
        return {"state": "score_only_research", "basis": basis, "amount_cny": 0,
                "current_team_model": "unavailable", "report_only": True}
    if basis == "archived_european_research_baseline" and forecast.get("probabilities"):
        return {"state": "archived_research_model", "basis": basis, "report_only": True}
    result = {"state": "current_team_model_unavailable", "basis": basis,
              "reason": forecast.get("team_model_reason") or forecast.get("reason_code") or forecast.get("reason")}
    if forecast.get("archive_reason"):
        result["archive_reason"] = forecast["archive_reason"]
    elif basis == "market_reference" and original and seasons and entry["league"] not in EUROPEAN_STUDIES:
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
               if entry.get("sport") == "football" and entry.get("league") in CALENDAR_LEAGUES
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
        primary = _primary_calendar_for_report(connection, now) if any(e["league"] in COMPETITIONS for e in entries) else {}
        seasons = {}
        if any(e["league"] in COMPETITIONS and e["forecast"].get("basis") == "market_reference" and not e["forecast"].get("archive_reason")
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
        supplement = calendar_summary(row.get("payload"), fixture, now)
        if entry["league"] in EUROPEAN_STUDIES:
            research = entry.get("european_research") or {}
            calendar = research.get("calendar_source") or {"status": "unavailable", "reason": "european_calendar_status_unavailable"}
        else:
            calendar = primary
        supplement.update(primary=calendar, model_inputs=_report_model_inputs(entry, original, seasons, now))
        if (entry["league"] in COMPETITIONS and calendar["status"] == "paused" and supplement["state"] == "fresh"
                and supplement["model_inputs"]["state"] != "current_team_model"):
            supplement["assessment"] = "verified_calendar_model_inputs_missing"
        supplements[key] = supplement
    displayed = []
    for entry in report["fixtures"]:
        extra = supplements.get((entry.get("fixture_id"), entry.get("revision")))
        displayed.append(dict(entry, approved_calendar=extra) if extra is not None else entry)
    return {**report, "fixtures": displayed}
