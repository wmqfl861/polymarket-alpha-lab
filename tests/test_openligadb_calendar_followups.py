import base64
from collections import defaultdict
from copy import deepcopy
from hashlib import sha256
import json

import pytest

from tests.test_approved_calendar_evidence import game
from tools.historical_replay import approved_calendar_evidence as cal, openligadb_followups as following


ROOT = dict(zip(("dataset_id", "version", "manifest_sha256"), cal.OPENLIGADB_ELEVEN_PIN, strict=True),
            batch_id=76, published_at=cal.OPENLIGADB_ELEVEN_PUBLISHED_AT)
OBSERVED = "2026-12-05T13:17:00Z"
PUBLISHED = "2026-12-05T13:26:42Z"


def wire(value):
    return (json.dumps(value, ensure_ascii=False, sort_keys=True, indent=2) + "\n").encode()


def stamp(raw):
    return sha256(raw).hexdigest()


class Calendar:
    def __init__(self, monkeypatch):
        self.notice = b"synthetic pre-existing notice"
        monkeypatch.setattr(cal, "NOTICE_SHA", stamp(self.notice))
        self.rows, self.records, self.catalog, self.releases = {}, defaultdict(list), defaultdict(list), {}
        self.events = {league: self.season(league) for league in ("bun", "ere")}
        self.last_doc = None

    def season(self, league):
        season = cal.OPENLIGADB_SEASONS[league]
        source = season.source_path
        match = game(matchID=21, leagueShortcut=season.shortcut, leagueId=season.league_id,
                     team1={"teamName": "Home", "teamId": 1}, team2={"teamName": "Away", "teamId": 2},
                     matchDateTimeUTC="2026-12-05T15:00:00Z")
        body = wire([match])
        path = f"versions/{stamp(body)}/{source}.json"
        anchor = cal.Anchor("openligadb", league, *cal.OPENLIGADB_ELEVEN_PIN, path, ROOT["published_at"])
        before = "2026-12-05T12:51:00Z"
        url = "https://api.openligadb.de/" + source
        previous_id = f"pm861-http-observation-v1:{stamp(league.encode())}"
        previous_native = dict(publisher_receipt_id=previous_id, receipt_sha256="2"*64, receipt_path="receipts/first.json",
                               publisher_received_at=before, request_started_at=before, headers_received_at=before,
                               source_published_at=None)
        original = dict(path=path, bytes=len(body), receipt_id=previous_id, sha256=stamp(body),
                        publisher_received_at=before, source_published_at=None)
        self.rows[path] = {**original, "published_at": ROOT["published_at"], "center_received_at": "2026-12-05T13:03:00Z",
                           "body_b64": base64.b64encode(body).decode()}
        receipt = {**original, "center_published_at": ROOT["published_at"], "dataset": ROOT["dataset_id"],
                   "version": ROOT["version"], "batch_id": ROOT["batch_id"], "manifest_sha256": ROOT["manifest_sha256"],
                   "http_event_receipt_id": previous_id, "http_receipt_path": "receipts/first.json", "http_receipt_sha256": "2"*64,
                   "http_requested_at": before, "http_received_at": before, "http_headers_received_at": before,
                   "source_url": url, "http_status": 200,
                   "source_competition": {"league": league, "shortcut": season.shortcut, "league_id": season.league_id, "season": 2026}}
        self.records["openligadb", league].append((anchor, receipt, cal._records(body, anchor)))
        event = dict(source="openligadb", source_family="openligadb", source_path=source, source_url=url,
                     publisher_received_at=OBSERVED, request_started_at=OBSERVED, source_requested_at=OBSERVED,
                     headers_received_at=OBSERVED, source_published_at=None, upstream_revision=None, state="ok",
                     attribution=following.ATTRIBUTION, license="ODbL-1.0", transport="HTTPS GET", sha256=stamp(body),
                     response_body_bytes=len(body), response_headers_sha256="5"*64, request_headers={}, request_client="test",
                     public_response_headers=[], method="GET", http_status=200, receipt_kind="producer_direct_http_capture",
                     content_changed_vs_previous_observation=False, league=league, sport="football", season="2026-27",
                     provider_league_id=season.league_id, season_rows=1, supersedes_receipt_id=previous_id,
                     existing_center_member={**ROOT, **original, "center_received_at": self.rows[path]["center_received_at"]},
                     previous_center_readback={**ROOT, **previous_native},
                     verified_window_fixtures=[dict(match_id=21, home_team_id=1, away_team_id=2,
                                                    kickoff_utc=match["matchDateTimeUTC"], match_is_finished=False)])
        event["publisher_receipt_id"] = cal._http_event_id(event)
        event["native_receipt_document_sha256"] = stamp(wire({k:event[k] for k in following.NATIVE_FIELDS}))
        return event

    def release(self, events=None, *, parent=ROOT, at=PUBLISHED, count=77, bad_license=False):
        events = deepcopy(list(self.events.values()) if events is None else events)
        doc = dict(format="pm861-source-observation-delta-v1", event_schema="pm861-direct-http-event-v1", audience="shared",
                   source_family="openligadb", publisher="polymarket861", license="ODbL-1.0", attribution=following.ATTRIBUTION,
                   delta_events=len(events), events=events, previous_observation_batch=parent,
                   license_basis=dict(reference_batch_id=11, reference_dataset_id=cal.OPENLIGADB[0], reference_version=cal.OPENLIGADB[1],
                                      reference_manifest_sha256=cal.OPENLIGADB[2], source_license="ODbL-1.0",
                                      source_license_notice_path="_provenance/NOTICE.txt", source_license_notice_sha256=cal.NOTICE_SHA))
        if bad_license:
            doc["license_basis"]["reference_version"] = "unverified"
        raw = wire(doc)
        member = dict(path="observations/openligadb/calendar-20261205T131700Z.json", sha256=stamp(raw),
                      bytes=len(raw), publisher_received_at=None, source_published_at=None)
        version = f"delta-20261205-{count:012x}"
        manifest = dict(dataset_id=ROOT["dataset_id"], version=version, producer_manifest_sha256="f"*64, files=[member])
        digest = stamp(wire(manifest))
        row = dict(dataset_id=ROOT["dataset_id"], version=version, manifest_sha256=digest, batch_id=count, published_at=at)
        self.catalog[digest].append(row)
        self.releases[digest] = manifest, raw
        return row, member

    def request(self, operation, **fields):
        assert operation == "read" and fields["dataset_id"] == ROOT["dataset_id"]
        return {"entries": [self.rows[p] for p in fields["paths"]]}

    def manifest(self, dataset, version, digest, as_of):
        if digest == cal.OPENLIGADB[2]:
            return {"files": [{"path": "_provenance/NOTICE.txt", "sha256": stamp(self.notice), "bytes": len(self.notice)}]}
        return self.releases[digest][0]

    def read(self, manifest, members, as_of):
        member, = members
        if member["path"] == "_provenance/NOTICE.txt":
            raw = self.notice
        else:
            raw = self.releases[stamp(wire(manifest))][1]
        return {member["path"]: raw}

    def run(self, cutoff=PUBLISHED):
        records = deepcopy(self.records)
        following.extend(self, self.catalog, records, cutoff, {"bun","ere"})
        return {league:[(r["http_evidence_batch_id"] if r.get("http_evidence_batch_id") else r["batch_id"], index is not None)
                        for _, r, index in values] for (_, league), values in records.items()}


def test_actual_format_reuses_the_existing_body_once_and_respects_the_publication_cutoff(monkeypatch):
    c = Calendar(monkeypatch)
    c.release()
    assert c.run("2026-12-05T13:26:41.999999Z") == {"bun":[(76, True)], "ere":[(76, True)]}
    expected = {l:[(76,True),(77,True)] for l in ("bun","ere")}
    assert c.run() == expected
    c.release(count=78, at="2026-12-05T13:28:00Z")
    assert c.run("2026-12-05T13:28:00Z") == expected


@pytest.mark.parametrize("defect", ["previous_sha", "forged_previous_id", "wrong_sport", "copied_http", "future_http",
                                     "changed_body", "wrong_game", "center_clock", "wrong_provider_id", "wrong_league",
                                     "missing_original_bytes", "changed_observation_digest"])
def test_a_bad_league_cannot_renew_its_source_clock_or_hide_the_valid_peer_league(monkeypatch, defect):
    c = Calendar(monkeypatch)
    bad = c.events["bun"]
    if defect == "previous_sha":
        bad["previous_center_readback"]["receipt_sha256"] = "a"*64
    elif defect == "forged_previous_id":
        bad["supersedes_receipt_id"] = "another"
    elif defect == "copied_http":
        bad["native_receipt_document_sha256"] = c.events["ere"]["native_receipt_document_sha256"]
    elif defect == "future_http":
        bad["publisher_received_at"] = "2026-12-05T13:30:00Z"
    elif defect == "changed_body":
        bad["existing_center_member"]["sha256"] = "f"*64
    elif defect == "wrong_game":
        bad["verified_window_fixtures"][0]["home_team_id"] = 2
    elif defect == "center_clock":
        bad["existing_center_member"]["center_received_at"] = ROOT["published_at"]
    elif defect == "wrong_provider_id":
        bad["provider_league_id"] = 5996
    elif defect == "wrong_league":
        bad["league"] = "epl"
    elif defect == "missing_original_bytes":
        c.rows[bad["existing_center_member"]["path"]]["body_b64"] = ""
    elif defect == "changed_observation_digest":
        bad["request_client"] = "modified"
    else:
        bad["sport"] = "other"
    c.release()
    result = c.run()
    assert result["bun"] == [(76, True), (77, False)] and result["ere"] == [(76, True), (77, True)]


@pytest.mark.parametrize("defect", ["rights", "parent", "duplicate"])
def test_unverifiable_rights_or_predecessor_cannot_advance_both_calendars(monkeypatch, defect):
    c = Calendar(monkeypatch)
    release, _ = c.release(parent={**ROOT, "version": "changed"} if defect=="parent" else ROOT, bad_license=defect=="rights")
    if defect == "duplicate":
        c.catalog[release["manifest_sha256"]].append(release.copy())
    assert all(all(not valid for _,valid in events[1:]) for events in c.run().values())


def test_a_second_new_observation_uses_the_first_followup_and_preserves_the_original_body_identity(monkeypatch):
    c = Calendar(monkeypatch)
    parent, member = c.release()
    for event in c.events.values():
        previous_id = event["publisher_receipt_id"]
        event["previous_center_readback"].update(**parent, receipt_sha256=member["sha256"], receipt_path=member["path"],
            publisher_receipt_id=previous_id, request_started_at=OBSERVED, headers_received_at=OBSERVED,
            publisher_received_at=OBSERVED)
        for field in ("request_started_at","headers_received_at","publisher_received_at","source_requested_at"):
            event[field] = "2026-12-05T13:28:00Z"
        event["supersedes_receipt_id"] = previous_id
        event["publisher_receipt_id"] = cal._http_event_id(event)
        event["native_receipt_document_sha256"] = stamp(wire({k:event[k] for k in following.NATIVE_FIELDS}))
    c.release(count=78, at="2026-12-05T13:30:00Z", parent=parent)
    assert all(events == [(76,True),(77,True),(78,True)] for events in c.run("2026-12-05T13:31:00Z").values())
