"""Archive the existing FotMob detail receipts for the ten registered development calendars."""
from __future__ import annotations

import argparse
from collections import Counter
from contextlib import closing
from datetime import datetime
from hashlib import sha256
import json
from pathlib import Path

from polymarket_alpha_lab.papersim import euro_soccer_sources as fotmob
from polymarket_alpha_lab.papersim.store_psycopg import connect_managed
from tools.historical_replay import football_development_sources as development
from tools.historical_replay import shared_history_alpha_inventory as inventory
from tools.historical_replay.shared_openfootball_consumer import STUDY

DATASET = 'alpha-fotmob-historical-match-reports'
VERSION = '20261202-development-seasons-r1'
SOURCE_MANIFEST = 'c47f2f87cc0c3b2f1eb9d3b3bc8a7d1e7392e9e356f6af323886ff1fc7db1edd'


def registered_fixtures(connection):
    registration = (development.REGISTER / 'sources.json').read_bytes()
    if sha256(registration).hexdigest() != SOURCE_MANIFEST:
        raise ValueError('development source manifest differs')
    sources = json.loads(registration)
    fixtures = {}
    for league in fotmob.LEAGUES:
        for season in development.seasons(league):
            name = development.new_five.calendar_name(league, season)
            record = sources[name]
            if record['url'] != fotmob.calendar_url(league, season):
                raise ValueError('development calendar identity differs')
            raw, received = development.read_original(connection, record)
            for fixture in fotmob.parse_calendar(league, season, raw, observed_at=received):
                if fixture.fixture_id in fixtures:
                    raise ValueError('match ID occurs in two registered calendars')
                fixtures[fixture.fixture_id] = fixture
    return fixtures


def archive(connection, destination):
    fixtures = registered_fixtures(connection)
    by_url = {fotmob.match_url(key): value for key, value in fixtures.items()}
    package = inventory.Package(destination, DATASET, VERSION, 'Alpha historical FotMob official match reports',
                                'alpha', inventory.PRIVATE)
    leagues = {(league, season): [] for league in fotmob.LEAGUES for season in development.seasons(league)}
    counts = Counter()
    # The SQL predicate selects registered request receipts before any response body is opened.
    query = """SELECT content_sha256, content, fetched_at FROM papersim.snapshots
               WHERE kind='football_retrospective_reception'
                 AND convert_from(content,'UTF8')::jsonb->>'url'=ANY(%s)
               ORDER BY content_sha256"""
    for receipt_hash, encoded, received in connection.execute(query, (list(by_url),)):
        encoded = bytes(encoded)
        receipt = json.loads(encoded)
        if (sha256(encoded).hexdigest() != receipt_hash or inventory.content_risk('receipt.json', encoded)
                or datetime.fromisoformat(receipt['received_utc']) != received):
            raise ValueError('historical source receipt differs')
        fixture = by_url[receipt['url']]
        body_hash = receipt['body_sha256']
        raw = inventory.get_blob(connection, body_hash)
        if len(raw) != receipt['byte_length']:
            raise ValueError('historical match body length differs')
        prefix = f"{fixture.league}/{fixture.season.replace('/', '-')}/{fixture.fixture_id}/{receipt_hash}"
        item = {'fixture_id': fixture.fixture_id, 'league': fixture.league, 'season': fixture.season,
                'calendar_sha256': fixture.source_sha256, 'kickoff': fixture.kickoff.isoformat(),
                'home_id': fixture.home_id, 'away_id': fixture.away_id, 'home_name': fixture.home_name,
                'away_name': fixture.away_name, 'calendar_score': fixture.score, 'phase': fixture.phase,
                'body_sha256': body_hash, 'body_bytes': len(raw), 'receipt_sha256': receipt_hash,
                'source_received_at': receipt['received_utc']}
        # A failed identity check cannot yield match facts. Preserve the disposition in the index.
        try:
            detail = fotmob.parse_history_detail(fixture, raw, observed_at=received)
        except (KeyError, TypeError, ValueError):
            item['disposition'] = 'detail_not_bound_to_calendar_and_final_score'
        else:
            item.update(home_xg=detail.home_xg, away_xg=detail.away_xg,
                        home_starter_ids=detail.home_starters, away_starter_ids=detail.away_starters)
            risk = inventory.content_risk('match.json', raw)
            if risk:
                item.update(disposition='sports_fields_only', raw_withheld_for=risk)
            else:
                item.update(disposition='original', body_path=prefix + '/body.json')
                package.blob(raw, body_hash)
                package.add(item['body_path'], 'research/response/' + receipt_hash, body_hash, len(raw), receipt['received_utc'])
        item['receipt_path'] = prefix + '/receipt.json'
        package.blob(encoded, receipt_hash)
        package.add(item['receipt_path'], 'research/receipt/' + receipt_hash, receipt_hash, len(encoded), receipt['received_utc'])
        leagues[fixture.league, fixture.season].append(item)
        counts[item['disposition']] += 1

    coverage = []
    for (league, season), records in sorted(leagues.items()):
        records.sort(key=lambda row: (row['kickoff'], row['fixture_id'], row['source_received_at'], row['receipt_sha256']))
        path = f"index/{league}/{season.replace('/', '-')}.json"
        data = inventory.json_bytes({'league': league, 'season': season, 'source_calendar_registration': SOURCE_MANIFEST,
                                     'matches': records})
        if inventory.content_risk(path, data):
            raise ValueError('season index contains a restricted field')
        digest = package.blob(data)
        package.add(path, 'alpha/season-index/' + digest, digest, len(data))
        subset = [f for f in fixtures.values() if f.league == league and f.season == season]
        coverage.append({'league': league, 'season': season, 'calendar_matches': len(subset), 'receipts': len(records),
                         'represented_match_ids': len({row['fixture_id'] for row in records}),
                         'dispositions': dict(Counter(row['disposition'] for row in records)), 'index': path})
    publication = package.finish()
    inventory.persist(destination / 'catalogs' / 'matches.json', inventory.json_bytes({'datasets': [publication]}))
    report = {'source_manifest_sha256': SOURCE_MANIFEST, 'calendar_match_ids': len(fixtures), 'coverage': coverage,
              'dispositions': dict(counts), 'publication': publication}
    inventory.persist(destination / 'evidence' / 'source-coverage.json', inventory.json_bytes(report))
    return report


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument('--output', type=Path, required=True)
    args = cli.parse_args()
    with closing(connect_managed(STUDY)) as connection, connection.transaction():
        connection.execute('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY')
        result = archive(connection, args.output)
    print(json.dumps(result, indent=2, sort_keys=True))


if __name__ == '__main__':
    main()
