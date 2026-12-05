"""Read published Bundesliga and Eredivisie HTTP follow-ups from their registered calendar lineage."""

import base64
from collections import Counter
from datetime import datetime
from hashlib import sha256
import json
import re

from tools.historical_replay.calendar_snapshot import (
    OPENLIGADB_ELEVEN_PIN, OPENLIGADB_ELEVEN_PUBLISHED_AT, OPENLIGADB_SEASONS,
)
from tools.historical_replay.openfootball_calendar_check import OPENLIGADB, instant
from tools.historical_replay.shared_openfootball_consumer import unique_keys


NATIVE_FIELDS = (
    "attribution", "headers_received_at", "http_status", "license", "method", "public_response_headers",
    "publisher_receipt_id", "publisher_received_at", "receipt_kind", "request_client", "request_headers",
    "request_started_at", "response_body_bytes", "response_headers_sha256", "sha256", "source", "source_family",
    "source_path", "source_published_at", "source_requested_at", "source_url", "state", "upstream_revision",
)
LEAGUES = frozenset(("bun", "ere"))
ATTRIBUTION = "Data from OpenLigaDB (www.openligadb.de), licensed under ODbL 1.0."
ERRORS = (KeyError, IndexError, TypeError, ValueError, RuntimeError, OverflowError)


def _release(row):
    return (row["dataset_id"], row["version"], row["manifest_sha256"], row["batch_id"], instant(row["published_at"]))


def _notice(reader, cutoff, evidence):
    manifest = reader.manifest(*OPENLIGADB, as_of=cutoff)
    member, = [m for m in manifest["files"] if m["path"] == "_provenance/NOTICE.txt"]
    blob = reader.read(manifest, [member], as_of=cutoff)[member["path"]]
    if len(blob) != member["bytes"] or sha256(blob).hexdigest() != member["sha256"] or member["sha256"] != evidence.NOTICE_SHA:
        raise ValueError("invalid_openligadb_source_notice")


def _index(reader, release, cutoff, evidence):
    dataset, version, fingerprint, _, _ = release
    manifest = reader.manifest(dataset, version, fingerprint, as_of=cutoff)
    member, = manifest["files"]
    name = re.fullmatch(r"observations/openligadb/calendar-([0-9]{8}T[0-9]{6})Z\.json", member["path"])
    if (not name or not re.fullmatch(r"delta-[0-9]{8}-[a-f0-9]{12}", version)
            or not evidence.SHA.fullmatch(manifest["producer_manifest_sha256"])
            or member.get("publisher_received_at") is not None or member.get("source_published_at") is not None):
        raise ValueError("invalid_openligadb_followup_member")
    datetime.strptime(name[1], "%Y%m%dT%H%M%S")
    raw = reader.read(manifest, [member], as_of=cutoff)[member["path"]]
    if sha256(raw).hexdigest() != member["sha256"] or len(raw) != member["bytes"]:
        raise ValueError("invalid_openligadb_followup_bytes")
    doc = json.loads(raw, object_pairs_hook=unique_keys)
    expected = {"format": "pm861-source-observation-delta-v1", "event_schema": "pm861-direct-http-event-v1",
                "source_family": "openligadb", "publisher": "polymarket861", "license": "ODbL-1.0",
                "attribution": ATTRIBUTION, "audience": "shared"}
    rights = {"reference_batch_id": 11, "reference_dataset_id": OPENLIGADB[0], "reference_version": OPENLIGADB[1],
              "reference_manifest_sha256": OPENLIGADB[2], "source_license": "ODbL-1.0",
              "source_license_notice_path": "_provenance/NOTICE.txt", "source_license_notice_sha256": evidence.NOTICE_SHA}
    if (any(doc.get(k) != v for k, v in expected.items()) or doc.get("license_basis") != rights
            or not isinstance(doc["events"], list) or type(doc["delta_events"]) is not int
            or not 1 <= len(doc["events"]) <= len(LEAGUES) or len(doc["events"]) != doc["delta_events"]):
        raise ValueError("invalid_openligadb_followup_index")
    return member, doc


def _root_bodies(reader, originals, cutoff):
    rows = reader.request("read", dataset_id=OPENLIGADB_ELEVEN_PIN[0], version=OPENLIGADB_ELEVEN_PIN[1],
                          paths=[receipt["path"] for _, receipt, _ in originals.values()], as_of=cutoff)["entries"]
    values = {}
    path_counts = Counter(row["path"] for row in rows)
    for row in rows:
        try:
            path = row["path"]
            data = base64.b64decode(row["body_b64"], validate=True)
            if path_counts[path] != 1 or sha256(data).hexdigest() != row["sha256"] or len(data) != row["bytes"]:
                continue
            matches = json.loads(data, object_pairs_hook=unique_keys)
            indexed = {g["matchID"]: g for g in matches}
            if len(matches) == len(indexed):
                values[path] = row, indexed
        except ERRORS:
            continue
    return values


def _observation(event, previous, original, body, release, member, parent, evidence):
    anchor, receipt, index = original
    league = anchor.league
    season = OPENLIGADB_SEASONS[league]
    row, matches = body
    source = event["existing_center_member"]
    prior = event["previous_center_readback"]
    root = (*OPENLIGADB_ELEVEN_PIN, 76, instant(OPENLIGADB_ELEVEN_PUBLISHED_AT))
    if (_release(source) != root or _release(prior) != parent or prior["publisher_receipt_id"] != previous["http_event_receipt_id"]
            or any(source[k] != row[k] for k in ("sha256", "bytes", "path", "receipt_id"))
            or any(source[k] != receipt[k] for k in ("sha256", "bytes", "path", "receipt_id"))
            or type(source["bytes"]) is not int or type(event["season_rows"]) is not int or type(event["provider_league_id"]) is not int
            or source["path"] != f"versions/{receipt['sha256']}/{season.source_path}.json"
            or instant(source["center_received_at"]) != instant(row["center_received_at"])
            or instant(source["published_at"]) != instant(row["published_at"])
            or instant(source["publisher_received_at"]) != instant(row["publisher_received_at"])
            or source["source_published_at"] is not None or row["source_published_at"] is not None
            or prior["source_published_at"] is not None or event["source_published_at"] is not None
            or prior["receipt_path"] != previous["http_receipt_path"] or prior["receipt_sha256"] != previous["http_receipt_sha256"]
            or any(instant(prior[p]) != instant(previous[k]) for p, k in (("request_started_at", "http_requested_at"),
                    ("headers_received_at", "http_headers_received_at"), ("publisher_received_at", "http_received_at")))
            or event["supersedes_receipt_id"] != previous["http_event_receipt_id"]
            or instant(event["request_started_at"]) < parent[-1] or event["content_changed_vs_previous_observation"] is not False
            or (event["league"], event["provider_league_id"], event["season"], event["sport"], event["transport"])
                != (league, season.league_id, "2026-27", "football", "HTTPS GET")
            or event["season_rows"] != len(matches) or event["attribution"] != ATTRIBUTION):
        raise ValueError("invalid_followup_source_or_previous_receipt")
    claimed = event["verified_window_fixtures"]
    if not isinstance(claimed, list) or len({g["match_id"] for g in claimed}) != len(claimed):
        raise ValueError("invalid_followup_fixture_list")
    for fixture in claimed:
        game = matches[fixture["match_id"]]
        if ((fixture["home_team_id"], fixture["away_team_id"]) != (game["team1"]["teamId"], game["team2"]["teamId"])
                or instant(fixture["kickoff_utc"]) != instant(game["matchDateTimeUTC"])
                or fixture["match_is_finished"] is not game["matchIsFinished"]):
            raise ValueError("followup_fixture_does_not_match_original")
    native = {k: event[k] for k in NATIVE_FIELDS}
    wire = (json.dumps(native, sort_keys=True, ensure_ascii=False, indent=2, allow_nan=False) + "\n").encode()
    if sha256(wire).hexdigest() != event["native_receipt_document_sha256"]:
        raise ValueError("invalid_followup_native_receipt_bytes")
    proof = evidence._http_receipt(wire, anchor, receipt, release[-1])
    return anchor, {**receipt, **proof, "http_native_receipt_sha256": proof["http_receipt_sha256"],
                    "http_receipt_sha256": member["sha256"], "http_receipt_path": member["path"],
                    "http_evidence_dataset": release[0], "http_evidence_version": release[1],
                    "http_evidence_manifest_sha256": release[2], "http_evidence_batch_id": release[3],
                    "http_evidence_center_published_at": release[4].isoformat()}, index


def extend(reader, catalog, records, cutoff, leagues):
    """Advance each league from published receipts only; a rejected successor cannot advance its chain."""
    from tools.historical_replay import approved_calendar_evidence as evidence

    wanted = LEAGUES.intersection(leagues)
    root = (*OPENLIGADB_ELEVEN_PIN, 76, instant(OPENLIGADB_ELEVEN_PUBLISHED_AT))
    if not wanted or instant(cutoff) < root[-1]:
        return
    candidates = []
    for values in catalog.values():
        for row in values:
            if row.get("dataset_id") != root[0]:
                continue
            release = _release(row)
            if release != root and root[-1] < release[-1] <= instant(cutoff):
                candidates.append(release)
    if not candidates:
        return
    originals = {}
    for league in wanted:
        for anchor, receipt, index in records[("openligadb", league)]:
            if anchor.pin == root[:3] and index is not None and receipt.get("http_event_receipt_id"):
                if league not in originals or instant(receipt["http_received_at"]) > instant(originals[league][1]["http_received_at"]):
                    originals[league] = anchor, receipt, index
    if not originals:
        return
    # The ordinary read supplies the central receipt clock and raw fixture rows as well as the original digest.
    try:
        _notice(reader, cutoff, evidence)
    except ERRORS:
        bodies = {}
    else:
        try:
            bodies = _root_bodies(reader, originals, cutoff)
        except ERRORS:
            bodies = {}
            if len(originals) > 1:
                for league, original in originals.items():
                    try:
                        bodies.update(_root_bodies(reader, {league: original}, cutoff))
                    except ERRORS:
                        continue
    tips = {league: (root, original[1]) for league, original in originals.items()}
    seen = {league: {} for league in originals}
    versions = Counter(r[1] for r in candidates)
    batches = Counter(r[3] for r in candidates)
    for release in sorted(candidates, key=lambda row: (row[-1], row[3])):
        try:
            if (type(release[3]) is not int or release[3] <= 76 or versions[release[1]] != 1 or batches[release[3]] != 1
                    or len(catalog[release[2]]) != 1):
                raise ValueError("ambiguous_followup_release")
            member, doc = _index(reader, release, cutoff, evidence)
            parent = _release(doc["previous_observation_batch"])
            registered = [e for e in doc["events"] if isinstance(e, dict) and isinstance(e.get("league"), str) and e["league"] in LEAGUES]
            counts = Counter(e["league"] for e in registered)
            events = {e["league"]: e for e in registered}
            if len(registered) != len(doc["events"]):
                events.update(dict.fromkeys(originals.keys() - events.keys()))
        except ERRORS:
            events, counts = dict.fromkeys(originals), {}
        for league in originals.keys() & events.keys():
            original = originals[league]
            try:
                if counts.get(league) != 1:
                    raise ValueError("ambiguous_followup_league")
                event = events[league]
                event_id = event["publisher_receipt_id"]
                event_fingerprint = sha256(json.dumps(event, sort_keys=True, allow_nan=False).encode()).hexdigest()
                if seen[league].get(event_id) == (event_fingerprint, parent):
                    continue
                if event_id in seen[league] or tips[league][0] != parent or not parent[-1] < release[-1]:
                    raise ValueError("invalid_followup_lineage")
                added = _observation(event, tips[league][1], original, bodies[original[1]["path"]],
                                     release, member, parent, evidence)
                tips[league] = release, added[1]
                seen[league][event_id] = (event_fingerprint, parent)
            except ERRORS:
                added = (original[0], {"dataset": release[0], "version": release[1], "manifest_sha256": release[2],
                                       "batch_id": release[3], "center_published_at": release[4].isoformat(),
                                       "publisher_received_at": None, "http_received_at": None}, None)
            records[("openligadb", league)].append(added)
