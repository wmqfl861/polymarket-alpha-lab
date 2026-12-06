"""Read published OpenLigaDB follow-ups and verify each registered route's HTTP lineage."""

import base64
from collections import Counter
from datetime import datetime
from hashlib import sha256
import json
import re

from tools.historical_replay import calendar_ready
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
ATTRIBUTION = calendar_ready.ATTRIBUTION
ERRORS = (KeyError, IndexError, AttributeError, TypeError, ValueError, RuntimeError, OverflowError)


def _release(row):
    return (row["dataset_id"], row["version"], row["manifest_sha256"], row["batch_id"], instant(row["published_at"]))


def _notice(reader, cutoff, evidence):
    manifest = reader.manifest(*OPENLIGADB, as_of=cutoff)
    member, = [m for m in manifest["files"] if m["path"] == "_provenance/NOTICE.txt"]
    blob = reader.read(manifest, [member], as_of=cutoff)[member["path"]]
    if len(blob) != member["bytes"] or sha256(blob).hexdigest() != member["sha256"] or member["sha256"] != evidence.NOTICE_SHA:
        raise ValueError("invalid_openligadb_source_notice")


def _index(reader, manifest, release, cutoff, evidence):
    version = release[1]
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


def is_ready_release(manifest):
    """Recognize the new center envelope, including one missing a required control field."""
    return (any(k in manifest for k in ("producer_ready_b64", "producer_ready_sha256"))
            or any(re.match(r"observations/openligadb/(?:epl|bun|ere)/", m.get("path", ""))
                   for m in manifest["files"]))


def _center_package(reader, manifest, cutoff):
    controls = {}
    for name in ("producer_ready", "producer_manifest"):
        raw = base64.b64decode(manifest[name + "_b64"], validate=True)
        if sha256(raw).hexdigest() != manifest[name + "_sha256"]:
            raise ValueError("invalid_calendar_center_control_bytes")
        controls[name] = raw
    files = {m["path"]: m for m in manifest["files"]}
    if len(files) != len(manifest["files"]):
        raise ValueError("duplicate_ready_center_member")
    members = reader.read(manifest, files.values(), as_of=cutoff)
    if set(files) != set(members):
        raise ValueError("missing_ready_center_member")
    ready = calendar_ready.validate_package(controls["producer_ready"], controls["producer_manifest"], members)
    if ((manifest["format"], manifest["dataset_id"], manifest["version"]) !=
            ("shared-history-v1", ready["dataset_id"], ready["version"])):
        raise ValueError("wrong_ready_center_publication")
    items = json.loads(controls["producer_manifest"], object_pairs_hook=unique_keys)["items"]
    for item in items:
        entry = files[item["source_path"]]
        if (type(entry["bytes"]) is not int
                or any(item[k] != entry[k] for k in ("bytes", "sha256", "source_published_at", "publisher_received_at"))
                or item["publisher_receipt_id"] is not None and entry["receipt_id"] != item["publisher_receipt_id"]):
            raise ValueError("ready_center_item_mismatch")
    index_path, = [p for p in files if p.startswith("observations/")]
    event, = json.loads(members[index_path], object_pairs_hook=unique_keys)["events"]
    return ready, files[index_path], event, members


def _listed(catalog, ref):
    row, = catalog.get(ref["manifest_sha256"], ())
    if (row["publisher"] != "polymarket861" or row["audience"] != "shared" or type(row["batch_id"]) is not int
            or any(ref[k] != row[k] for k in ("dataset_id", "version", "manifest_sha256", "batch_id"))
            or "published_at" in ref and instant(row["published_at"]) != instant(ref["published_at"])):
        raise ValueError("unverified_ready_center_anchor")
    return row


def _predecessor(ready, event, series, number, release):
    prior = []
    for anchor, receipt, index in series:
        if index is None or anchor.round_number != number or not receipt.get("http_event_receipt_id"):
            continue
        published = instant(receipt.get("http_evidence_center_published_at") or receipt["center_published_at"])
        if published >= release[-1]:
            continue
        prior.append(receipt)
    if not prior:
        if ready["league"] != "epl" or ready["previous_source_receipt_id"] is not None:
            raise ValueError("missing_ready_predecessor")
        return
    latest = max(instant(r["http_received_at"]) for r in prior)
    tips = {r["http_event_receipt_id"] for r in prior if instant(r["http_received_at"]) == latest}
    seen = {r["http_event_receipt_id"] for r in prior}
    if (tips != {ready["previous_source_receipt_id"]} or event["publisher_receipt_id"] in seen
            or latest != instant(event["previous_observation"]["publisher_received_at"])
            or latest > instant(event["request_started_at"]) or latest >= instant(event["publisher_received_at"])):
        raise ValueError("stale_or_conflicting_ready_predecessor")


def _ready_observation(reader, catalog, manifest, listing, records, cutoff, wanted, evidence):
    ready, index_member, event, members = _center_package(reader, manifest, cutoff)
    league = ready["league"]
    if league not in wanted:
        return
    release = _release(_listed(catalog, listing))
    if release[:2] != (ready["dataset_id"], ready["version"]):
        raise ValueError("unbound_ready_center_listing")
    notice = _listed(catalog, ready["rights_basis"])
    parent = _listed(catalog, ready["previous_center_anchor"])
    if (parent["batch_id"] >= release[3] or instant(parent["published_at"]) > release[-1]
            or instant(notice["published_at"]) > release[-1] or instant(event["publisher_received_at"]) > release[-1]
            or release[-1] > instant(cutoff)):
        raise ValueError("invalid_ready_publication_order")
    number = calendar_ready.route_round(league, ready["source_path"])
    series = records[("openligadb", league)]
    _predecessor(ready, event, series, number, release)
    body = ready["body"]
    if body["mode"] == "existing_center_member":
        original = _listed(catalog, body)
        allowed = {OPENLIGADB[0], evidence.DIRECT_DATASET} if league == "epl" else {OPENLIGADB_ELEVEN_PIN[0]}
        if (original["dataset_id"] not in allowed or original["batch_id"] >= release[3]
                or instant(original["published_at"]) > release[-1]):
            raise ValueError("unregistered_ready_body_release")
        ordinary = reader.manifest(*_release(original)[:3], as_of=cutoff)
        entry, = [m for m in ordinary["files"] if m["path"] == body["path"]]
        raw = reader.read(ordinary, [entry], as_of=cutoff)[body["path"]]
        calendar_ready.verify_body(raw, league, ready["source_path"])
    else:
        original = listing
        entry, = [m for m in manifest["files"] if m["path"] == body["path"]]
        raw = members[entry["path"]]
    if (type(entry["bytes"]) is not int or body["bytes"] != entry["bytes"] or len(raw) != body["bytes"]
            or body["sha256"] != entry["sha256"] or sha256(raw).hexdigest() != body["sha256"]
            or not isinstance(entry["receipt_id"], str) or not entry["receipt_id"]):
        raise ValueError("unbound_ready_calendar_original")
    for key in ("publisher_received_at", "source_published_at"):
        if entry[key] is not None and instant(entry[key]) > instant(original["published_at"]):
            raise ValueError("ready_original_clock_after_publication")
    if (entry["source_published_at"] is not None and entry["publisher_received_at"] is not None
            and instant(entry["source_published_at"]) > instant(entry["publisher_received_at"])):
        raise ValueError("ready_original_clock_order")
    pin = _release(original)
    anchor = evidence.Anchor("openligadb", league, *pin[:3], entry["path"], original["published_at"],
                             round_number=number, batch_id=pin[3])
    index = evidence._records(raw, anchor)
    season = OPENLIGADB_SEASONS[league]
    receipt = {k: entry[k] for k in ("path", "sha256", "bytes", "receipt_id", "publisher_received_at", "source_published_at")}
    receipt.update(dataset=pin[0], version=pin[1], manifest_sha256=pin[2], batch_id=pin[3],
                   center_published_at=pin[-1].isoformat(), source_url=event["source_url"], source_license=event["license"],
                   source_competition={"league": league, "league_id": season.league_id, "shortcut": season.shortcut,
                                       "season": season.year}, http_status=event["http_status"],
                   http_requested_at=instant(event["request_started_at"]).isoformat(),
                   http_headers_received_at=instant(event["headers_received_at"]).isoformat(),
                   http_received_at=instant(event["publisher_received_at"]).isoformat(),
                   http_event_receipt_id=event["publisher_receipt_id"], http_receipt_sha256=index_member["sha256"],
                   http_receipt_path=index_member["path"], http_evidence_dataset=release[0], http_evidence_version=release[1],
                   http_evidence_manifest_sha256=release[2], http_evidence_batch_id=release[3],
                   http_evidence_center_published_at=release[-1].isoformat(),
                   http_evidence_producer_manifest_sha256=ready["producer_manifest_sha256"],
                   http_evidence_producer_ready_sha256=manifest["producer_ready_sha256"])
    series.append((anchor, receipt, index))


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

    wanted = OPENLIGADB_SEASONS.keys() & leagues
    root = (*OPENLIGADB_ELEVEN_PIN, 76, instant(OPENLIGADB_ELEVEN_PUBLISHED_AT))
    if not wanted or instant(cutoff) < root[-1]:
        return
    candidates = []
    for values in catalog.values():
        for row in values:
            if (row.get("dataset_id") != root[0] or not (wanted & LEAGUES)) and (
                    row.get("dataset_id") != evidence.DIRECT_DATASET or "epl" not in wanted):
                continue
            release = _release(row)
            if release != root and root[-1] < release[-1] <= instant(cutoff):
                candidates.append((release, row))
    if not candidates:
        return
    originals = {}
    for league in wanted & LEAGUES:
        for anchor, receipt, index in records[("openligadb", league)]:
            if anchor.pin == root[:3] and index is not None and receipt.get("http_event_receipt_id"):
                if league not in originals or instant(receipt["http_received_at"]) > instant(originals[league][1]["http_received_at"]):
                    originals[league] = anchor, receipt, index
    # The ordinary read supplies the central receipt clock and raw fixture rows as well as the original digest.
    notice_valid = False
    bodies = {}
    try:
        _notice(reader, cutoff, evidence)
    except ERRORS:
        pass
    else:
        notice_valid = True
    if notice_valid and originals:
        try:
            bodies = _root_bodies(reader, originals, cutoff)
        except ERRORS:
            if len(originals) > 1:
                for league, original in originals.items():
                    try:
                        bodies.update(_root_bodies(reader, {league: original}, cutoff))
                    except ERRORS:
                        continue
    tips = {league: (root, original[1]) for league, original in originals.items()}
    seen = {league: {} for league in originals}
    versions = Counter(r[:2] for r, _ in candidates)
    batches = Counter(r[3] for r, _ in candidates)
    for release, listing in sorted(candidates, key=lambda item: (item[0][-1], item[0][3])):
        try:
            manifest = reader.manifest(*release[:3], as_of=cutoff)
            ready = is_ready_release(manifest)
        except ERRORS:
            manifest, ready = None, False
        unique = (type(release[3]) is int and release[3] > 76 and versions[release[:2]] == 1
                  and batches[release[3]] == 1 and len(catalog[release[2]]) == 1)
        if ready:
            if unique and notice_valid:
                try:
                    _ready_observation(reader, catalog, manifest, listing, records, cutoff, wanted, evidence)
                except ERRORS:
                    # A rejected package leaves the last verified same-route HTTP observation in force.
                    pass
            continue
        if release[0] != root[0] or not originals:
            continue
        try:
            if not unique:
                raise ValueError("ambiguous_followup_release")
            member, doc = _index(reader, manifest, release, cutoff, evidence)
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
