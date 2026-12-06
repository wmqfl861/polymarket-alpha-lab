from hashlib import sha256
import json
import subprocess
import sys

import pytest

from tools.shared_history import calendar_intake as intake
from tools.shared_history.calendar_intake_post import seconds_available


def test_exchange_ack_is_immutable_and_bound_to_an_existing_ready_marker(tmp_path):
    key = "a" * 64
    args = [sys.executable, "-c", intake.ACK, str(tmp_path), key]
    raw = intake.wire({"status": "accepted", "producer_manifest_sha256": key, "batch_id": 12})

    def deliver(data):
        return subprocess.run(args, input=data, capture_output=True)

    assert deliver(raw).returncode != 0
    directory = tmp_path / "ready" / "v1"
    directory.mkdir(parents=True)
    (directory / (key + ".json")).write_bytes(intake.wire({"producer_manifest_sha256": key}))
    assert deliver(raw).stdout.decode().strip() == sha256(raw).hexdigest()
    assert deliver(raw).stdout.decode().strip() == sha256(raw).hexdigest()
    assert deliver(raw.replace(b"12", b"13")).returncode != 0
    assert (tmp_path / "acks" / "v1" / (key + ".json")).read_bytes() == raw
    before = subprocess.check_output([sys.executable, "-c", intake.DIRECTORY, str(tmp_path)])
    assert json.loads(before) == {"ready": [key], "acks": [key]}


def test_latest_center_anchor_and_previous_route_receipt_can_be_different_batches(monkeypatch):
    route, prior = "getmatchdata/bl1/2026", "prior-bundesliga-receipt"
    def row(batch):
        return {"dataset_id": "test", "version": str(batch), "batch_id": batch, "manifest_sha256": str(batch),
                "publisher": "polymarket861", "published_at": f"2021-12-01T00:0{batch}:00Z", "audience": "shared"}
    # Another league published after this route's HTTP response and before the package was prepared.
    anchor = dict(row(2), published_at="2021-12-01T00:04:00Z")
    catalog = [row(1), anchor]
    previous = {"publisher_receipt_id": prior, "publisher_received_at": "2021-12-01T00:00:00Z"}
    event = {"previous_observation": previous, "request_started_at": "2021-12-01T00:03:00Z",
             "publisher_received_at": "2021-12-01T00:03:01Z"}
    marker = {"dataset_id": "test", "league": "bun", "source_path": route, "rights_basis": {},
              "body": {"mode": "existing_center_member", "path": "body"}, "previous_center_anchor": anchor,
              "previous_source_receipt_id": prior}
    members = {"observations/openligadb/bun/test.json": intake.wire({"events": [event]})}
    game = {"leagueShortcut": "bl1", "leagueSeason": 2026, "leagueId": 4937, "matchIsFinished": False,
            "matchDateTimeUTC": "2026-12-12T14:30:00Z", "team1": {"teamName": "Home FC"},
            "team2": {"teamName": "Away FC"}, "group": {"groupOrderID": 1}, "goals": [], "matchResults": []}
    body = intake.wire([dict(game, matchID=i) for i in range(306)])
    monkeypatch.setattr(intake, "original", lambda r, c, a: body if a.get("path") == "body" else b"notice")
    events = {1: [previous], 2: []}
    monkeypatch.setattr(intake, "route_events", lambda r, release, source: events[release["batch_id"]])
    intake.verify_sources(None, catalog, marker, members)
    events[2] = [dict(previous, publisher_receipt_id="another-observation")]
    with pytest.raises(ValueError, match="route_predecessor_mismatch"):
        intake.verify_sources(None, catalog, marker, members)


def test_optional_intake_leaves_the_calendar_sync_and_original_scan_their_time():
    assert seconds_available(0, 1) == seconds_available(2_000_000, 1) == 0
    assert seconds_available(1_000_000, 2) == 185
    assert seconds_available(1_000_000, 400) == 16
    assert seconds_available(1_000_000, 480) == 0
