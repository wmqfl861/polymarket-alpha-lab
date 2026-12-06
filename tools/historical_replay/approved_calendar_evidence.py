"""Read approved football calendar evidence for each registered fixture at a decision cutoff."""

import argparse
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import datetime, timedelta
from hashlib import sha256
import json
from pathlib import Path
import re
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

from polymarket_alpha_lab.papersim.football_admission.calendar import MODEL_AGE
from tools.historical_replay import openligadb_followups
from tools.historical_replay.calendar_snapshot import (
    CALENDAR_LEAGUES, NO_SOURCE, OPENLIGADB_ELEVEN_PIN, OPENLIGADB_ELEVEN_PUBLISHED_AT, OPENLIGADB_LEAGUES,
    OPENLIGADB_SEASONS, calendar_sources,
)
from tools.historical_replay.openfootball_calendar_check import (
    EPL_UTC_PATH, LEAGUES, OPENFOOTBALL, OPENLIGADB, calendar_rows, check_fixture, club_name, instant,
)
from tools.historical_replay.shared_history_reader import HistoryReader
from tools.historical_replay.shared_openfootball_consumer import unique_keys


SHA = re.compile(r"[0-9a-f]{64}")
_OPENLIGADB_MARKET_TEAM_NAMES = {
    ("bun", 83262): {"Borussia Dortmund": "BV Borussia 09 Dortmund"},
    ("ere", 89317): {"Excelsior Rotterdam": "SBV Excelsior"},
}
BASE_PUBLICATIONS = {
    1: "2026-12-01T23:55:28.624857Z",
    9: "2026-12-02T00:06:39.270187Z",
    11: "2026-12-02T00:08:18.688464Z",
    76: OPENLIGADB_ELEVEN_PUBLISHED_AT,
}


@dataclass(frozen=True)
class Anchor:
    source: str
    league: str
    dataset: str
    version: str
    manifest_sha256: str
    path: str
    center_published_at: str
    http_receipt_path: str | None = None
    round_number: int | None = None
    batch_id: int | None = None

    def __post_init__(self):
        if (self.source not in calendar_sources(self.league)
                or not SHA.fullmatch(self.manifest_sha256) or not self.dataset or not self.version
                or not self.path or self.http_receipt_path == self.path
                or (self.batch_id is not None and (type(self.batch_id) is not int or self.batch_id <= 0))
                or (self.round_number is not None and (self.source != "openligadb"
                    or type(self.round_number) is not int
                    or not 1 <= self.round_number <= OPENLIGADB_SEASONS[self.league].rounds))):
            raise ValueError("unregistered_calendar_anchor")
        instant(self.center_published_at)

    @property
    def pin(self):
        return self.dataset, self.version, self.manifest_sha256


BASE = tuple(
    Anchor("openfootball", league, *pin, path, BASE_PUBLICATIONS[9 if league in ("elc", "ere") else 1])
    for league, (_, pin, path) in LEAGUES.items()
) + (Anchor("openligadb", "epl", *OPENLIGADB, EPL_UTC_PATH, BASE_PUBLICATIONS[11]),) + tuple(
    Anchor("openligadb", "epl", *OPENLIGADB, f"versions/{digest}/getmatchdata/pl/2026/14.json",
           BASE_PUBLICATIONS[11], round_number=14) for digest in (
        "b399fdeda69c03247944437f90dbe6407db03cb381d494230aebe8e8facca038",
        "f784231547ad20275cddfb2c37d2aeb0f115484a4533260208d2595041b43fa6",
    ))
OPENLIGADB_ELEVEN_ANCHORS = tuple(
    Anchor("openligadb", league, *OPENLIGADB_ELEVEN_PIN,
           f"versions/{body}/{OPENLIGADB_SEASONS[league].source_path}.json", BASE_PUBLICATIONS[76],
           http_receipt_path=f"receipts/{receipt_name}/{receipt}.json", batch_id=76)
    for league, receipt_name, body, receipt in (
        ("bun", "bun-20261203", "575235cc723f236fcd76674cad337084da7651fff8cc2728b0a101d4a851b7a5",
         "0b959053c7156086414ec820d6f340e7bfdace66d7cbb034e7b0ce47bbee68de"),
        ("bun", "season-bun", "20e1e09366f7ca6d5474ba96c04137c3489b6ec7da126e854c217cc99e5c91e0",
         "ca9036595a814fcfd43f3fce86fca7e9d537c3a484488f85252a1a1f42fc3d9d"),
        ("ere", "ere-20261203", "329f8ad7016fbdc38ebd3f8805de69048266f3c33a3d36dc50cc538b22eb1b6d",
         "be0e58985c34f0d8296cf57144b7d70bd6798be7cc7c3ca834be9a0ccfc1d351"),
        ("ere", "season-ere", "4802adf25979cc2134958d04b8c27a3abf7cc0a46610adad8af4fc2dc028aa6a",
         "bb19058bbd9e6b03ba9e4b669def7643e8506084780275bf72b1ab48afd324b1"),
    )
)

# The two independent source fetches in this release bind to the pre-existing round original.
DELTA_PIN = ("peer-football-source-receipts-s2", "source-778449c9b1e1b7159e00",
             "bc77ac2b9f08229691e2ad535a2f3558ef6be03a22564054ca527e34354cc1c6")
DELTA_PATH = "observations/openligadb/delta-through-20261202T145000Z.json"
DELTA_SHA = "cb0ec29a402159f247d9af9b89dee0e1c564761b3df8bece26588e53cbc7c911"
DELTA_TIME = "2026-12-02T15:31:23.206919Z"
DIRECT_DATASET = "peer-calendar-refresh-source-receipts"
DIRECT_FIRST = {"dataset_id": DIRECT_DATASET, "version": "delta-20261205-e9438b75eba1",
                "manifest_sha256": "e33fa8f1c97d7ef096ba8cdba189272412496bba0957453de34649167def1639",
                "batch_id": 73, "published_at": "2026-12-05T10:21:37.694045Z"}
DIRECT_SECOND = {"dataset_id": DIRECT_DATASET, "version": "delta-20261205-second-observation-corrected-5b0bc771c796",
                 "manifest_sha256": "332e9e8294490612d26a40be820288e5a11a50b339fb7b0466c6b3148627b057",
                 "batch_id": 74, "published_at": "2026-12-05T11:51:23.447521Z"}
DIRECT_VERSION = re.compile(r"delta-([0-9]{8})-(?:(?:second|third)-observation(?:-corrected)?-)?[0-9a-f]{12}")
DIRECT_MEMBER = re.compile(r"observations/(openligadb|openfootball)/calendar(?:-recheck)?-"
                           r"([0-9]{8})T([0-9]{4}(?:[0-9]{2})?)Z(-corrected)?\.json")
LICENSE_FILE_SHA = "36ffd9dc085d529a7e60e1276d73ae5a030b020313e6c5408593a6ae2af39673"
NOTICE_SHA = "a40f9fb7ebd6af4a7d8c5b39f4cb4c86c797d58f5588398cf56ad16c84863cf9"
SOURCE_LICENSES = {"openfootball": "CC0-1.0", "openligadb": "ODbL-1.0"}
SOURCE_URLS = {"openfootball": "https://github.com/openfootball/football.json", "openligadb": "https://www.openligadb.de/"}
# The erroneous observation index was retained by the publisher. Only its licence reference was corrected.
CORRECTED_MEMBER_SHA = "5b0bc771c79643cf57be4587a3d73f8638482c234c1549175a507fabce8d7209"
SUPERSEDED_MEMBER_SHA = "e5182dedb0b038c2d470ec0c7b270548a8769fb714398dfd635b3c7429d2d18e"
ORIGINAL_PRODUCER_MANIFEST = "2a31043d54ad0cc04f55e7c08b27d3cda7c3b066d6a1c8211857dbb86bc9ba22"
CORRECTED_PRODUCER_MANIFEST = "2b745a2746a6b4ea130352a4ba7f5aaac17d305b29c949cacdfaa396f2e9765c"


def _source_url(anchor, url):
    parts = urlsplit(url)
    if parts.scheme != "https" or parts.query or parts.fragment:
        return False
    if anchor.source == "openligadb":
        suffix = "" if anchor.round_number is None else f"/{anchor.round_number}"
        path = OPENLIGADB_SEASONS[anchor.league].source_path
        return parts.netloc == "api.openligadb.de" and parts.path.rstrip("/") == "/" + path + suffix
    path = LEAGUES[anchor.league][2]
    return ((parts.netloc == "openfootball.github.io" and parts.path == "/football.json/" + path)
            or (parts.netloc == "raw.githubusercontent.com" and re.fullmatch(
                r"/openfootball/football\.json/(?:main|master|refs/heads/main|refs/heads/master|[a-f0-9]{40})/"
                + re.escape(path), parts.path) is not None))


def _http_event_id(event):
    keys = ("source_family", "source_path", "upstream_revision", "request_started_at", "publisher_received_at", "sha256")
    body = json.dumps({k: event[k] for k in keys}, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode()
    return "pm861-http-observation-v1:" + sha256(body).hexdigest()


def _http_receipt(raw, anchor, member, center):
    event = json.loads(raw, object_pairs_hook=unique_keys)
    proof = {"http_status": 200, "http_receipt_sha256": sha256(raw).hexdigest()}
    if "receipt_kind" in event:
        requested, headers, received = (instant(event[k]) for k in ("source_requested_at", "headers_received_at", "publisher_received_at"))
        url, size = event["source_url"], event["response_body_bytes"]
        if (anchor.source != "openligadb" or
                (event["receipt_kind"], event["source"], event["source_family"], event["method"], event["state"]) !=
                ("producer_direct_http_capture", "openligadb", "openligadb", "GET", "ok") or event["upstream_revision"] is not None
                or urlsplit(url).path != "/" + event["source_path"] or event["publisher_receipt_id"] != _http_event_id(event)
                or instant(event["request_started_at"]) != requested or not requested <= headers <= received
                or event["license"] != SOURCE_LICENSES[anchor.source] or "OpenLigaDB (www.openligadb.de)" not in event["attribution"]):
            raise ValueError("invalid_direct_http_observation")
        proof.update(http_headers_received_at=headers.isoformat(), http_event_receipt_id=event["publisher_receipt_id"],
                     source_license=event["license"])
    else:
        requested, received = instant(event["requested_at"]), instant(event["received_at"])
        url, size = event["url"], event["bytes"]
    statuses = [event[key] for key in ("status", "http_status") if key in event]
    if (not _source_url(anchor, url) or not statuses or any(type(s) is not int or s != 200 for s in statuses)
            or event["sha256"] != member["sha256"] or type(size) is not int or size != member["bytes"]
            or not requested <= received <= center):
        raise ValueError("invalid_source_http_receipt")
    return {**proof, "http_received_at": received.isoformat(), "http_requested_at": requested.isoformat(), "source_url": url}


def _records(body, anchor):
    source = json.loads(body, object_pairs_hook=unique_keys)
    oldb = anchor.source == "openligadb"
    games = source if oldb else source["matches"]
    if not isinstance(games, list) or not games:
        raise ValueError("empty_calendar")
    index = defaultdict(list)
    for g in games:
        if oldb:
            season = OPENLIGADB_SEASONS[anchor.league]
            if (g.get("leagueShortcut") != season.shortcut or str(g.get("leagueSeason")) != str(season.year)
                    or ((anchor.league != "epl" or "leagueId" in g) and g.get("leagueId") != season.league_id)
                    or type(g.get("matchID")) is not int or type(g.get("matchIsFinished")) is not bool):
                raise ValueError("calendar_competition_or_status_invalid")
            row, = calendar_rows(json.dumps([g]), openligadb=True)
            number = g.get("group", {}).get("groupOrderID")
            if anchor.round_number is not None and number != anchor.round_number:
                raise ValueError("wrong_round_in_calendar")
            fixture_key = ("openligadb", g["matchID"])
            unplayed = g["matchIsFinished"] is False and g.get("goals") == [] and g.get("matchResults") == []
            updated = g.get("lastUpdateDateTime")
        else:
            row, = calendar_rows(json.dumps({"matches": [g]}))
            number = g.get("round")
            fixture_key = ("openfootball", anchor.league, LEAGUES[anchor.league][2], number, club_name(row[0]), club_name(row[1]))
            score = g.get("score")
            if score or row[4] in ("finished", "played", "cancelled", "postponed", "abandoned"):
                unplayed = False
            else:
                unplayed = True if row[4] in ("scheduled", "not_finished") else None
            updated = g.get("lastUpdateDateTime") or g.get("updated_at")
        if not all(isinstance(team, str) and club_name(team) for team in row[:2]):
            raise ValueError("invalid_calendar_team")
        pair = tuple(club_name(_market_team_name(anchor, fixture_key, team)) for team in row[:2])
        index[pair].append((row, fixture_key, number, unplayed, updated))
    return index


def _market_team_name(anchor, fixture_key, value):
    if anchor.source != "openligadb" or fixture_key[0] != "openligadb":
        return value
    aliases = _OPENLIGADB_MARKET_TEAM_NAMES.get((anchor.league, fixture_key[1]), {})
    return aliases.get(value, value)


def _materialize(reader, listed, anchors, cutoff):
    pin = anchors[0].pin
    if (len(listed) != 1 or (listed[0]["dataset_id"], listed[0]["version"]) != pin[:2]
            or type(listed[0]["batch_id"]) is not int or listed[0]["batch_id"] <= 0
            or any(a.batch_id is not None and a.batch_id != listed[0]["batch_id"] for a in anchors)):
        raise ValueError("pinned_publication_unavailable")
    center = instant(listed[0]["published_at"])
    if any(center != instant(a.center_published_at) for a in anchors) or center > instant(cutoff):
        raise ValueError("center_publication_clock_mismatch")
    manifest = reader.manifest(*pin, as_of=cutoff)
    files = {m["path"]: m for m in manifest["files"]}
    if len(files) != len(manifest["files"]):
        raise ValueError("duplicate_manifest_member")
    paths = dict.fromkeys(p for a in anchors for p in (a.path, a.http_receipt_path) if p)
    bodies = reader.read(manifest, [files[p] for p in paths], as_of=cutoff)
    results = []
    for a in anchors:
        original = files[a.path]
        observed = original["publisher_received_at"]
        published = original["source_published_at"]
        receipt = {"dataset": a.dataset, "version": a.version, "manifest_sha256": a.manifest_sha256,
                   "batch_id": listed[0]["batch_id"], "center_published_at": center.isoformat(),
                   "path": a.path, "bytes": original["bytes"], "sha256": original["sha256"],
                   "publisher_received_at": observed, "source_published_at": published,
                   "http_received_at": None, "receipt_id": original["receipt_id"]}
        try:
            if (not SHA.fullmatch(original["sha256"]) or len(bodies[a.path]) != original["bytes"]
                    or sha256(bodies[a.path]).hexdigest() != original["sha256"]
                    or (observed and instant(observed) > center) or (published and instant(published) > center)
                    or (observed and published and instant(published) > instant(observed))):
                raise ValueError("invalid_original_or_clock")
            if a.http_receipt_path:
                proof = bodies[a.http_receipt_path]
                if sha256(proof).hexdigest() != files[a.http_receipt_path]["sha256"]:
                    raise ValueError("invalid_http_member")
                receipt.update(_http_receipt(proof, a, original, center), http_receipt_path=a.http_receipt_path)
            records = _records(bodies[a.path], a)
            if a.source == "openligadb" and a.league != "epl":
                season = OPENLIGADB_SEASONS[a.league]
                receipt["source_competition"] = {"league": a.league, "league_id": season.league_id,
                                                  "shortcut": season.shortcut, "season": season.year}
        except (KeyError, TypeError, ValueError, OverflowError):
            results.append((a, receipt, None))
        else:
            results.append((a, receipt, records))
    return results


def _round_observations(reader, rows, catalog, as_of):
    anchor, original, index = next(row for row in rows if row[0] == BASE[-1])
    try:
        listed, = catalog[DELTA_PIN[-1]]
        center = instant(listed["published_at"])
        if ((listed["dataset_id"], listed["version"]) != DELTA_PIN[:2] or center != instant(DELTA_TIME)
                or listed["batch_id"] != 57 or index is None):
            raise ValueError("invalid_delta_release")
        manifest = reader.manifest(*DELTA_PIN, as_of=as_of)
        member, = [m for m in manifest["files"] if m["path"] == DELTA_PATH]
        raw = reader.read(manifest, [member], as_of=as_of)[DELTA_PATH]
        if member["sha256"] != DELTA_SHA or sha256(raw).hexdigest() != DELTA_SHA:
            raise ValueError("invalid_delta_sha256")
        delta = json.loads(raw, object_pairs_hook=unique_keys)
        if (delta["format"], delta["source_family"]) != ("pm861-source-observation-delta-v1", "openligadb"):
            raise ValueError("invalid_delta_format")
        expected = {k: original[k] for k in ("version", "manifest_sha256", "path", "bytes", "sha256", "receipt_id",
                                             "source_published_at", "publisher_received_at")}
        expected["dataset_id"] = original["dataset"]
        seen = {}
        for e in delta["events"]:
            if e["source_path"] != "getmatchdata/pl/2026/14":
                continue
            requested, received = instant(e["source_requested_at"]), instant(e["publisher_received_at"])
            if (e["receipt_kind"] != "producer_native_http_request_primary_key" or e["source_family"] != "openligadb"
                    or e["existing_center_member"] != expected or not requested <= received <= center
                    or not re.fullmatch(r"pm861-openligadb-native-v1:[0-9a-f]{64}", e["publisher_receipt_id"])):
                raise ValueError("invalid_source_event_binding")
            receipt = {**original, "http_requested_at": requested.isoformat(), "http_received_at": received.isoformat(),
                       "http_status": None, "http_receipt_sha256": DELTA_SHA, "http_receipt_path": DELTA_PATH,
                       "http_event_receipt_id": e["publisher_receipt_id"], "http_evidence_dataset": DELTA_PIN[0],
                       "http_evidence_version": DELTA_PIN[1], "http_evidence_manifest_sha256": DELTA_PIN[2],
                       "http_evidence_batch_id": 57, "http_evidence_center_published_at": center.isoformat()}
            key = e["publisher_receipt_id"]
            if key in seen and seen[key] != receipt:
                raise ValueError("conflicting_http_request_id")
            seen[key] = receipt
        if not seen:
            raise ValueError("missing_pinned_source_observations")
        return [(anchor, receipt, index) for receipt in seen.values()]
    except (KeyError, TypeError, ValueError, RuntimeError, OverflowError):
        return [(anchor, {**original, "http_evidence_manifest_sha256": DELTA_PIN[-1],
                          "http_evidence_center_published_at": DELTA_TIME}, None)]


def _rights(doc, source):
    license_name = SOURCE_LICENSES[source]
    attribution = doc.get("attribution")
    original = doc.get("license_evidence")
    basis = doc.get("license_basis")
    if (doc.get("license") != license_name or not isinstance(attribution, str)
            or SOURCE_URLS[source] not in attribution or (original is None) == (basis is None)):
        raise ValueError("invalid_calendar_license")
    if original is not None:
        if source == "openfootball":
            valid = (original["exchange_existing_license"] == "evidence/LICENSE.md"
                     and original["license_sha256"] == LICENSE_FILE_SHA)
        else:
            valid = ((original["dataset_id"], original["version"], original["manifest_sha256"]) == OPENLIGADB
                     and original["batch_id"] == 11 and original["member_path"] == "_provenance/NOTICE.txt"
                     and original["notice_sha256"] == NOTICE_SHA)
    else:
        expected = OPENFOOTBALL if source == "openfootball" else OPENLIGADB
        valid = (basis["source_license"] == license_name and basis["reference_dataset_id"] == expected[0]
                 and basis["reference_manifest_sha256"] == expected[2]
                 and basis["reference_batch_id"] == (1 if source == "openfootball" else 11))
        if source == "openfootball":
            valid = (valid and re.fullmatch(r"[a-f0-9]{40}", basis["upstream_revision"])
                     and all(e["upstream_revision"] == basis["upstream_revision"] for e in doc["events"]))
        else:
            valid = (valid and basis["source_license_notice_path"] == "_provenance/NOTICE.txt"
                     and basis["source_license_notice_sha256"] == NOTICE_SHA)
    if not valid:
        raise ValueError("unverified_calendar_license_basis")


def _head_observation(doc, manifest, reader, cutoff):
    """Only a retained default-branch response can prove which immutable revision was current."""
    evidence = doc.get("version_evidence")
    if evidence is None:
        return None
    if ((evidence["repository"], evidence["method"], evidence["http_status"], evidence["public_query"]) !=
            ("openfootball/football.json", "GET", 200, "https://api.github.com/repos/openfootball/football.json/commits?per_page=1")
            or not re.fullmatch(r"[a-f0-9]{40}", evidence["revision"])
            or not SHA.fullmatch(evidence["response_body_sha256"])):
        raise ValueError("invalid_openfootball_head_reference")
    members = [m for m in manifest["files"] if (m["sha256"], m["bytes"]) ==
               (evidence["response_body_sha256"], evidence["response_body_bytes"])]
    if not members:
        return None
    member, = members
    raw = reader.read(manifest, [member], as_of=cutoff)[member["path"]]
    if sha256(raw).hexdigest() != member["sha256"] or len(raw) != member["bytes"]:
        raise ValueError("invalid_openfootball_head_original")
    entry, = json.loads(raw, object_pairs_hook=unique_keys)
    requested, received = (instant(evidence[k]) for k in ("request_started_at", "response_body_received_at"))
    if not (entry["sha"] == evidence["revision"] and requested <= received <= instant(cutoff)):
        raise ValueError("openfootball_head_observation_mismatch")
    return entry["sha"], received, member["path"], member["sha256"]


def _direct_original(event, listing, header, member, originals, catalog, reader, cutoff, head=None):
    s, league, path = (event[k] for k in ("source_family", "league", "source_path"))
    linked = event["existing_center_member"]
    pin = (linked["dataset_id"], linked["version"], linked["manifest_sha256"])
    release, = catalog[pin[-1]]
    expected_dataset = OPENLIGADB[0] if s == "openligadb" else LEAGUES[league][1][0]
    if ((release["dataset_id"], release["version"]) != pin[:2] or linked["batch_id"] != release["batch_id"]
            or pin[0] != expected_dataset or event.get("source", s) != s):
        raise ValueError("linked_publication_mismatch")
    if s == "openligadb":
        match = re.fullmatch(r"getmatchdata/pl/2026(?:/([1-9]|[1-2][0-9]|3[0-8]))?", path)
        if not match or league != "epl" or linked["path"] != f'versions/{linked["sha256"]}/{path}.json':
            raise ValueError("wrong_round_or_original_path")
        number = int(match[1]) if match[1] else None
    else:
        if path != LEAGUES[league][2] or linked["path"] != path:
            raise ValueError("wrong_registered_football_path")
        number = None
    anchor = Anchor(s, league, *pin, linked["path"], release["published_at"], round_number=number)
    key = (s, league, pin, linked["path"], number)
    if key not in originals:
        originals[key], = _materialize(reader, [release], [anchor], cutoff)
    _, original, index = originals[key]
    requested, headers, received = (instant(event[k]) for k in ("source_requested_at", "headers_received_at",
                                                                "publisher_received_at"))
    center = instant(listing["published_at"])
    expected_id = _http_event_id(event)
    sizes = [event[k] for k in ("bytes", "response_body_bytes") if k in event]
    if (index is None or (s, event["sport"], event["season"]) != (header, "football", "2026-27")
            or (event["receipt_kind"], event["method"], event["http_status"]) != ("producer_direct_http_capture", "GET", 200)
            or event["publisher_receipt_id"] != expected_id or not _source_url(anchor, event["source_url"])
            or (s == "openfootball" and event["upstream_revision"] not in urlsplit(event["source_url"]).path.split("/"))
            or requested != instant(event["request_started_at"]) or not requested <= headers <= received <= center
            or instant(release["published_at"]) != instant(linked["published_at"]) or instant(release["published_at"]) > center
            or linked["receipt_id"] != original["receipt_id"] or event["sha256"] != linked["sha256"]
            or linked["sha256"] != original["sha256"] or not sizes or type(linked["bytes"]) is not int
            or any(type(n) is not int or n != linked["bytes"] for n in sizes) or linked["bytes"] != original["bytes"]):
        raise ValueError("invalid_direct_http_observation")
    for k in ("publisher_received_at", "source_published_at"):
        left, right = linked[k], original[k]
        if (left is None) != (right is None) or (left is not None and instant(left) != instant(right)):
            raise ValueError("linked_source_clock_mismatch")
    receipt = {**original, "http_requested_at": requested.isoformat(), "http_headers_received_at": headers.isoformat(),
               "http_received_at": received.isoformat(), "http_status": 200, "source_url": event["source_url"],
               "http_receipt_sha256": member["sha256"], "http_receipt_path": member["path"],
               "http_event_receipt_id": expected_id, "http_evidence_dataset": listing["dataset_id"],
               "http_evidence_version": listing["version"], "http_evidence_manifest_sha256": listing["manifest_sha256"],
               "http_evidence_batch_id": listing["batch_id"], "http_evidence_center_published_at": center.isoformat(),
               "source_license": SOURCE_LICENSES[s]}
    if s == "openfootball":
        receipt["upstream_revision"] = event["upstream_revision"]
        if head and head[0] == event["upstream_revision"] and head[1] <= requested:
            receipt.update(upstream_revision_verified_at=head[1].isoformat(), upstream_head_path=head[2],
                           upstream_head_sha256=head[3])
    return anchor, receipt, index


def _direct_events(reader, listing, records, catalog, cutoff, leagues):
    pin = (listing["dataset_id"], listing["version"], listing["manifest_sha256"])
    bodies = {}
    by_provider = {}
    try:
        version = DIRECT_VERSION.fullmatch(pin[1])
        if (pin[0] != DIRECT_DATASET or not version or not SHA.fullmatch(pin[2])
                or type(listing["batch_id"]) is not int or listing["batch_id"] <= 0
                or len(catalog[pin[-1]]) != 1 or instant(listing["published_at"]) > instant(cutoff)):
            raise ValueError("invalid_calendar_refresh_listing")
        for fixed in (DIRECT_FIRST, DIRECT_SECOND):
            if (fixed["version"] == pin[1] or fixed["manifest_sha256"] == pin[-1] or fixed["batch_id"] == listing["batch_id"]):
                if (pin != (fixed["dataset_id"], fixed["version"], fixed["manifest_sha256"])
                        or listing["batch_id"] != fixed["batch_id"]
                        or instant(listing["published_at"]) != instant(fixed["published_at"])):
                    raise ValueError("changed_fixed_calendar_release")
        datetime.strptime(version[1], "%Y%m%d")
        manifest = reader.manifest(*pin, as_of=cutoff)
        if openligadb_followups.is_ready_release(manifest):
            return
        for member in manifest["files"]:
            matched = DIRECT_MEMBER.fullmatch(member["path"])
            if matched:
                datetime.strptime(matched[2] + matched[3], "%Y%m%d%H%M" if len(matched[3]) == 4 else "%Y%m%d%H%M%S")
                if matched[1] in by_provider:
                    raise ValueError("ambiguous_source_receipt_path")
                by_provider[matched[1]] = member
        bodies = reader.read(manifest, by_provider.values(), as_of=cutoff)
    except (KeyError, TypeError, ValueError, RuntimeError, OverflowError):
        bodies = {}
    originals = {(a.source, a.league, a.pin, a.path, a.round_number): (a, r, i)
                 for values in records.values() for a, r, i in values if i is not None and r.get("http_received_at") is None}
    for source, expected in (("openfootball", set(LEAGUES)), ("openligadb", {"epl"})):
        if not (expected & leagues):
            continue
        try:
            member = by_provider[source]
            raw = bodies[member["path"]]
            if sha256(raw).hexdigest() != member["sha256"] or len(raw) != member["bytes"]:
                raise ValueError("direct_receipt_sha_mismatch")
            doc = json.loads(raw, object_pairs_hook=unique_keys)
            events = doc["events"]
            if ((doc["format"], doc["event_schema"], doc["source_family"], doc["publisher"]) !=
                    ("pm861-source-observation-delta-v1", "pm861-direct-http-event-v1", source, "polymarket861")
                    or type(doc["delta_events"]) is not int or doc["delta_events"] != len(events)
                    or {e["league"] for e in events} != expected
                    or len(events) != len(expected)):
                raise ValueError("incomplete_direct_source_calendar_release")
            _rights(doc, source)
            corrected = member["path"].endswith("-corrected.json")
            if corrected or "correction" in doc:
                fix = doc["correction"]
                chain = manifest["index_correction"]
                if (not corrected or source != "openligadb" or member["sha256"] != CORRECTED_MEMBER_SHA
                        or fix["format"] != "pm861-observation-index-correction-v1"
                        or type(fix["source_requests_added"]) is not int or fix["source_requests_added"] != 0
                        or fix["source_event_fields_changed"] is not False
                        or fix["accepted_reference_manifest_sha256"] != OPENLIGADB[2]
                        or fix["supersedes"]["index_sha256"] != SUPERSEDED_MEMBER_SHA
                        or fix["supersedes"]["index_source_path"] != member["path"].removesuffix("-corrected.json") + ".json"
                        or fix["supersedes"]["original_manifest_sha256"] != ORIGINAL_PRODUCER_MANIFEST
                        or manifest["producer_manifests"] != {"openfootball": ORIGINAL_PRODUCER_MANIFEST,
                                                            "openligadb_correction": CORRECTED_PRODUCER_MANIFEST}
                        or chain["original_index_is_withheld_from_center_publication"] is not True
                        or chain["corrected_openligadb_index_sha256"] != member["sha256"]
                        or chain["original_openligadb_index_sha256"] != SUPERSEDED_MEMBER_SHA
                        or chain["original_second_observation_manifest_sha256"] != ORIGINAL_PRODUCER_MANIFEST
                        or chain["correction_manifest_sha256"] != CORRECTED_PRODUCER_MANIFEST):
                    raise ValueError("invalid_calendar_index_correction")
            head = _head_observation(doc, manifest, reader, cutoff) if source == "openfootball" else None
            additions = [_direct_original(e, listing, source, member, originals, catalog, reader, cutoff, head)
                         for e in events if e["league"] in leagues]
        except (KeyError, TypeError, ValueError, RuntimeError, OverflowError):
            additions = []
            for league in expected & leagues:
                base = next(a for a in BASE if (a.source, a.league) == (source, league))
                receipt = {"dataset": pin[0], "version": pin[1], "manifest_sha256": pin[2],
                           "center_published_at": listing["published_at"], "batch_id": listing["batch_id"],
                           "http_received_at": None, "publisher_received_at": None}
                additions.append((base, receipt, None))
        for a, receipt, index in additions:
            series = records[(a.source, a.league)]
            event_id = receipt.get("http_event_receipt_id")
            if event_id:
                duplicates = [r for _, r, _ in series if r.get("http_event_receipt_id") == event_id or
                              (r.get("source_url"), r.get("http_requested_at"), r.get("http_received_at")) ==
                              (receipt["source_url"], receipt["http_requested_at"], receipt["http_received_at"])]
                if duplicates:
                    fields = ("sha256", "bytes", "http_requested_at", "http_headers_received_at", "http_received_at", "source_url")
                    if all(all(r.get(k) == receipt.get(k) for k in fields) for r in duplicates):
                        continue
                    series.append((a, receipt, None))
                    continue
            series.append((a, receipt, index))


def _ambiguous_change(updated, observed):
    if not updated:
        return False
    clock = datetime.fromisoformat(updated)
    if clock.utcoffset() is not None:
        return clock > observed
    # An offset-free update can safely precede observation only if every possible UTC offset does.
    return clock + timedelta(hours=14) > observed.replace(tzinfo=None)


def _match(fixture, record):
    anchor, receipt, index = record
    result = {"identity": "unchecked", "clock": "not_checked", "unplayed": None, "kickoff_utc": None,
              "round": None, "fixture_key": None, "receipt": receipt}
    if index is None:
        return {**result, "issue": "invalid_pinned_calendar"}
    pair = club_name(fixture["home"]), club_name(fixture["away"])
    candidates = index.get(pair, []) + index.get(pair[::-1], [])
    try:
        checked_rows = [
            (_market_team_name(anchor, r[1], r[0][0]), _market_team_name(anchor, r[1], r[0][1]), *r[0][2:])
            for r in candidates
        ]
        checked = check_fixture(fixture, checked_rows, ZoneInfo(LEAGUES[anchor.league][0]))
        result.update(checked)
        if checked["identity"] != "same_home_away":
            return result
        entry, = [r for r in candidates if tuple(club_name(_market_team_name(anchor, r[1], team))
                                                for team in r[0][:2]) == pair
                  and r[0][2] == checked["source_date"]]
        row, fixture_key, round_id, unplayed, updated = entry
        result.update(fixture_key=fixture_key, round=round_id, unplayed=unplayed, modified_at=updated)
        observed = instant(receipt["http_received_at"] or receipt["publisher_received_at"] or receipt["center_published_at"])
        if _ambiguous_change(updated, observed):
            return {**result, "issue": "modification_after_observation_or_zone_uncertain"}
        if row[2] and row[3] and checked["clock"] in ("exact", "different_time"):
            result["kickoff_utc"] = instant(f"{row[2]}T{row[3]}").isoformat()
        return result
    except (KeyError, TypeError, ValueError, OverflowError):
        return {**result, "issue": "invalid_fixture_evidence"}


def _source_result(fixture, records, as_of):
    scope = [(item[0], _match(fixture, item)) for item in records]
    known_rounds = {v["round"] for a, v in scope if a.round_number is None and v["round"] is not None}
    selected = [v for a, v in scope if a.round_number is None or a.round_number in known_rounds
                or v["identity"] == "same_home_away" or not known_rounds]
    if not selected:
        return {"state": "unchecked", "freshness": "unverified", "unplayed": None, "kickoff_utc": None,
                "reschedule": "unverified", "reasons": ["no_pinned_publication_at_cutoff"], "receipt": None}

    def observed(v):
        r = v["receipt"]
        return instant(r.get("http_received_at") or r.get("publisher_received_at") or r["center_published_at"])

    def publication(v):
        r = v["receipt"]
        return instant(r.get("http_evidence_center_published_at") or r["center_published_at"])

    selected.sort(key=lambda v: (observed(v), publication(v)))
    # A broken latest publication with no verifiable observation time cannot justify a fallback.
    newest_publication = max(map(publication, selected))
    broken = [v for v in selected if v.get("issue") and publication(v) == newest_publication]
    current = (broken or selected)[-1]
    receipt = current["receipt"]
    reasons = []
    if current.get("issue"):
        reasons.append(current["issue"])
    if sum(observed(v) == observed(current) and v["receipt"].get("sha256") != receipt.get("sha256")
           for v in selected):
        reasons.append("conflicting_source_version_at_same_time")
    if current["identity"] != "same_home_away":
        reasons.append(current["identity"])
    if current["clock"] != "exact":
        reasons.append(current["clock"])
    if current["unplayed"] is not True:
        reasons.append("unplayed_unverified")
    if instant(fixture["kickoff_beijing"]) <= as_of:
        reasons.append("kickoff_reached")
    if receipt.get("http_received_at"):
        age = (as_of - observed(current)).total_seconds()
        freshness = "fresh" if 0 <= age <= MODEL_AGE.total_seconds() else "expired"
    else:
        age, freshness = None, "unverified"
    openfootball = records[0][0].source == "openfootball"
    if openfootball:
        head_at = receipt.get("upstream_revision_verified_at")
        if not head_at:
            reasons.append("missing_current_revision_evidence")
        elif not timedelta(0) <= as_of - instant(head_at) <= MODEL_AGE:
            reasons.append("current_revision_evidence_expired")
    if freshness != "fresh":
        reasons.append("expired_source_http_receipt" if freshness == "expired" else "no_verified_source_http_receipt")
    prior = None
    reschedule = "unverified"
    if receipt.get("http_received_at") and current["kickoff_utc"] and current["fixture_key"]:
        # A repeated central publication of one fetch is still one observation.
        older = [v for v in selected if v["receipt"].get("http_received_at") and observed(v) < observed(current)]
        if older:
            previous = older[-1]
            conflict = any(observed(v) == observed(previous) and v["receipt"].get("sha256") != previous["receipt"].get("sha256")
                           for v in older)
            current_heads = all(r.get("upstream_revision_verified_at") and
                                timedelta(0) <= instant(r["http_received_at"]) - instant(r["upstream_revision_verified_at"]) <= MODEL_AGE
                                for r in (previous["receipt"], receipt)) if openfootball else True
            if (not conflict and current_heads and not previous.get("issue") and previous["fixture_key"] == current["fixture_key"]
                    and previous["kickoff_utc"] and previous["unplayed"] is True
                    and (len(current["fixture_key"]) == 2 or current["round"])):
                prior = previous["receipt"]
                reschedule = "unchanged" if previous["kickoff_utc"] == current["kickoff_utc"] else "changed"
    if reschedule == "unverified":
        reasons.append("reschedule_not_verified")
    hard = current.get("issue") or "conflicting_source_version_at_same_time" in reasons
    state = "fresh" if not reasons else ("historical" if current["identity"] == "same_home_away" and not hard else "unchecked")
    return {**{k: v for k, v in current.items() if k != "fixture_key"}, "state": state, "freshness": freshness,
            "age_seconds": age, "reschedule": reschedule, "previous_receipt": prior, "reasons": reasons}


def calendar_evidence(fixtures, as_of, *, reader=None, anchors=()):
    cutoff = instant(as_of)
    fixtures = list(fixtures)
    ids = [f["registered_fixture"] for f in fixtures]
    if any(not isinstance(i, str) or not i for i in ids) or len(ids) != len(set(ids)):
        raise ValueError("duplicate_or_missing_registered_fixture")
    leagues = {f["league"] for f in fixtures}
    if any(f.get("sport", "football") != "football" or f["league"] not in CALENDAR_LEAGUES
           or not all(club_name(f[k]) for k in ("home", "away"))
           or club_name(f["home"]) == club_name(f["away"]) for f in fixtures):
        raise ValueError("invalid_or_unregistered_market_fixture")
    for f in fixtures:
        instant(f["kickoff_beijing"])
    pins = defaultdict(list)
    extra = (a if isinstance(a, Anchor) else Anchor(**a) for a in anchors)
    for a in dict.fromkeys((*BASE, *OPENLIGADB_ELEVEN_ANCHORS, *extra)):
        if a.league in leagues and instant(a.center_published_at) <= cutoff:
            pins[a.pin].append(a)
    reader = reader or HistoryReader()
    catalog = defaultdict(list)
    if pins:
        for row in reader.request("list", as_of=as_of)["entries"]:
            catalog[row["manifest_sha256"]].append(row)
    def load_pin(targets):
        try:
            return _materialize(reader, catalog.get(targets[0].manifest_sha256, ()), targets, as_of)
        except (KeyError, TypeError, ValueError, RuntimeError, OverflowError):
            return [(a, {"dataset": a.dataset, "version": a.version, "manifest_sha256": a.manifest_sha256,
                         "path": a.path, "center_published_at": a.center_published_at,
                         "http_received_at": None, "publisher_received_at": None}, None) for a in targets]

    # The ordinary reader opens an independent read-only session per call. Preserve original release order.
    if isinstance(reader, HistoryReader) and len(pins) > 1:
        with ThreadPoolExecutor(max_workers=4) as pool:
            groups = list(pool.map(load_pin, pins.values()))
    else:
        groups = map(load_pin, pins.values())
    records = defaultdict(list)
    for loaded in groups:
        for item in loaded:
            records[(item[0].source, item[0].league)].append(item)
    if "epl" in leagues and cutoff >= instant(DELTA_TIME):
        england = records[("openligadb", "epl")]
        england.extend(_round_observations(reader, england, catalog, as_of))
    releases = [row for values in catalog.values() for row in values if row["dataset_id"] == DIRECT_DATASET]
    for pinned in (DIRECT_FIRST, DIRECT_SECOND):
        if cutoff >= instant(pinned["published_at"]) and pinned["manifest_sha256"] not in catalog:
            releases.append(pinned)
    for listing in sorted(releases, key=lambda row: instant(row["published_at"])):
        _direct_events(reader, listing, records, catalog, as_of, leagues)
    openligadb_followups.extend(reader, catalog, records, as_of, leagues)
    source_receipts = {":".join(scope): [item[1] for item in values] for scope, values in records.items()}
    rows = []
    for f in fixtures:
        league = f["league"]
        row = {k: f[k] for k in ("registered_fixture", "league", "home", "away", "kickoff_beijing")}
        providers = calendar_sources(league)
        row["sources"] = {s: _source_result(f, records[(s, league)], cutoff) for s in providers}
        if not providers:
            row["reason"] = NO_SOURCE
        rows.append(row)
    return {"as_of_utc": cutoff.isoformat(), "sources": dict(source_receipts), "fixtures": rows}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--as-of", required=True)
    parser.add_argument("--market-scan", type=Path, required=True)
    parser.add_argument("--market-sha256", required=True)
    parser.add_argument("--anchors", type=Path, help="registered additional publication anchors as a JSON list")
    args = parser.parse_args()
    raw = args.market_scan.read_bytes()
    if sha256(raw).hexdigest() != args.market_sha256:
        parser.error("market scan digest differs")
    scan = json.loads(raw, object_pairs_hook=unique_keys)
    if instant(scan["as_of_beijing"]) > instant(args.as_of):
        parser.error("market scan received after decision cutoff")
    rows = [f for f in scan["fixtures"] if f.get("sport") == "football" and f["league"] in CALENDAR_LEAGUES]
    result = calendar_evidence(rows, args.as_of, anchors=json.loads(args.anchors.read_bytes()) if args.anchors else ())
    print(json.dumps({"market_sha256": args.market_sha256, **result}, sort_keys=True, ensure_ascii=False))


if __name__ == "__main__":
    main()
