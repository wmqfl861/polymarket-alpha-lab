import base64
from collections import defaultdict
from copy import deepcopy
from hashlib import sha256
import json

import pytest

from tests.test_approved_calendar_evidence import game
from tools.historical_replay import approved_calendar_evidence as cal, calendar_ready as protocol
from tools.historical_replay import openligadb_followups as following
from tools.historical_replay.shared_openfootball_consumer import encoded


ROOT = dict(zip(("dataset_id", "version", "manifest_sha256"), cal.OPENLIGADB_ELEVEN_PIN, strict=True),
            batch_id=76, published_at=cal.OPENLIGADB_ELEVEN_PUBLISHED_AT)
PRIOR_TIME = "2026-12-05T12:55:00Z"
HTTP = "2026-12-05T14:03:00Z"
RELEASE = "2026-12-06T00:20:00Z"
CONTROL_FIELDS = ("dataset_id", "version", "manifest_sha256", "batch_id", "published_at")


def digest(data):
    return sha256(data).hexdigest()


def notice():
    return dict(zip(("dataset_id", "version", "manifest_sha256"), cal.OPENLIGADB, strict=True),
                batch_id=11, path="_provenance/NOTICE.txt", sha256=cal.NOTICE_SHA)


def replica_id(league):
    return protocol.RECEIPT_PREFIX + digest(league.encode())


def season_bytes(league, number=14):
    season = cal.OPENLIGADB_SEASONS[league]
    games = [game(matchID=i+1, leagueId=season.league_id, leagueShortcut=season.shortcut,
                  group={"groupOrderID": number if league == "epl" else i//9 + 1},
                  team1={"teamId": 101, "teamName": "Home"}, team2={"teamId": 202, "teamName": "Away"},
                  matchDateTimeUTC="2026-12-07T15:00:00Z")
             for i in range(1 if league == "epl" else 306)]
    return encoded(games)


def make_package(league, *, new=False, parent=ROOT, existing=ROOT, previous=None, prior_time=PRIOR_TIME, clock=HTTP,
                 route=None, body_raw=None, change_event=None):
    if route is None:
        route = cal.OPENLIGADB_SEASONS[league].source_path + ("/14" if league == "epl" else "")
    original = body_raw if body_raw is not None else season_bytes(league)
    body_sha = digest(original)
    body = {"sha256": body_sha, "path": f"versions/{body_sha}/{route}.json", "bytes": len(original)}
    pin = {} if new else existing
    body.update(pin, mode="new_body" if new else "existing_center_member")
    url = "https://api.openligadb.de/" + route
    prior_id = previous if previous is not None or league == "epl" else replica_id(league)
    prior = {"source_path": route, "publisher_receipt_id": prior_id, "previous_center_anchor": parent}
    if prior_id:
        prior["publisher_received_at"] = prior_time
    headers = [["Content-Type", "application/json"]]
    event = {**protocol.RIGHTS, "body": body, "league": league, "sport": "football", "source_path": route,
             "source_family": "openligadb", "source_url": url, "method": "GET", "http_status": 200,
             "state": "complete" if league == "epl" else "ok", "upstream_revision": None,
             "source_published_at": None, "public_response_headers": headers, "request_started_at": clock,
             "source_requested_at": clock, "headers_received_at": clock, "publisher_received_at": clock,
             "previous_observation": prior, "supersedes_receipt_id": prior_id, "sha256": body_sha,
             "response_body_bytes": len(original), "receipt_kind": "producer_direct_http_capture"}
    if new or league == "epl":
        event.update(final_url_matches_request=True, public_headers_sha256=digest(encoded(headers)))
    if not new:
        event.update(existing_center_member={k:v for k,v in body.items() if k != "mode"}, response_headers_sha256="c"*64)
    if change_event:
        event.update(change_event)
    source_id = cal._http_event_id(event)
    event["publisher_receipt_id"] = source_id
    suffix = source_id.removeprefix(protocol.RECEIPT_PREFIX)
    index_path = f"observations/openligadb/{league}/{suffix}.json"
    index = {**protocol.RIGHTS, "events": [event], "format": "pm861-source-observation-delta-v1",
             "event_schema": "pm861-direct-http-event-v1", "delta_events": 1, "source_family": "openligadb",
             "publisher": "polymarket861", "license_basis": notice(), "audience": "shared"}
    members = {index_path: encoded(index)}
    if new:
        members[body["path"]] = original
    items = []
    for path, raw in members.items():
        item = {**protocol.RIGHTS, "source_path": path, "league": league, "season": "2026-27", "upstream_revision": None,
                "source_published_at": None, "sha256": digest(raw), "bytes": len(raw), "body_path": f"bodies/{digest(raw)}.bin",
                "media_type": "application/json"}
        if path == index_path:
            item.update(source_family="pm861-openligadb-http-observation-index", publisher_received_at=None,
                        publisher_receipt_id=None, record_count=1)
        else:
            item.update(source_family="openligadb", publisher_received_at=clock, publisher_receipt_id=source_id,
                        supersedes_receipt_id=prior_id, upstream_source_path=route)
        items.append(item)
    task = f"openligadb-{league}-{suffix}"
    dataset = cal.DIRECT_DATASET if league == "epl" else ROOT["dataset_id"]
    version = "delta-20261205-" + digest(members[index_path])[:12]
    manifest = {"format": "pm-shared-history-manifest-v2", "audience": "shared", "authorization_ref": protocol.AUTHORIZATION_SHA,
                "source_body_uploads": int(new), "publisher_project": "polymarket861", "previous_observation_batch": parent,
                "rights": {**protocol.RIGHTS, "notice_center_anchor": notice()}, "task": task,
                "recommended_dataset_id": dataset, "recommended_version": version, "items": items}
    raw = encoded(manifest)
    marker = {"format": "shared-sports-ready-v1", "audience": "shared", "producer": "polymarket861",
              "authorization_ref": protocol.AUTHORIZATION_SHA, "rights_basis": notice(), "dataset_id": dataset,
              "version": version, "body": body, "league": league, "source_path": route, "source_receipt_id": source_id,
              "previous_source_receipt_id": prior_id, "previous_center_anchor": parent, "task_id": task,
              "member_count": len(members), "referenced_bytes": sum(map(len, members.values())),
              "producer_manifest_relative_path": f"packages/v1/{digest(raw)}/history-manifest.json",
              "producer_manifest_sha256": digest(raw), "producer_manifest_bytes": len(raw)}
    return encoded(marker), raw, members


@pytest.mark.parametrize("league,new", [("bun", False), ("ere", False), ("epl", True), ("bun", True)])
def test_package_validates_all_three_registered_routes_and_both_body_modes(league, new):
    ready = protocol.validate_package(*make_package(league, new=new))
    assert (ready["league"], ready["member_count"]) == (league, 1 + new)


@pytest.mark.parametrize("defect", ["authorization", "extra", "missing", "raw", "marker_count", "manifest_path",
                                     "manifest_length", "duplicate_key", "headers", "clock", "wrong_url", "wrong_status",
                                     "wrong_round", "unregistered_epl_season", "redirect", "game_orientation", "illegal_json"])
def test_invalid_package_fails_after_reencoding_the_input_containing_the_defect(defect):
    edits = {"headers": {"public_headers_sha256":"0"*64}, "clock": {"headers_received_at":"2026-12-05T14:08:00Z"},
             "wrong_url": {"source_url":"https://api.openligadb.de/getmatchdata/pl/2026/15"},
             "wrong_status": {"http_status": True}, "redirect": {"final_url_matches_request": False}}
    routes = {"wrong_round": "getmatchdata/pl/2026/39", "unregistered_epl_season": "getmatchdata/pl/2026"}
    original = None
    if defect == "game_orientation":
        games = json.loads(season_bytes("epl"))
        games[0]["team2"]["teamId"] = games[0]["team1"]["teamId"]
        original = encoded(games)
    raw, manifest, members = make_package("epl", new=True, route=routes.get(defect), body_raw=original,
                                         change_event=edits.get(defect))
    marker = json.loads(raw)
    if defect == "authorization":
        marker["authorization_ref"] = "FORMAT EXAMPLE ONLY / never intake"
    elif defect == "marker_count":
        marker["member_count"] = True
    elif defect == "manifest_path":
        marker["producer_manifest_relative_path"] = "../../history-manifest.json"
    elif defect == "manifest_length":
        marker["producer_manifest_bytes"] -= 1
    elif defect == "extra":
        members["unexpected.json"] = b"{}"
    elif defect == "missing":
        members.pop(next(iter(members)))
    elif defect == "raw":
        members[next(iter(members))] += b" "
    raw = encoded(marker)
    if defect == "duplicate_key":
        raw = raw.replace(b'"audience":', b'"audience":"shared","audience":')
    if defect == "illegal_json":
        raw = raw.replace(b'"member_count":2', b'"member_count":NaN')
    with pytest.raises(ValueError):
        protocol.validate_package(raw, manifest, members)


class Archive:
    def __init__(self, monkeypatch):
        self.notice_raw = b"registered notice for ordinary reader test"
        monkeypatch.setattr(cal, "NOTICE_SHA", digest(self.notice_raw))
        self.catalog, self.stored, self.seeds = defaultdict(list), {}, defaultdict(list)
        self.register(notice() | {"published_at": cal.BASE_PUBLICATIONS[11]}, {"_provenance/NOTICE.txt": self.notice_raw})
        bodies = {}
        for league in ("bun", "ere"):
            raw = season_bytes(league)
            route = cal.OPENLIGADB_SEASONS[league].source_path
            path = f"versions/{digest(raw)}/{route}.json"
            anchor = cal.Anchor("openligadb", league, *cal.OPENLIGADB_ELEVEN_PIN, path, ROOT["published_at"])
            receipt = dict(dataset=ROOT["dataset_id"], version=ROOT["version"], manifest_sha256=ROOT["manifest_sha256"],
                           path=path, http_event_receipt_id=replica_id(league), http_received_at=PRIOR_TIME,
                           center_published_at=ROOT["published_at"], batch_id=76)
            self.seeds[("openligadb", league)].append((anchor, receipt, cal._records(raw, anchor)))
            bodies[path] = raw
        self.register(ROOT, bodies)

    def register(self, row, bodies, manifest=None):
        listing = {k:row[k] for k in CONTROL_FIELDS}
        listing.update(publisher="polymarket861", audience="shared")
        files = [{"path": p, "sha256": digest(b), "bytes": len(b), "publisher_received_at": PRIOR_TIME,
                  "source_published_at": None, "receipt_id": "original-"+digest(b)} for p,b in bodies.items()]
        if manifest is None:
            manifest = {"format":"shared-history-v1", "dataset_id": row["dataset_id"], "version": row["version"], "files": files}
        self.catalog[row["manifest_sha256"]].append(listing)
        self.stored[(row["dataset_id"], row["version"])] = (row["manifest_sha256"], manifest, bodies)
        return {k:listing[k] for k in CONTROL_FIELDS}

    def publish(self, package, batch, when, *, corrupt=None):
        marker_raw, raw, members = package
        ready, producer = json.loads(marker_raw), json.loads(raw)
        files = [dict(path=i["source_path"], sha256=i["sha256"], bytes=i["bytes"],
                      publisher_received_at=i["publisher_received_at"], source_published_at=i["source_published_at"],
                      receipt_id=i["publisher_receipt_id"] or "center-index/"+i["sha256"]) for i in producer["items"]]
        manifest = {"format":"shared-history-v1", "dataset_id":ready["dataset_id"], "version":ready["version"],
                    "producer_manifest_sha256":digest(raw), "producer_ready_sha256":digest(marker_raw),
                    "producer_manifest_b64":base64.b64encode(raw).decode(), "producer_ready_b64":base64.b64encode(marker_raw).decode(),
                    "files":files}
        if corrupt:
            corrupt(manifest)
        row = {**ready, "manifest_sha256":digest(encoded(manifest)), "batch_id":batch, "published_at":when}
        return self.register(row, members, manifest)

    def manifest(self, dataset, version, fingerprint, as_of):
        expected, manifest, _ = self.stored[(dataset, version)]
        assert expected == fingerprint
        return manifest

    def read(self, manifest, members, as_of):
        bodies = self.stored[(manifest["dataset_id"],manifest["version"])][2]
        return {m["path"]:bodies[m["path"]] for m in members}

    def request(self, op, **request):
        assert op == "read"
        _, manifest, bodies = self.stored[(request["dataset_id"],request["version"])]
        return {"entries":[{**m, "body_b64":base64.b64encode(bodies[m["path"]]).decode()} for m in manifest["files"]
                           if m["path"] in request["paths"]]}

    def read_at(self, cutoff):
        records = deepcopy(self.seeds)
        following.extend(self, self.catalog, records, cutoff, set(cal.OPENLIGADB_SEASONS))
        return {league:[r for _,r,_ in values] for (_,league),values in records.items()}


def test_publications_share_a_center_anchor_and_require_the_latest_independent_same_route_source(monkeypatch):
    archive = Archive(monkeypatch)
    german = make_package("bun")
    archive.publish(german, 78, RELEASE)
    other = archive.publish(make_package("ere"), 79, "2026-12-06T00:25:00Z")
    source_id = json.loads(german[0])["source_receipt_id"]
    later = make_package("bun", parent=other, previous=source_id, prior_time=HTTP, clock="2026-12-06T00:30:00Z")
    archive.publish(later, 80, "2026-12-06T00:35:00Z")
    assert len(archive.read_at("2026-12-06T00:19:59.999999Z")["bun"]) == 1
    at_first = archive.read_at(RELEASE)
    assert len(at_first["ere"]) == 1 and len(at_first["bun"]) == 2
    receipt = at_first["bun"][-1]
    assert receipt["batch_id"] == 76 and receipt["http_evidence_batch_id"] == 78
    assert receipt["publisher_received_at"] == PRIOR_TIME and cal.instant(receipt["http_received_at"]) == cal.instant(HTTP)
    assert cal.instant(RELEASE) - cal.instant(receipt["http_received_at"]) > cal.MODEL_AGE
    assert "http_native_receipt_sha256" not in receipt
    latest = archive.read_at("2026-12-06T00:35:00Z")
    assert latest["bun"][-1]["http_evidence_batch_id"] == 80 and latest["ere"][-1]["http_evidence_batch_id"] == 79


@pytest.mark.parametrize("defect", ["b64", "ready_hash", "manifest_hash", "member", "previous", "body", "rights",
                                     "future_event", "future_anchor", "wrong_previous_clock", "wrong_owner"])
def test_bad_package_or_unreadable_reference_keeps_verified_history_and_allows_an_independent_peer(monkeypatch, defect):
    archive = Archive(monkeypatch)
    corrupt = None
    kwargs = {}
    if defect == "previous":
        kwargs["previous"] = replica_id("ere")
    elif defect == "wrong_previous_clock":
        kwargs["prior_time"] = "2026-12-05T12:54:59Z"
    elif defect == "future_event":
        kwargs["clock"] = "2026-12-06T00:21:00Z"
    elif defect == "future_anchor":
        kwargs["parent"] = ROOT | {"published_at":"2026-12-07T00:00:00Z"}
    elif defect == "b64":
        corrupt = lambda m: m.update(producer_manifest_b64=m["producer_manifest_b64"]+"!")
    elif defect in {"ready_hash","manifest_hash"}:
        key = "producer_" + defect.replace("_hash", "_sha256")
        corrupt = lambda m: m.update({key:"0"*64})
    elif defect == "member":
        corrupt = lambda m: m["files"][0].update(publisher_received_at=HTTP)
    bad = archive.publish(make_package("bun", **kwargs), 78, RELEASE, corrupt=corrupt)
    archive.publish(make_package("ere"), 79, "2026-12-06T00:25:00Z")
    if defect == "body":
        _, _, members = archive.stored[(ROOT["dataset_id"], ROOT["version"])]
        path, = [p for p in members if "/bl1/" in p]
        members[path] += b" "
    elif defect == "rights":
        _, _, members = archive.stored[cal.OPENLIGADB[:2]]
        members["_provenance/NOTICE.txt"] += b" "
    elif defect == "wrong_owner":
        archive.catalog[bad["manifest_sha256"]][0]["publisher"] = "other"
    result = archive.read_at("2026-12-06T00:25:00Z")
    assert [r.get("http_evidence_batch_id") for r in result["bun"]] == [None]
    assert [r.get("http_evidence_batch_id") for r in result["ere"]] == ([None] if defect=="rights" else [None,79])


def test_epl_first_round_body_then_a_new_http_observation_can_reuse_the_verified_original(monkeypatch):
    archive = Archive(monkeypatch)
    package = make_package("epl", new=True)
    first = archive.publish(package, 80, RELEASE)
    receipts = archive.read_at(RELEASE)["epl"]
    assert len(receipts) == 1 and receipts[0]["batch_id"] == receipts[0]["http_evidence_batch_id"] == first["batch_id"]
    assert receipts[0]["source_competition"]["league_id"] == 5996
    assert receipts[0]["publisher_received_at"] == HTTP and receipts[0]["path"].endswith("/pl/2026/14.json")
    parent_id = json.loads(package[0])["source_receipt_id"]
    second = make_package("epl", parent=first, existing=first, previous=parent_id, prior_time=HTTP, clock="2026-12-06T00:22:00Z")
    archive.publish(second, 81, "2026-12-06T00:23:00Z")
    refreshed = archive.read_at("2026-12-06T00:23:00Z")["epl"][-1]
    assert refreshed["http_evidence_batch_id"] == 81 and refreshed["batch_id"] == 80 and refreshed["publisher_received_at"] == HTTP
    records = defaultdict(list)
    cal._direct_events(archive, archive.catalog[first["manifest_sha256"]][0], records, archive.catalog, RELEASE, {"epl"})
    assert not records
