"""Compare the sealed 2026/27 Football-Data xG observations with Alpha's domestic model inputs."""

import argparse
import csv
from collections import defaultdict
from datetime import UTC, datetime
from decimal import Decimal
from hashlib import sha256
from io import StringIO
import json
from statistics import mean, median
from zoneinfo import ZoneInfo

from polymarket_alpha_lab.papersim import snapshots
from polymarket_alpha_lab.papersim.football_admission.inputs import team_key
from polymarket_alpha_lab.papersim.football_scan.clubs import _known_result
from polymarket_alpha_lab.papersim.store_psycopg import connect_managed
from tools.historical_replay.epl_production_scoring_inputs import CSV_NAMES
from tools.historical_replay.shared_openfootball_consumer import STUDY


SEASON = 2026
RECEIPTS = {
    'E0': ('epl', 'f22fa902f738ef8b509c8aff087fe68dfd107c43990aaa62f94a912c95fa309b'),
    'SP1': ('lal', '50e127bf30c7f292f2c4dbfa540ae84227cd0c9db4b4c299f3e63936641deb00'),
}
NATIVE_INPUTS = '8ac2cd5c6617833b75907fdbfa9994befc0c4eb5b34f852a6dc01fb7cc1cb2eb'
DEFINITIONS = '02b5e76154adabd534a302f7a09d4e61d1bae62d24c1bd2bb6ec4c9c2185425b'
LONDON = ZoneInfo('Europe/London')
FIELDS = {'Div', 'Date', 'Time', 'HomeTeam', 'AwayTeam', 'FTHG', 'FTAG', 'FTR', 'HxG', 'AxG'}
SPANISH_NAMES = {'Ath Bilbao': 'Athletic Club', 'Ath Madrid': 'Atlético Madrid', 'Betis': 'Real Betis',
                 'Celta': 'Celta Vigo', 'Espanol': 'Espanyol', 'La Coruna': 'Deportivo A Coruña',
                 'Santander': 'Racing Santander', 'Sociedad': 'Real Sociedad', 'Vallecano': 'Rayo Vallecano'}


def _original(connection, digest, kind, as_of):
    item = snapshots.read_snapshot(connection, digest)
    if (item is None or item['kind'] != kind or len(item['content']) != item['byte_length']
            or sha256(item['content']).hexdigest() != digest):
        raise ValueError('unverified comparison snapshot ' + digest)
    if item['fetched_at'] > as_of:
        raise ValueError('comparison snapshot received after the requested cutoff')
    return item


def _publisher_csv(connection, division, as_of):
    _, digest = RECEIPTS[division]
    receipt = _original(connection, digest, 'football_data_current_season_receipt_v1', as_of)
    data = json.loads(receipt['content'])
    url = f'https://football-data.co.uk/mmz4281/2627/{division}.csv'
    received = datetime.fromisoformat(data['received_at'])
    if ((receipt['source'], data['url'], data['method'], data['status'], data['content_type'])
            != (url, url, 'GET', 200, 'text/csv') or received != receipt['fetched_at']
            or datetime.fromisoformat(data['requested_at']) > received):
        raise ValueError('unverified Football-Data receipt')
    original = _original(connection, data['body_sha256'], 'football_data_current_season_csv_v1', as_of)
    if (original['source'], original['byte_length'], original['fetched_at']) != (url, data['bytes'], received):
        raise ValueError('Football-Data body differs from its receipt')
    return data | {'receipt_sha256': digest}, original['content']


def _games(division, raw):
    reader = csv.DictReader(StringIO(raw.decode('utf-8-sig'), newline=''))
    fields = reader.fieldnames or []
    if len(fields) != len(set(fields)) or not FIELDS <= set(fields):
        raise ValueError('missing or duplicated Football-Data fields')
    aliases = CSV_NAMES if division == 'E0' else SPANISH_NAMES
    seen = set()
    for row in reader:
        wall = datetime.strptime(row['Date'] + ' ' + row['Time'], '%d/%m/%Y %H:%M')
        kickoff = wall.replace(tzinfo=LONDON).astimezone(UTC)
        pair = tuple(team_key(aliases.get(name, name)) for name in (row['HomeTeam'], row['AwayTeam']))
        if (row['Div'] != division or wall.year - int(wall.month < 7) != SEASON
                or not all(pair) or pair[0] == pair[1] or pair in seen):
            raise ValueError('invalid or duplicate season fixture')
        seen.add(pair)
        hg, ag = int(row['FTHG']), int(row['FTAG'])
        if min(hg, ag) < 0 or row['FTR'] != ('H' if hg > ag else 'A' if ag > hg else 'D'):
            raise ValueError('inconsistent CSV full-time result')
        xg = tuple(Decimal(row[k]) if row[k] else None for k in ('HxG', 'AxG'))
        if any(v is not None and (not v.is_finite() or v < 0) for v in xg):
            raise ValueError('invalid Football-Data xG')
        yield pair, kickoff, [hg, ag], xg


def compare(division, raw, season, targets):
    calendar = defaultdict(list)
    for mid, match in season['calendar'].items():
        calendar[team_key(match['home']), team_key(match['away'])].append((mid, match))
    observed = datetime.fromisoformat(season['calendar_at'])
    excluded, target_rows, other_new, differences = [], {}, [], []
    exact_clocks = rows = both_within_rounding = 0
    tolerance = Decimal('0.005')
    for pair, kickoff, score, xg in _games(division, raw):
        rows += 1
        matches = calendar[pair]
        if len(matches) != 1:
            excluded.append({'teams': pair, 'reason': 'calendar_pair_not_unique'})
            continue
        mid, match = matches[0]
        if datetime.fromisoformat(match['kickoff']) != kickoff:
            excluded.append({'id': mid, 'teams': pair, 'reason': 'different_kickoff',
                             'csv_utc': kickoff.isoformat(), 'calendar_utc': match['kickoff']})
            continue
        exact_clocks += 1
        if None in xg:
            excluded.append({'id': mid, 'reason': 'missing_provider_xg'})
            continue
        if mid in targets:
            evidence = targets[mid]
            if (evidence['home'], evidence['away'], datetime.fromisoformat(evidence['kickoff']), evidence['score']) != (
                    match['home'], match['away'], kickoff, score):
                excluded.append({'id': mid, 'reason': 'independent_target_score_or_identity_differs'})
                continue
            target_rows[mid] = {**evidence, 'football_data_xg': [str(value) for value in xg]}
        if kickoff >= observed:
            if mid not in targets:
                other_new.append({'id': mid, 'home': match['home'], 'away': match['away'],
                                  'kickoff': match['kickoff'], 'csv_score': score})
            continue
        known = _known_result(season['results'].get(mid), match)
        if match['state'] != 'finished' or known is None or list(known[2:]) != score:
            excluded.append({'id': mid, 'reason': 'registered_score_unverified_or_different'})
            continue
        diff = [abs(left - Decimal(str(right))) for left, right in zip(xg, known[:2], strict=True)]
        differences.extend(diff)
        both_within_rounding += max(diff) <= tolerance

    return {'provider_rows': rows, 'unique_exact_calendar_matches': exact_clocks, 'target_matches': target_rows,
            'unverified_target_ids': sorted(targets.keys() - target_rows.keys()), 'other_later_matches': other_new,
            'overlap_matches': len(differences) // 2, 'team_observations': len(differences),
            'matches_both_within_0_005': both_within_rounding,
            'team_observations_within_0_005': sum(v <= tolerance for v in differences),
            'mean_absolute_xg_difference': float(round(mean(differences), 6)) if differences else None,
            'median_absolute_xg_difference': float(round(median(differences), 6)) if differences else None,
            'max_absolute_xg_difference': float(round(max(differences), 6)) if differences else None,
            'exclusions': excluded}


def report(connection, as_of):
    if as_of.utcoffset() is None:
        raise ValueError('an aware comparison cutoff is required')
    native = _original(connection, NATIVE_INPUTS, 'football_data_xg_comparison_inputs_v1', as_of)
    data = json.loads(native['content'])
    definitions = _original(connection, DEFINITIONS, 'euro_soccer_public_body_v1', as_of)
    if not all(line in definitions['content'] for line in (b'HxG = Home Team expected goals', b'AxG = Away Team expected goals')):
        raise ValueError('publisher field definitions differ')
    leagues = {}
    for division, (league, _) in RECEIPTS.items():
        receipt, raw = _publisher_csv(connection, division, as_of)
        season = data['calendars'][league]
        leagues[league] = {'receipt': receipt, 'calendar_sha256': season['calendar_sha256'],
                           'calendar_at': season['calendar_at'], 'seed_sha256': season['seed_sha256'],
                           **compare(division, raw, season, data['target_scores'][league])}
    return {'usage': 'independent_source_comparison', 'as_of_utc': as_of.astimezone(UTC).isoformat(),
            'normalized_inputs_sha256': NATIVE_INPUTS, 'normalized_inputs_read_utc': native['fetched_at'].isoformat(),
            'publisher_field_definitions_sha256': DEFINITIONS, 'leagues': leagues}


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--as-of', type=datetime.fromisoformat, default=datetime.now(UTC))
    with connect_managed(STUDY) as connection, connection.transaction():
        connection.execute('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY')
        print(json.dumps(report(connection, parser.parse_args().as_of), indent=2, ensure_ascii=False, allow_nan=False))
