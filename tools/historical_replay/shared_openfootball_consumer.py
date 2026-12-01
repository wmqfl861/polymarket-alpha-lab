"""Verify an OpenFootball publication exported by the sports center into Alpha's private study database."""

import argparse
from collections import Counter
from contextlib import closing
from dataclasses import dataclass
from datetime import UTC, date, datetime
from hashlib import sha256
from itertools import permutations
import json
import os
from pathlib import Path
import re
from tempfile import TemporaryDirectory

from polymarket_alpha_lab.papersim import snapshots
from polymarket_alpha_lab.papersim.store_psycopg import connect_managed


STUDY = Path.home() / '.local/share/polymarket-alpha-lab/euro-soccer'
NAMESPACE = 'research/shared-sports/openfootball/epl/2022-23/v1'
PILOT_RELEASES = {
    'e6744429ee395bc86f247348c6184bb08d4eb361': (116149, '8d09f0f9846981626cdfec48903e1f21e7c79aabe6f92535c9e092e8e79b808b'),
}
SCOPE = {'source_family': 'openfootball', 'publisher_project': 'polymarket861', 'path': '2022-23/en.1.json',
         'license': 'CC0-1.0'}
SOURCE_FIELDS = (*SCOPE, 'season', 'upstream_commit', 'sha256', 'bytes', 'publisher_receipt_id',
                 'source_published_at', 'publisher_received_at')
DELIVERY_FIELDS = {'publication_id', 'center_received_at', 'center_read_at'}
MISSING = 'publication_not_visible_at_cutoff'


def digest(raw):
    return sha256(raw).hexdigest()


def encoded(obj):
    return json.dumps(obj, sort_keys=True, ensure_ascii=False, separators=(',', ':'), allow_nan=False).encode()


def unique_keys(pairs):
    output = dict(pairs)
    if len(output) != len(pairs):
        raise ValueError('duplicate_json_key')
    return output


def time_value(value):
    if not isinstance(value, str):
        raise ValueError('expected_aware_timestamp')
    result = datetime.fromisoformat(value)
    if result.utcoffset() is None:
        raise ValueError('expected_aware_timestamp')
    return result.astimezone(UTC)


def identifier(value):
    if not isinstance(value, str) or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.:/-]{0,199}', value):
        raise ValueError('invalid_publication_or_publisher_receipt_id')
    return value


def match_counts(raw):
    season = json.loads(raw, object_pairs_hook=unique_keys)
    matches = season['matches']
    teams, rounds, pairs = set(), Counter(), set()
    for game in matches:
        home, away = game['team1'], game['team2']
        if not all(isinstance(s, str) and s.strip() and s.strip() == s for s in (home, away)) or home == away:
            raise ValueError('invalid_fixture_teams')
        when = date.fromisoformat(game['date'])
        if not date(2022, 7, 1) <= when <= date(2023, 6, 30):
            raise ValueError('fixture_outside_registered_season')
        result = game['score']['ft']
        if not isinstance(result, list) or len(result) != 2 or not all(type(v) is int and v >= 0 for v in result):
            raise ValueError('invalid_regulation_score')
        matchweek = re.fullmatch(r'Matchday ([1-9][0-9]?)', game['round'])
        if not matchweek or (home, away) in pairs:
            raise ValueError('unidentified_round_or_duplicate_fixture')
        teams.update((home, away))
        pairs.add((home, away))
        rounds[int(matchweek[1])] += 1
    if (len(teams) != 20 or len(matches) != 380 or pairs != set(permutations(teams, 2))
            or set(rounds) != set(range(1, 39)) or set(rounds.values()) != {10}):
        raise ValueError('incomplete_registered_season')
    return {'teams': len(teams), 'rounds': len(rounds), 'matches': len(matches)}


@dataclass(frozen=True)
class Package:
    raw: bytes
    manifest_bytes: bytes
    manifest: dict
    counts: dict

    @property
    def source_observation(self):
        row = {key: self.manifest[key] for key in SOURCE_FIELDS}
        row['season'] = '2022-23'
        for clock in ('source_published_at', 'publisher_received_at'):
            if row[clock] is not None:
                row[clock] = time_value(row[clock]).isoformat()
        return row

    @property
    def publication(self):
        return {**self.source_observation, 'publication_id': self.manifest['publication_id'],
                'center_received_at': time_value(self.manifest['center_received_at']).isoformat(),
                'supersedes_publication_id': self.manifest.get('supersedes_publication_id')}


def verify_package(manifest_bytes, raw, expected_manifest_sha256, *, releases=PILOT_RELEASES):
    if digest(manifest_bytes) != expected_manifest_sha256:
        raise ValueError('center_readback_manifest_sha256_mismatch')
    manifest = json.loads(manifest_bytes, object_pairs_hook=unique_keys)
    required = set(SOURCE_FIELDS) | DELIVERY_FIELDS
    if (not isinstance(manifest, dict) or not required <= manifest.keys()
            or not manifest.keys() <= required | {'supersedes_publication_id'}):
        raise ValueError('invalid_center_manifest_fields')
    if any(manifest[k] != v for k, v in SCOPE.items()) or manifest['season'] not in ('2022/23', '2022-23'):
        raise ValueError('unregistered_source_or_season')
    commit = manifest['upstream_commit']
    if type(manifest['bytes']) is not int or not isinstance(commit, str) or releases.get(commit) != (len(raw), digest(raw)):
        raise ValueError('unregistered_openfootball_release')
    if (manifest['bytes'], manifest['sha256']) != (len(raw), digest(raw)):
        raise ValueError('center_payload_sha256_or_length_mismatch')
    identifier(manifest['publisher_receipt_id'])
    publication_id = identifier(manifest['publication_id'])
    previous = manifest.get('supersedes_publication_id')
    if previous is not None and identifier(previous) == publication_id:
        raise ValueError('revision_cannot_reference_itself')
    source = manifest['source_published_at']
    published = manifest['publisher_received_at']
    center = time_value(manifest['center_received_at'])
    source_time = time_value(source) if source is not None else None
    publisher_time = time_value(published) if published is not None else None
    if (center > time_value(manifest['center_read_at']) or (source_time and source_time > center)
            or (publisher_time and publisher_time > center) or (source_time and publisher_time and source_time > publisher_time)):
        raise ValueError('invalid_center_or_publisher_chronology')
    return Package(raw, manifest_bytes, manifest, match_counts(raw))


def key_for(kind, identity):
    return f'{NAMESPACE}/{kind}/{digest(identity.encode())}'


def find_record(conn, kind, identity):
    key = key_for(kind, identity)
    rows = conn.execute('SELECT content_sha256, content FROM papersim.snapshots WHERE kind = %s AND source = %s',
                        (f'shared_openfootball_{kind}_v1', key)).fetchall()
    if not rows:
        return None
    if len(rows) != 1 or digest(bytes(rows[0][1])) != rows[0][0]:
        raise ValueError('local_receipt_identity_conflict')
    record = json.loads(bytes(rows[0][1]))
    if (record['namespace'], record['key']) != (NAMESPACE, key):
        raise ValueError('local_receipt_scope_conflict')
    return record['document']


def append_record(conn, kind, identity, doc, now):
    key = key_for(kind, identity)
    raw = encoded({'namespace': NAMESPACE, 'key': key, 'document': doc})
    saved = snapshots.register_snapshot(conn, snapshots.SnapshotRegistration(raw, f'shared_openfootball_{kind}_v1', key, now))
    if saved['kind'] != f'shared_openfootball_{kind}_v1' or saved['source'] != key:
        raise ValueError('local_receipt_scope_conflict')


def lock_import(conn):
    conn.execute('SET TRANSACTION ISOLATION LEVEL READ COMMITTED')
    conn.execute('SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))', (NAMESPACE,))


def register_delivery(conn, package):
    """Write all byte/identity evidence together. A repeated read preserves the original Alpha clock."""
    m = package.manifest
    publication_id = m['publication_id']
    manifest_hash = digest(package.manifest_bytes)
    observation_id = m['publisher_receipt_id']
    with conn.transaction():
        lock_import(conn)
        now = conn.execute('SELECT clock_timestamp()').fetchone()[0].astimezone(UTC)
        if time_value(m['center_read_at']) > now:
            raise ValueError('center_readback_is_in_the_future')
        origin = find_record(conn, 'observation', observation_id)
        pub = find_record(conn, 'publication', publication_id)
        previous_id = m.get('supersedes_publication_id')
        if previous_id:
            previous = find_record(conn, 'publication', previous_id)
            if previous is None or previous['binding']['sha256'] == m['sha256']:
                raise ValueError('revision_predecessor_missing_or_same_content')
        conflict = (origin is not None and origin != package.source_observation) or (
            pub is not None and pub['binding'] != package.publication)
        if conflict:
            rejected = {'status': 'conflict', 'publication_id': publication_id, 'publisher_receipt_id': observation_id,
                        'incoming_manifest_sha256': manifest_hash, 'incoming_raw_sha256': m['sha256'],
                        'existing_origin_sha256': origin['sha256'] if origin else None,
                        'existing_publication_manifest_sha256': pub['first_manifest_sha256'] if pub else None}
            if find_record(conn, 'conflict', manifest_hash) is None:
                append_record(conn, 'conflict', manifest_hash, rejected, now)
            return rejected
        for payload, kind in ((package.raw, 'payload'), (package.manifest_bytes, 'manifest')):
            # Snapshot identity is global to the study. An older registration of the same raw bytes keeps its metadata.
            snapshots.register_snapshot(conn, snapshots.SnapshotRegistration(payload, f'shared_openfootball_{kind}_v1',
                                                                             f'{NAMESPACE}/{kind}', now))
        if origin is None:
            append_record(conn, 'observation', observation_id, package.source_observation, now)
        if pub is None:
            pub = {'binding': package.publication, 'first_manifest_sha256': manifest_hash,
                   'alpha_first_verified_at': now.isoformat()}
            append_record(conn, 'publication', publication_id, pub, now)
        if find_record(conn, 'delivery', manifest_hash) is None:
            append_record(conn, 'delivery', manifest_hash, {'publication_id': publication_id, 'manifest_sha256': manifest_hash,
                          'center_read_at': m['center_read_at'], 'alpha_verified_at': now.isoformat()}, now)
    # This clock is taken after the data transaction committed. A retry finishes a lost acknowledgement.
    with conn.transaction():
        lock_import(conn)
        now = conn.execute('SELECT clock_timestamp()').fetchone()[0].astimezone(UTC)
        # A different redelivery can also finish the first committed envelope after an interrupted acknowledgement.
        for transfer in dict.fromkeys((pub['first_manifest_sha256'], manifest_hash)):
            if find_record(conn, 'available_delivery', transfer) is None:
                append_record(conn, 'available_delivery', transfer, {'publication_id': publication_id,
                              'alpha_delivery_available_at': now.isoformat()}, now)
        if find_record(conn, 'available', publication_id) is None:
            append_record(conn, 'available', publication_id, {'publication_id': publication_id,
                          'alpha_available_at': now.isoformat(), 'manifest_sha256': pub['first_manifest_sha256']}, now)
    return {'status': 'accepted', 'publication_id': publication_id, 'delivery_manifest_sha256': manifest_hash}


def readback(conn, publication_id, *, as_of=None, delivery_sha256=None, releases=PILOT_RELEASES):
    identifier(publication_id)
    with conn.transaction():
        conn.execute('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY')
        available = find_record(conn, 'available', publication_id)
        if available is None or (as_of is not None and time_value(available['alpha_available_at']) > as_of):
            return {'status': MISSING, 'publication_id': publication_id}, None
        pub = find_record(conn, 'publication', publication_id)
        expected = delivery_sha256 or pub['first_manifest_sha256']
        delivery = find_record(conn, 'delivery', expected)
        delivery_available = find_record(conn, 'available_delivery', expected)
        if (delivery is None or delivery_available is None or delivery['publication_id'] != publication_id
                or delivery_available['publication_id'] != publication_id
                or (as_of is not None and time_value(delivery_available['alpha_delivery_available_at']) > as_of)):
            return {'status': MISSING, 'publication_id': publication_id}, None
        manifest = snapshots.read_snapshot(conn, expected)
        raw = snapshots.read_snapshot(conn, pub['binding']['sha256'])
        if manifest is None or raw is None:
            raise ValueError('missing_locally_sealed_bytes')
        package = verify_package(manifest['content'], raw['content'], expected, releases=releases)
        origin = find_record(conn, 'observation', package.manifest['publisher_receipt_id'])
        if (package.publication != pub['binding'] or origin != package.source_observation
                or available['manifest_sha256'] != pub['first_manifest_sha256']):
            raise ValueError('readback_publication_or_observation_mismatch')
        return {'status': 'verified', 'publication': package.publication, 'manifest_sha256': expected,
                'center_read_at': package.manifest['center_read_at'], 'alpha_verified_at': delivery['alpha_verified_at'],
                'alpha_first_verified_at': pub['alpha_first_verified_at'], 'alpha_available_at': available['alpha_available_at'],
                'alpha_delivery_available_at': delivery_available['alpha_delivery_available_at'],
                'counts': package.counts}, raw['content']


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_subparsers(dest='action', required=True)
    load = modes.add_parser('import')
    load.add_argument('--manifest', type=Path, required=True)
    load.add_argument('--raw', type=Path, required=True)
    load.add_argument('--manifest-sha256', required=True, help='Independently read from the center export')
    show = modes.add_parser('readback')
    show.add_argument('--publication-id', required=True)
    show.add_argument('--delivery-sha256', help='Read one subsequent delivery of the same publication')
    show.add_argument('--as-of', type=time_value, help='Only information actually available to Alpha by this UTC cutoff')
    show.add_argument('--copy-raw', type=Path, help='Write the exact source bytes to a new file')
    for command in (load, show):
        command.add_argument('--study', type=Path, default=STUDY)
    args = parser.parse_args(argv)
    if args.study.resolve() != STUDY.resolve():
        parser.error('the OpenFootball pilot is limited to the local Alpha research instance')
    if args.action == 'import':
        package = verify_package(args.manifest.read_bytes(), args.raw.read_bytes(), args.manifest_sha256)
        with closing(connect_managed(STUDY)) as conn:
            result = register_delivery(conn, package)
            if result['status'] == 'accepted':
                result, _ = readback(conn, result['publication_id'], delivery_sha256=result['delivery_manifest_sha256'])
    else:
        with closing(connect_managed(STUDY)) as conn:
            conn.read_only = True
            result, raw = readback(conn, args.publication_id, as_of=args.as_of, delivery_sha256=args.delivery_sha256)
        if raw is not None and args.copy_raw:
            with TemporaryDirectory(dir=args.copy_raw.parent) as directory:
                complete = Path(directory) / 'payload'
                complete.write_bytes(raw)
                os.link(complete, args.copy_raw)
    print(json.dumps(result, sort_keys=True, ensure_ascii=False, allow_nan=False))
    return 0 if result['status'] == 'verified' else 3 if result['status'] == 'conflict' else 2


if __name__ == '__main__':
    raise SystemExit(main())
