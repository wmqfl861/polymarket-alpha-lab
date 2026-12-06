"""Verify an immutable ready/v1 OpenLigaDB package, using its producer's original bytes."""

from collections.abc import Mapping
from hashlib import sha256
import json
import re

from tools.historical_replay.calendar_snapshot import OPENLIGADB_ELEVEN_PIN, OPENLIGADB_SEASONS
from tools.historical_replay.openfootball_calendar_check import OPENLIGADB, instant
from tools.historical_replay.shared_openfootball_consumer import encoded, unique_keys


AUTHORIZATION_SHA = "ad5183001c48c80376c247ce78b6483e4bfb3e363a016aab0bc1abf76d1474a9"
ATTRIBUTION = "Data from OpenLigaDB (www.openligadb.de), licensed under ODbL 1.0."
RECEIPT_PREFIX = "pm861-http-observation-v1:"
DIGEST = re.compile(r"[0-9a-f]{64}")
RIGHTS = {"attribution": ATTRIBUTION, "license": "ODbL-1.0"}
READY_FIELDS = frozenset("""
    format producer dataset_id version audience task_id authorization_ref producer_manifest_relative_path
    producer_manifest_sha256 producer_manifest_bytes member_count referenced_bytes previous_center_anchor
    rights_basis league source_path source_receipt_id previous_source_receipt_id body
""".split())


def _reject_number(value):
    raise ValueError("invalid_json_number")


def _json(raw):
    if not isinstance(raw, bytes):
        raise ValueError("expected_raw_bytes")
    return json.loads(raw.decode("utf-8"), object_pairs_hook=unique_keys, parse_constant=_reject_number)


def _check_fields(obj, expected):
    for key, value in expected.items():
        actual = obj[key]
        if (type(actual) is not type(value) or actual != value
                or isinstance(value, (dict, list)) and encoded(actual) != encoded(value)):
            raise ValueError(f"ready_field_mismatch:{key}")


def _positive(value):
    if type(value) is not int or value <= 0:
        raise ValueError("invalid_ready_integer")


def _anchor(ref):
    _positive(ref["batch_id"])
    if (not DIGEST.fullmatch(ref["manifest_sha256"])
            or any(not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*", ref[k]) for k in ("dataset_id", "version"))):
        raise ValueError("invalid_ready_center_anchor")
    if "published_at" in ref:
        instant(ref["published_at"])


def route_round(league, path):
    season = OPENLIGADB_SEASONS[league]
    if league != "epl" and path == season.source_path:
        return None
    match = re.fullmatch(re.escape(season.source_path) + r"/([1-9][0-9]?)", path)
    if league != "epl" or not match or int(match[1]) > season.rounds:
        raise ValueError("unregistered_ready_source_path")
    return int(match[1])


def verify_body(raw, league, path):
    """Check the competition, source round, fixture identities and orientation of an original."""
    season = OPENLIGADB_SEASONS[league]
    number = route_round(league, path)
    games = _json(raw)
    if not isinstance(games, list) or not games:
        raise ValueError("empty_ready_season")
    if league in {"bun", "ere"} and len(games) != season.rounds * 9:
        raise ValueError("incomplete_ready_2026_season")
    ids = set()
    for game in games:
        _check_fields(game, {"leagueShortcut": season.shortcut, "leagueId": season.league_id})
        match = game["matchID"]
        home, away = game["team1"]["teamId"], game["team2"]["teamId"]
        for identifier in (match, home, away):
            _positive(identifier)
        if (match in ids or home == away or str(game["leagueSeason"]) != str(season.year)
                or type(game["matchIsFinished"]) is not bool):
            raise ValueError("invalid_ready_fixture")
        instant(game["matchDateTimeUTC"])
        if number is not None:
            _check_fields(game["group"], {"groupOrderID": number})
        ids.add(match)
    return games


def _event(event, ready, body):
    from tools.historical_replay.approved_calendar_evidence import _http_event_id

    route, league = ready["source_path"], ready["league"]
    previous = ready["previous_source_receipt_id"]
    source_id = ready["source_receipt_id"]
    _check_fields(event, {**RIGHTS, "sport": "football", "league": league, "source_family": "openligadb",
                          "receipt_kind": "producer_direct_http_capture", "method": "GET", "http_status": 200,
                          "source_url": "https://api.openligadb.de/" + route, "source_path": route,
                          "sha256": body["sha256"], "response_body_bytes": body["bytes"], "body": body,
                          "publisher_receipt_id": source_id, "supersedes_receipt_id": previous,
                          "upstream_revision": None})
    if (source_id != _http_event_id(event) or event["state"] not in {"ok", "complete"}
            or "final_url_matches_request" in event and event["final_url_matches_request"] is not True):
        raise ValueError("invalid_ready_http_identity")
    if league == "epl":
        _check_fields(event, {"state": "complete", "final_url_matches_request": True})
        if "public_headers_sha256" not in event:
            raise ValueError("missing_ready_epl_headers_digest")
    requested, headers, received = (instant(event[k]) for k in ("request_started_at", "headers_received_at",
                                                               "publisher_received_at"))
    if (instant(event["source_requested_at"]) != requested or not requested <= headers <= received
            or event["source_published_at"] is not None and instant(event["source_published_at"]) > received):
        raise ValueError("invalid_ready_http_clock")
    prior = event["previous_observation"]
    _check_fields(prior, {"source_path": route, "previous_center_anchor": ready["previous_center_anchor"],
                          "publisher_receipt_id": previous})
    if previous is None:
        if prior.get("publisher_received_at") is not None:
            raise ValueError("unexpected_ready_previous_clock")
    elif (not re.fullmatch(r"pm861-(?:http-observation|openligadb-native)-v1:[0-9a-f]{64}", previous) or previous == source_id
          or instant(prior["publisher_received_at"]) > requested):
        raise ValueError("invalid_ready_previous_observation")
    public = event["public_response_headers"]
    if not isinstance(public, list) or any(not isinstance(pair, list) or len(pair) != 2
            or not all(isinstance(x, str) for x in pair) or not pair[0] for pair in public):
        raise ValueError("invalid_ready_response_headers")
    # The retained public subset and the original full headers have different digests.
    if "public_headers_sha256" in event:
        _check_fields(event, {"public_headers_sha256": sha256(encoded(public)).hexdigest()})
    if "response_headers_sha256" in event:
        if not DIGEST.fullmatch(event["response_headers_sha256"]):
            raise ValueError("invalid_ready_response_digest")
    elif "public_headers_sha256" not in event:
        raise ValueError("missing_ready_response_digest")


def _validate(marker_raw, manifest_raw, members):
    from tools.historical_replay.approved_calendar_evidence import DIRECT_DATASET, NOTICE_SHA

    ready, manifest = _json(marker_raw), _json(manifest_raw)
    if not isinstance(ready, dict) or ready.keys() != READY_FIELDS or not isinstance(members, Mapping):
        raise ValueError("invalid_ready_marker")
    league, route, body = ready["league"], ready["source_path"], ready["body"]
    route_round(league, route)
    manifest_sha = sha256(manifest_raw).hexdigest()
    notice = dict(zip(("dataset_id", "version", "manifest_sha256"), OPENLIGADB),
                  batch_id=11, path="_provenance/NOTICE.txt", sha256=NOTICE_SHA)
    source_id = ready["source_receipt_id"]
    if not re.fullmatch(RECEIPT_PREFIX + r"[0-9a-f]{64}", source_id):
        raise ValueError("invalid_ready_source_id")
    suffix = source_id.removeprefix(RECEIPT_PREFIX)
    dataset = DIRECT_DATASET if league == "epl" else OPENLIGADB_ELEVEN_PIN[0]
    _check_fields(ready, {"format": "shared-sports-ready-v1", "producer": "polymarket861", "audience": "shared",
                          "dataset_id": dataset, "authorization_ref": AUTHORIZATION_SHA, "rights_basis": notice,
                          "task_id": f"openligadb-{league}-{suffix}", "producer_manifest_sha256": manifest_sha,
                          "producer_manifest_relative_path": f"packages/v1/{manifest_sha}/history-manifest.json",
                          "producer_manifest_bytes": len(manifest_raw)})
    if not re.fullmatch(r"delta-[0-9]{8}-[0-9a-f]{12}", ready["version"]):
        raise ValueError("invalid_ready_version")
    _anchor(ready["previous_center_anchor"])
    _positive(body["bytes"])
    if not DIGEST.fullmatch(body["sha256"]) or body["path"] != f"versions/{body['sha256']}/{route}.json":
        raise ValueError("invalid_ready_body_reference")
    mode = body["mode"]
    if mode == "existing_center_member":
        _anchor(body)
    elif mode != "new_body" or set(body).intersection({"dataset_id", "version", "batch_id", "manifest_sha256", "published_at"}):
        raise ValueError("invalid_ready_body_mode")
    uploads = int(mode == "new_body")
    _check_fields(manifest, {"format": "pm-shared-history-manifest-v2", "publisher_project": ready["producer"],
                             "task": ready["task_id"], "audience": ready["audience"], "authorization_ref": AUTHORIZATION_SHA,
                             "recommended_dataset_id": dataset, "recommended_version": ready["version"],
                             "previous_observation_batch": ready["previous_center_anchor"], "source_body_uploads": uploads,
                             "rights": {**RIGHTS, "notice_center_anchor": notice}})
    index_path = f"observations/openligadb/{league}/{suffix}.json"
    expected = {index_path, body["path"]} if uploads else {index_path}
    items = manifest["items"]
    if (not isinstance(items, list) or len(items) != len(expected) or set(members) != expected
            or {item["source_path"] for item in items} != expected):
        raise ValueError("invalid_ready_member_set")
    by_path = {item["source_path"]: item for item in items}
    for path, item in by_path.items():
        raw = members[path]
        if not isinstance(raw, bytes) or not raw:
            raise ValueError("missing_ready_member_bytes")
        digest = sha256(raw).hexdigest()
        _check_fields(item, {**RIGHTS, "media_type": "application/json", "league": league, "season": "2026-27",
                             "sha256": digest, "bytes": len(raw), "body_path": f"bodies/{digest}.bin",
                             "upstream_revision": None})
    _check_fields(ready, {"member_count": len(expected), "referenced_bytes": sum(map(len, members.values()))})
    _check_fields(by_path[index_path], {"source_family": "pm861-openligadb-http-observation-index", "record_count": 1,
                                        "source_published_at": None, "publisher_received_at": None, "publisher_receipt_id": None})
    doc = _json(members[index_path])
    _check_fields(doc, {**RIGHTS, "format": "pm861-source-observation-delta-v1", "event_schema": "pm861-direct-http-event-v1",
                        "audience": "shared", "source_family": "openligadb", "publisher": "polymarket861",
                        "delta_events": 1, "license_basis": notice})
    if not isinstance(doc["events"], list) or len(doc["events"]) != 1:
        raise ValueError("invalid_ready_event_count")
    event, = doc["events"]
    _event(event, ready, body)
    if uploads:
        if event.get("existing_center_member") is not None:
            raise ValueError("ambiguous_ready_body_mode")
        _check_fields(by_path[body["path"]], {"source_family": "openligadb", "upstream_source_path": route,
                      "sha256": body["sha256"], "bytes": body["bytes"], "publisher_receipt_id": source_id,
                      "publisher_received_at": event["publisher_received_at"], "source_published_at": event["source_published_at"],
                      "supersedes_receipt_id": ready["previous_source_receipt_id"]})
        verify_body(members[body["path"]], league, route)
    else:
        _check_fields(event, {"existing_center_member": {k: v for k, v in body.items() if k != "mode"}})
    return ready


def validate_package(marker_raw, manifest_raw, members):
    """Return the verified ready marker. Members map manifest item source paths to immutable bytes."""
    try:
        return _validate(marker_raw, manifest_raw, members)
    except (KeyError, TypeError, IndexError, AttributeError, OverflowError, RecursionError) as exc:
        raise ValueError("invalid_ready_package") from exc
