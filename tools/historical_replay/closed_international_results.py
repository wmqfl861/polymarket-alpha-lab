"""Archive date-bounded source CSV records from Alpha's registered national-team results."""
import argparse
from collections import Counter, defaultdict
import csv
from datetime import date
from hashlib import sha256
import json
from pathlib import Path

from tools.historical_replay import shared_history_alpha_inventory as inventory

DATASET = 'alpha-international-football-results-by-year'
VERSION = '20261202-preholdout-r1'
# Earliest boundary among the two registered international optimizer schedules.
# The later complete-date suffix starts on 2025-01-01.
CUTOFF = date(2024, 3, 21)
BODY_SHA256 = '09aac809e317f3004c69720a38addb656c49ebb19f1937deab96f96e3362257a'
ELIGIBLE_SOURCE_PREFIX_SHA256 = 'fa44e39571fd34697fb29ca4bba33b7bd8c138ba3d17cea731e0889196c853b0'
HEADER = 'date,home_team,away_team,home_score,away_score,tournament,city,country,neutral'
SOURCE_URL = 'https://raw.githubusercontent.com/martj42/international_results/master/results.csv'


def archive(seed, evidence, destination):
    provenance = json.loads(evidence.read_bytes())
    if (provenance['source_sha256']['results.csv'] != BODY_SHA256
            or SOURCE_URL not in provenance['source_urls']):
        raise ValueError('international source binding differs')
    package = inventory.Package(destination, DATASET, VERSION, 'martj42 international_results/results.csv',
                                'alpha', inventory.PRIVATE)
    years, events = defaultdict(bytearray), defaultdict(Counter)
    previous = None
    with seed.open('rb') as original:
        header = original.readline()
        if header.rstrip(b'\r\n').decode('ascii') != HEADER:
            raise ValueError('source CSV header differs')
        source_check = sha256(header)
        while prefix := original.read(10):
            when = date.fromisoformat(prefix.decode('ascii'))
            if when >= CUTOFF:
                break
            if previous is not None and when < previous:
                raise ValueError('unordered international history')
            previous = when
            line = prefix + original.readline()
            row, = csv.reader([line.decode('utf-8')], strict=True)
            if (len(row) != 9 or row[0] != when.isoformat() or not all(row[1:3]) or row[1] == row[2]
                    or not all(v.isdecimal() for v in row[3:5]) or not row[5] or row[8] not in ('TRUE', 'FALSE')):
                raise ValueError('invalid historical international result')
            source_check.update(line)
            years[when.year].extend(line)
            events[when.year][row[5]] += 1
    if source_check.hexdigest() != ELIGIBLE_SOURCE_PREFIX_SHA256 or prefix != CUTOFF.isoformat().encode('ascii'):
        raise ValueError('eligible bytes differ from the registered mixed source prefix')
    if previous is None or len(years) < 2:
        raise ValueError('missing historical international results')
    covered = []
    for year, lines in sorted(years.items()):
        body = header + bytes(lines)
        path = f'results/{year}.csv'
        if inventory.content_risk(path, body):
            raise ValueError('unpublishable historical data')
        digest = package.blob(body)
        package.add(path, f'alpha/date-partition/{BODY_SHA256}/{year}', digest, len(body))
        covered.append({'year': year, 'matches': events[year].total(), 'tournaments': dict(sorted(events[year].items())),
                        'path': path, 'sha256': digest, 'bytes': len(body)})
    index = {'scope': 'Verbatim source rows partitioned by international source calendar year. The final year is partial.',
             'source_url': SOURCE_URL, 'registered_mixed_origin_sha256': BODY_SHA256, 'observed_latest_source_date': previous.isoformat(),
             'origin_catalog_aliases': ['intl/results.csv', 'round47/probe/results.csv'],
             'origin_received_utc': None, 'exclusive_through': CUTOFF.isoformat(), 'years': covered}
    encoded = inventory.json_bytes(index)
    digest = package.blob(encoded)
    package.add('index/years.json', 'alpha/international-source-year-index/' + digest, digest, len(encoded))
    publication = package.finish()
    inventory.persist(destination/'catalogs'/'international.json', inventory.json_bytes({'datasets': [publication]}))
    report = {'publication': publication, 'years_with_data': len(years), 'matches': sum(c.total() for c in events.values()),
              'tournament_labels': len(set().union(*(c.keys() for c in events.values()))), 'first_year': min(years),
              'last_date': previous.isoformat(), 'cutoff_exclusive': CUTOFF.isoformat(), 'source_sha256': BODY_SHA256}
    inventory.persist(destination/'evidence'/'coverage.json', inventory.json_bytes(report))
    return report


if __name__ == '__main__':
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument('--seed', type=Path, required=True)
    cli.add_argument('--source-metadata', type=Path, required=True)
    cli.add_argument('--output', type=Path, required=True)
    args = cli.parse_args()
    print(json.dumps(archive(args.seed, args.source_metadata, args.output), sort_keys=True))
