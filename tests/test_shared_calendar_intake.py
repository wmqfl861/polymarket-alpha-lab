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
    assert json.loads(before) == {"ready": [key], "acks": {key: sha256(raw).hexdigest()}}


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


@pytest.mark.parametrize('league', ['bun', 'ere'])
def test_first_route_receipt_reads_only_the_registered_batch_76_body_and_direct_http_receipt(monkeypatch, league):
    from dataclasses import replace
    from tools.historical_replay.approved_calendar_evidence import OPENLIGADB_SEASONS, _http_event_id

    anchor, = [a for a in intake.OPENLIGADB_ELEVEN_ANCHORS if a.league == league and '/season-' in a.http_receipt_path]
    route = OPENLIGADB_SEASONS[league].source_path
    body = intake.wire([{'matchID': 13}])
    observed = '2026-12-05T12:50:00Z'
    receipt = {'receipt_kind': 'producer_direct_http_capture', 'source': 'openligadb', 'source_family': 'openligadb',
               'method': 'GET', 'state': 'ok', 'http_status': 200, 'source_path': route, 'upstream_revision': None,
               'source_url': 'https://api.openligadb.de/' + route, 'request_started_at': observed,
               'source_requested_at': observed, 'headers_received_at': observed, 'publisher_received_at': observed,
               'sha256': intake.digest(body), 'response_body_bytes': len(body), 'license': 'ODbL-1.0',
               'attribution': 'OpenLigaDB (www.openligadb.de)'}
    receipt['publisher_receipt_id'] = _http_event_id(receipt)
    original = intake.wire(receipt)
    anchor = replace(anchor, path=f'versions/{intake.digest(body)}/{route}.json',
                     http_receipt_path=f'receipts/season-{league}/{intake.digest(original)}.json')
    monkeypatch.setattr(intake, 'OPENLIGADB_ELEVEN_ANCHORS', (anchor,))
    bodies = {anchor.path: body, anchor.http_receipt_path: original}
    files = [{'path': p, 'sha256': intake.digest(b), 'bytes': len(b)} for p, b in bodies.items()]

    class Reader:
        def manifest(self, dataset, version, fingerprint):
            assert (dataset, version, fingerprint) == anchor.pin
            return {'files': files}

        def read(self, manifest, selections):
            return {item['path']: bodies[item['path']] for item in selections if item['path'] in bodies}

    row = dict(zip(('dataset_id', 'version', 'manifest_sha256'), anchor.pin), batch_id=76, published_at=anchor.center_published_at)
    events = intake.route_events(Reader(), row, route)
    assert len(events) == 1 and events[0]['publisher_receipt_id'] == receipt['publisher_receipt_id']
    assert intake.instant(events[0]['publisher_received_at']) == intake.instant(observed)
    del bodies[anchor.http_receipt_path]
    with pytest.raises(ValueError, match='legacy_calendar_evidence_incomplete'):
        intake.route_events(Reader(), row, route)


def test_recovered_remote_ack_rechecks_both_ordinary_readers_and_restores_exact_old_bytes(tmp_path, monkeypatch):
    from types import SimpleNamespace

    key, members = 'c' * 64, {'scores': b'123', 'source': b'abc'}
    expected = {'files': [{'path': p, 'sha256': intake.digest(b), 'bytes': len(b)} for p, b in members.items()]}
    fingerprint = intake.digest(intake.wire(expected))
    marker = {'producer_manifest_sha256': key, 'dataset_id': 'calendar', 'version': 'v1', 'producer': 'polymarket861',
              'referenced_bytes': 6, 'member_count': 2}
    center = {'dataset_id': 'calendar', 'version': 'v1', 'batch_id': 78, 'published_at': '2026-01-01T00:01:00Z',
              'audience': 'shared', 'publisher': 'polymarket861', 'manifest_sha256': fingerprint, 'file_count': 2, 'byte_count': 6}
    reads = []

    class Reader:
        def __init__(self, role):
            self.role = role

        def request(self, op):
            assert op == 'list'
            return {'entries': [center]}

        def manifest(self, dataset, version, digest):
            assert (dataset, version, digest) == ('calendar', 'v1', fingerprint)
            return expected

        def read(self, manifest, files):
            assert manifest == expected and files == expected['files']
            reads.append(self.role)
            return members

    def put_once(path, raw):
        if path.exists():
            assert path.read_bytes() == raw
        else:
            path.write_bytes(raw)

    historical = {'alpha': '2026-01-01T00:03:00+00:00', 'shared': '2026-01-01T00:04:00+00:00'}
    originals = {role: intake.wire({'reader': role, 'batch_id': 78, 'manifest_sha256': fingerprint,
        'difference_count': 0, 'verified_at_utc': at, 'members': [dict(m) for m in expected['files']]})
                 for role, at in historical.items()}
    references = [{'verified_at_utc': historical[role], 'difference_count': 0, 'receipt_sha256': intake.digest(b)}
                  for role, b in originals.items()]
    ack = {'dataset_id': 'calendar', 'version': 'v1', 'batch_id': 78, 'published_at': center['published_at'],
           'manifest_sha256': fingerprint, 'format': 'shared-sports-ack-v1', 'status': 'accepted',
           'producer_manifest_sha256': key, 'member_count': 2, 'total_bytes': 6, 'ordinary_readbacks': references}
    remote_bytes = intake.wire(ack)
    exchange = SimpleNamespace(put_once=put_once, fetch=lambda target, path, limit: remote_bytes)

    def ack_readback(target, adapter, command, job_key, *, payload):
        assert command == intake.ACK and job_key == key and payload == remote_bytes
        return intake.digest(payload).encode()

    monkeypatch.setattr(intake, 'remote', ack_readback)
    readers = {role: Reader(role) for role in intake.ORDINARY}
    assert intake.accepted(exchange, 'target', marker, tmp_path, expected, members, readers,
                           remote_digest=intake.digest(remote_bytes)) == ack
    assert reads == ['alpha', 'shared']
    assert (tmp_path / 'accepted.json').read_bytes() == remote_bytes
    for role, original in originals.items():
        assert (tmp_path / f'ordinary-{role}.json').read_bytes() == original
    assert intake._local_ack_complete(tmp_path, intake.digest(remote_bytes))
    (tmp_path / 'ordinary-shared.json').unlink()
    assert not intake._local_ack_complete(tmp_path, intake.digest(remote_bytes))
    assert not intake._local_ack_complete(tmp_path, 'd' * 64)
    (tmp_path / 'accepted.json').unlink()
    remote_bytes = intake.wire(ack | {'ordinary_readbacks': [references[0], references[1] | {'receipt_sha256': 'b' * 64}]})
    with pytest.raises(ValueError, match='prior_ordinary_evidence_incomplete'):
        intake.accepted(exchange, 'target', marker, tmp_path, expected, members, readers,
                        remote_digest=intake.digest(remote_bytes))
    assert not (tmp_path / 'accepted.json').exists() and not (tmp_path / 'ordinary-shared.json').exists()


def test_exchange_uses_registered_machine_without_a_project_terminal(monkeypatch, tmp_path):
    from types import SimpleNamespace

    machine = 'fixture-exchange'
    calls = []
    machines = [{'name': machine, 'temporary': False}, {'name': 'other', 'temporary': False}]

    def run(argv, **kwargs):
        calls.append(argv)
        assert argv == ['hc', 'machine', 'ls', '--json']
        return SimpleNamespace(returncode=0, stdout=intake.wire({'machines': machines}))

    monkeypatch.setattr(intake, 'CONTROL', tmp_path)
    monkeypatch.setattr(intake.subprocess, 'run', run)
    with pytest.raises(ValueError, match='exchange_route_unregistered'):
        intake.exchange_target()
    (tmp_path / 'calendar-exchange-route.sha256').write_text(intake.digest(machine.encode()) + '\n')
    assert intake.exchange_target() == machine
    assert calls == [['hc', 'machine', 'ls', '--json']]
    machines[0]['temporary'] = True
    with pytest.raises(ValueError, match='registered_exchange_machine_unavailable'):
        intake.exchange_target()
    machines[0]['temporary'] = False
    machines.append(dict(machines[0]))
    with pytest.raises(ValueError, match='registered_exchange_machine_unavailable'):
        intake.exchange_target()


def test_new_source_body_can_supersede_the_previous_observation_in_a_published_index(tmp_path):
    from types import SimpleNamespace

    source_id = 'pm861-http-observation-v1:' + 'b' * 64
    route = 'getmatchdata/bl1/2026'
    index_path = 'observations/openligadb/bun/previous.json'
    index = intake.wire({'events': [{'source_path': route, 'publisher_receipt_id': source_id,
                                    'publisher_received_at': '2026-01-01T00:00:00Z'}]})
    prior_center_id = 'exchange-item/v1/' + 'a' * 64
    prior_file = {'path': index_path, 'receipt_id': prior_center_id, 'bytes': len(index), 'sha256': intake.digest(index)}
    manifest = {'files': [prior_file]}
    row = {'dataset_id': 'calendar', 'version': 'old', 'manifest_sha256': 'c' * 64, 'source': 'source-public'}
    reader = SimpleNamespace(manifest=lambda *args: manifest, read=lambda m, items: {index_path: index})
    previous, = intake.route_events(reader, row, route)
    assert previous['publisher_receipt_id'] == source_id and previous['center_receipt_id'] == prior_center_id

    def put(path, raw):
        path.parent.mkdir(parents=True, exist_ok=True)
        if path.exists():
            assert path.read_bytes() == raw
        else:
            path.write_bytes(raw)

    new_index, body = 'observations/openligadb/bun/today.json', 'versions/new/getmatchdata/bl1/2026.json'
    members = {new_index: b'index', body: b'body'}
    clock = '2026-01-01T00:03:00Z'
    items = [{'source_path': p, 'sha256': intake.digest(b), 'publisher_received_at': None if p == new_index else clock,
              'source_published_at': None, 'publisher_receipt_id': None if p == new_index else 'new-observation',
              'supersedes_receipt_id': None if p == new_index else source_id} for p, b in members.items()]
    arguments = (SimpleNamespace(put_once=put), {'calendar': {'audience': 'shared', 'publisher': 'polymarket861',
                 'source': 'source-public'}}, {'producer_manifest_sha256': 'd' * 64, 'producer': 'polymarket861',
                 'dataset_id': 'calendar', 'version': 'one'}, b'marker', intake.wire({'items': items}), members)
    row, _, created = intake.stage(*arguments, tmp_path / 'new', previous=previous)
    assert [f['supersedes_receipt_id'] for f in created['files']] == [None, prior_center_id]
    assert created['files'][1]['publisher_received_at'] == clock
    with pytest.raises(ValueError, match='center_predecessor_evidence_incomplete'):
        intake.stage(*arguments, tmp_path / 'missing', previous=None)
    with pytest.raises(ValueError, match='center_predecessor_evidence_incomplete'):
        intake.stage(*arguments, tmp_path / 'other-source', previous={**previous, 'center_source': 'elsewhere'})
    historical = json.loads(intake.wire(created))
    historical['files'][1]['supersedes_receipt_id'] = None
    old, _, recovered = intake.stage(*arguments, tmp_path / 'legacy', published=historical)
    assert recovered == historical and old['manifest_sha256'] == intake.digest(intake.wire(historical))
    assert old['manifest_sha256'] != row['manifest_sha256']
