"""The CLI pins the real EPL release; constructed revisions exercise evidence identity off-line."""

from datetime import UTC, date, datetime, timedelta
import json
import os

import pytest

from polymarket_alpha_lab.papersim import snapshots
from tools.historical_replay import shared_openfootball_consumer as reader
from tests.test_papersim_report_store_native import _managed_test_postgres, repo  # noqa: F401


def samples():
    order = list(range(20))
    first_half = []
    for week in range(1, 20):
        first_half.append([(order[i], order[-1-i]) for i in range(10)])
        order = [order[0], order[-1], *order[1:-1]]
    fixtures = []
    for i, round_pairs in enumerate(first_half + [[(b, a) for a, b in rows] for rows in first_half]):
        kickoff_date = (date(2022, 8, 1) + timedelta(weeks=i)).isoformat()
        for a, b in round_pairs:
            fixtures.append({'team1': f'Team {a}', 'team2': f'Team {b}', 'score': {'ft': [i % 4, a % 3]},
                             'round': f'Matchday {i+1}', 'date': kickoff_date})
    raw = reader.encoded({'name': 'Synthetic EPL season', 'matches': fixtures}) + b'\n'
    fixtures[0]['score']['ft'][1] += 1
    revised = reader.encoded({'name': 'Synthetic EPL season', 'matches': fixtures}) + b'\n'
    releases = {'a' * 40: (len(raw), reader.digest(raw)), 'b' * 40: (len(revised), reader.digest(revised))}
    return raw, revised, releases


def manifest(raw, **change):
    marked = {**reader.SCOPE, 'season': '2022-23', 'upstream_commit': 'a'*40, 'sha256': reader.digest(raw),
              'bytes': len(raw), 'publisher_receipt_id': 'old-history-export/1', 'source_published_at': None,
              'publisher_received_at': None, 'publication_id': 'publication/1',
              'center_received_at': '2026-01-05T01:00:00Z', 'center_read_at': '2026-01-06T00:00:00Z', **change}
    return (json.dumps(marked) + '\n').encode()


def checked(raw, release, **changes):
    wire = manifest(raw, **changes)
    return reader.verify_package(wire, raw, reader.digest(wire), releases=release)


def test_real_cli_rejects_synthetic_release_even_with_matching_manifest_before_database(monkeypatch, tmp_path):
    raw, _, _ = samples()
    m = manifest(raw)
    file = tmp_path / 'payload.json'
    envelope = tmp_path / 'manifest.json'
    file.write_bytes(raw)
    envelope.write_bytes(m)
    monkeypatch.setattr(reader, 'connect_managed', lambda path: pytest.fail('connected before pin validation'))
    with pytest.raises(ValueError, match='unregistered_openfootball_release'):
        reader.main(['import', '--manifest', str(envelope), '--raw', str(file), '--manifest-sha256', reader.digest(m)])
    with pytest.raises(SystemExit):
        reader.main(['readback', '--study', str(tmp_path), '--publication-id', 'example'])


def test_publisher_center_clocks_scope_original_bytes_and_fixture_counts_are_verified():
    raw, _, releases = samples()
    pub = checked(raw, releases)
    assert pub.counts == {'teams': 20, 'rounds': 38, 'matches': 380}
    assert pub.manifest_bytes == manifest(raw) and pub.raw == raw and pub.source_observation['source_published_at'] is None
    wire = manifest(raw)
    with pytest.raises(ValueError, match='manifest_sha256_mismatch'):
        reader.verify_package(wire + b' ', raw, reader.digest(wire), releases=releases)
    with pytest.raises(ValueError, match='unregistered_openfootball_release'):
        reader.verify_package(wire, raw + b' ', reader.digest(wire), releases=releases)
    for difference in ({'season': '2023-24'}, {'publisher_project': 'another'}, {'path': '2022-23/en.2.json'},
                       {'publisher_received_at': '2030-01-01T00:00:00Z'}, {'source_published_at': '2022-08-01'},
                       {'center_read_at': '2026-01-04T00:00:00Z'}, {'sha256': '0'*64}, {'bytes': len(raw)-1}):
        with pytest.raises(ValueError):
            checked(raw, releases, **difference)
    document = json.loads(raw)
    document['matches'][1] = document['matches'][0]
    with pytest.raises(ValueError, match='duplicate_fixture'):
        reader.match_counts(reader.encoded(document))


@pytest.mark.skipif(os.getenv('POLYMARKET_ALPHA_LAB_RUN_NATIVE_PROJECT_POSTGRES') != '1', reason='explicit native PostgreSQL proof')
def test_native_idempotent_center_reads_distinct_receipts_revisions_conflicts_and_as_of(repo, monkeypatch):
    raw, revised, releases = samples()
    with _managed_test_postgres(repo[0], monkeypatch) as (_, conn):
        def see(pub, **kwargs):
            return reader.readback(conn, pub, releases=releases, **kwargs)

        def total():
            with conn.transaction():
                return conn.execute('SELECT count(*) FROM papersim.snapshots').fetchone()[0]

        with conn.transaction():
            original_metadata = snapshots.register_snapshot(conn, snapshots.SnapshotRegistration(
                raw, 'existing_research_source', 'fixture/local-independent-source', datetime(2023, 7, 1, tzinfo=UTC)))
        first = checked(raw, releases)
        a = reader.register_delivery(conn, first)
        verified, restored = see('publication/1')
        assert a['status'] == 'accepted' and restored == first.raw
        assert verified['publication']['publisher_received_at'] is None
        assert reader.time_value(verified['alpha_available_at']) >= reader.time_value(verified['alpha_first_verified_at'])
        before = reader.time_value(verified['alpha_available_at']) - timedelta(microseconds=1)
        assert see('publication/1', as_of=before) == ({'status': reader.MISSING, 'publication_id': 'publication/1'}, None)
        assert see('publication/1', as_of=reader.time_value(verified['alpha_available_at'])) == (verified, restored)
        n0 = total()
        assert reader.register_delivery(conn, first) == a and total() == n0
        second_read = checked(raw, releases, center_read_at='2026-01-07T00:00:00Z')
        redelivery = reader.register_delivery(conn, second_read)
        assert total() == n0 + 3
        detail, data = see('publication/1', delivery_sha256=redelivery['delivery_manifest_sha256'])
        assert data == raw and detail['alpha_first_verified_at'] == verified['alpha_first_verified_at']
        assert detail['center_read_at'] == '2026-01-07T00:00:00Z'
        assert see('publication/1', delivery_sha256=redelivery['delivery_manifest_sha256'],
                   as_of=reader.time_value(detail['alpha_delivery_available_at']) - timedelta(microseconds=1))[1] is None
        duplicate_body = checked(raw, releases, publication_id='publication/2', publisher_receipt_id='independent-receipt/2')
        assert reader.register_delivery(conn, duplicate_body)['status'] == 'accepted'
        assert see('publication/2')[0]['publication']['publisher_receipt_id'] == 'independent-receipt/2'
        revision = checked(revised, releases, publication_id='publication/3', publisher_receipt_id='revision/3',
                           upstream_commit='b'*40, supersedes_publication_id='publication/1')
        assert reader.register_delivery(conn, revision)['status'] == 'accepted'
        assert see('publication/3')[0]['publication']['supersedes_publication_id'] == 'publication/1'
        conflict = checked(revised, releases, upstream_commit='b'*40)
        detected = reader.register_delivery(conn, conflict)
        assert detected['status'] == 'conflict' and detected['existing_origin_sha256'] == reader.digest(raw)
        nc = total()
        assert reader.register_delivery(conn, conflict) == detected and total() == nc
        assert see('publication/1') == (verified, raw) and see('publication/3')[1] == revised
        with conn.transaction():
            old = snapshots.read_snapshot(conn, reader.digest(raw))
        assert old['source'] == original_metadata['source'] and old['kind'] == original_metadata['kind']

        interrupted = checked(raw, releases, publication_id='publication/4', publisher_receipt_id='receipt/4')
        original_append = reader.append_record

        def interrupt_ack(connection, kind, identity, doc, now):
            if kind == 'available_delivery':
                raise RuntimeError('test process stopped after its evidence transaction')
            original_append(connection, kind, identity, doc, now)

        with monkeypatch.context() as scoped:
            scoped.setattr(reader, 'append_record', interrupt_ack)
            with pytest.raises(RuntimeError, match='process stopped'):
                reader.register_delivery(conn, interrupted)
        assert see('publication/4')[0]['status'] == reader.MISSING
        replay = checked(raw, releases, publication_id='publication/4', publisher_receipt_id='receipt/4',
                         center_read_at='2026-01-08T00:00:00Z')
        assert reader.register_delivery(conn, replay)['status'] == 'accepted'
        assert see('publication/4')[1] == raw
        assert see('publication/4', delivery_sha256=reader.digest(replay.manifest_bytes))[1] == raw
