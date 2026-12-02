"""Join sealed EPL results and prices to the enrolled Understat seasons by fixture identity."""

import csv
import json
from collections import defaultdict
from dataclasses import replace
from datetime import datetime
from hashlib import sha256
from io import StringIO

from polymarket_alpha_lab.papersim import snapshots
from polymarket_alpha_lab.papersim.optimize import dataset
from tools.historical_replay import epl_scores
from tools.historical_replay.handicap_ceiling import normalized


PRE_FIELDS = {"winner": ("AvgH", "AvgD", "AvgA"), "over_2_5": ("Avg>2.5", "Avg<2.5")}
# Fixture identity also requires an exact oriented pair and the same London calendar date.
CSV_NAMES = {
    "Leicester": "Leicester City",
    "Man City": "Manchester City", "Man United": "Manchester United", "Newcastle": "Newcastle United",
    "Nott'm Forest": "Nottingham Forest",
    "West Brom": "West Bromwich Albion",
    "Wolves": "Wolverhampton Wanderers",
}


def csv_prices(conn, *, reader=None):
    manifest = json.loads((epl_scores.RESEARCH / "sources.json").read_bytes())
    if set(manifest) != set(epl_scores.SEASONS):
        raise ValueError("Five registered CSV seasons required")
    central = epl_scores.central_season_bytes(reader, manifest) if reader is not None else None
    seasons = {}
    for code in epl_scores.SEASONS:
        source = manifest[code]
        if source['url'] != f'https://football-data.co.uk/mmz4281/{code}/E0.csv':
            raise ValueError(f"Unregistered EPL CSV URL for {code}")
        receipt = snapshots.read_snapshot(conn, source['receipt_sha256'])
        if central is None:
            raw = snapshots.read_snapshot(conn, source['sha256'])
            body = raw['content'] if raw is not None else None
        else:
            body = central[code]
        expected = {k: v for k, v in source.items() if k != 'receipt_sha256'}
        if (not receipt or receipt['kind'] != 'epl_score_replay_csv_receipt' or receipt['source'] != source['url']
                or sha256(receipt['content']).hexdigest() != source['receipt_sha256']
                or json.loads(receipt['content']) != expected or body is None
                or len(body) != source['bytes'] or sha256(body).hexdigest() != source['sha256']):
            raise ValueError(f"Original EPL CSV or receipt mismatch for {code}")
        games = epl_scores.season_games(code, body)
        originals = {(r['HomeTeam'].strip(), r['AwayTeam'].strip()): r for r in csv.DictReader(
            StringIO(body.decode('utf-8-sig')))}
        for game in games:
            row = originals[game['home'], game['away']]
            game['preclose'] = {kind: normalized(row, fields) for kind, fields in PRE_FIELDS.items()}
            game['csv_sha256'] = source['sha256']
            game['published_round'] = published_round(row)
        seasons[2000 + int(code[:2])] = games
    return seasons


def published_round(row):
    numbers = {str(row[key]).strip() for key in ('round', 'matchweek', 'Round', 'Matchweek') if row.get(key)}
    if not numbers:
        return None
    if len(numbers) != 1 or not all(x.isdigit() and 1 <= int(x) <= 38 for x in numbers):
        raise ValueError('Invalid or conflicting published EPL matchweek')
    return int(numbers.pop())


def canonical(name, roster):
    for candidate in (name, CSV_NAMES.get(name, name)):
        try:
            return dataset.canonical_team('EPL', candidate, roster)
        except ValueError:
            continue
    return None


def bind_seasons(payloads, csv_seasons):
    history, schedule, roster_rows, targets = [], [], [], []
    for year, block in sorted(payloads.items()):
        season = str(year)
        matches, _ = dataset.parse_matches(block, 'EPL', season, ())
        roster = {t['title'] for t in block['teams'].values()}
        roster_rows.extend(('EPL', season, t['title'], str(tid)) for tid, t in block['teams'].items())
        if year == 2020:
            history.extend(matches)
            continue
        by_fixture = defaultdict(list)
        for m in matches:
            by_fixture[m.home_team, m.away_team, m.kickoff.astimezone(epl_scores.LONDON).date()].append(m)
        rounds = {str(r['id']): published_round(r) for r in block['dates'] if r.get('isResult') is True}
        for csv_game in csv_seasons[year]:
            when = datetime.fromisoformat(csv_game['kickoff'])
            home, away = (canonical(csv_game[k], roster) for k in ('home', 'away'))
            found = by_fixture[home, away, when.astimezone(epl_scores.LONDON).date()]
            if len(found) != 1 or list(csv_game['score']) != [found[0].home_goals, found[0].away_goals]:
                reason = 'missing_or_ambiguous_fixture_identity' if len(found) != 1 else 'source_scores_disagree'
                targets.append((csv_game, None, reason))
                continue
            match = found[0]
            csv_round = csv_game.get('published_round')
            xg_round = rounds[match.source_match_id]
            if csv_round and xg_round and csv_round != xg_round:
                raise ValueError(f'Published matchweek conflict for {match.match_id}')
            number = csv_round or xg_round
            match = replace(match, kickoff=when, matchweek=number, schedule_match_id=match.match_id if number else None)
            if number:
                schedule.append(dataset.ScheduleFixture(match.match_id, 'EPL', season, number, when, home, away,
                                                        True, False, False))
            history.append(match)
            targets.append((csv_game, match, None))
    audit = dataset.HistoryAudit(tuple(history), tuple(schedule), (), (), tuple(roster_rows))
    return audit, sorted(targets, key=lambda item: (item[0]['kickoff'], item[0]['home'], item[0]['away']))
