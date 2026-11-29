"""Recompute the published NCAA pregame observations from the retained public wire bytes."""
from contextlib import closing
from datetime import UTC, datetime
from hashlib import sha256
import argparse
import csv
import gzip
import io
import json
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from polymarket_alpha_lab.papersim import operating_sports_capture as capture
from polymarket_alpha_lab.papersim.euro_soccer_store import _encode, _NAMESPACE, _RECEIPT
from polymarket_alpha_lab.papersim.sports_capture_windows import capture_window
from polymarket_alpha_lab.papersim.store_psycopg import connect_managed


HERE = Path(__file__).resolve().parent
MANIFEST = json.loads((HERE / 'evidence.json').read_bytes())
CUTOFF = datetime.fromisoformat(MANIFEST['as_of_utc'])


def at(value):
    result = datetime.fromisoformat(value.replace('Z', '+00:00'))
    if result.utcoffset() is None:
        raise ValueError('timezone required')
    return result.astimezone(UTC)


def require(condition, label):
    if not condition:
        raise ValueError(label)


def digest(raw):
    return sha256(raw).hexdigest()


def snapshot(db, fingerprint):
    row = db.execute('SELECT content, fetched_at FROM papersim.snapshots WHERE content_sha256=%s',
                     (fingerprint,)).fetchone()
    require(row is not None and digest(bytes(row[0])) == fingerprint, 'missing or changed snapshot')
    return json.loads(bytes(row[0])), row[1]


def received(db, receipt_hash, body_hash):
    receipt, captured = snapshot(db, receipt_hash)
    require(receipt['body_sha256'] == body_hash and at(receipt['received_at']) == captured
            and at(receipt['requested_at']) <= captured <= CUTOFF, 'receipt or cutoff mismatch')
    req = receipt['request']
    require(req == capture._request(req['url'], None) and receipt['namespace'] == _NAMESPACE
            and receipt['request_key'] == _NAMESPACE + '/requests/' + digest(_encode(req)),
            'request mismatch')
    body, _ = snapshot(db, body_hash)
    return body, captured, req['url']


def official_game(scoreboard, league, game_id):
    require([r.get('slug') for r in scoreboard['leagues']] == [capture.ESPN_CODES[league]], 'ESPN league')
    exact = [r for r in scoreboard['events'] if str(r.get('id')) == game_id]
    require(len(exact) == 1 and len(exact[0]['competitions']) == 1, 'ESPN event identity')
    game = exact[0]['competitions'][0]
    require(str(game['id']) == game_id and at(exact[0]['date']) == at(game['date'])
            and game['status']['type']['state'] == 'pre' and game['neutralSite'] is True, 'pregame neutral event')
    sides = {r['homeAway']: r for r in game['competitors']}
    require(len(game['competitors']) == 2 and set(sides) == {'home', 'away'}
            and sides['home']['id'] != sides['away']['id'], 'ESPN competitor sides')
    require(all(str(r['team']['id']) == str(r['id']) for r in sides.values()), 'ESPN team identity')
    return game, {s: (r['team']['displayName'], str(r['id'])) for s, r in sides.items()}


def market_projection(event, league, spec, official, game):
    require(str(event['id']) == spec['market_event'] and str(event['gameId']) == spec['market_game']
            and event['slug'].startswith(league + '-') and at(event['startTime']) == at(game['date'])
            and event.get('active') is True and event.get('closed') is False
            and not any(event.get(s) for s in ('live', 'ended', 'cancelled', 'canceled', 'postponed')),
            'public market event at capture')
    teams = {r['ordering']: r for r in event['teams']}
    require(len(event['teams']) == 2 and set(teams) == {'home','away'}
            and teams['home']['name'] == official['away'][0] and teams['away']['name'] == official['home'][0],
            'opposite source designation')
    [moneyline] = [m for m in event['markets'] if m.get('sportsMarketType') == 'moneyline'
                   and m.get('slug') == event['slug']]
    require(moneyline.get('active') is True and moneyline.get('closed') is False
            and moneyline.get('acceptingOrders') is True and at(moneyline['gameStartTime']) == at(game['date']),
            'available same-event market')
    labels = json.loads(moneyline['outcomes'])
    tokens = json.loads(moneyline['clobTokenIds'])
    require(len(labels) == len(tokens) == 2 and len(set(tokens)) == 2
            and set(labels) == {t['name'] for t in teams.values()}, 'distinct named outcomes')
    clauses = [s.strip().replace('“', '"').replace('”', '"') for s in moneyline['description'].splitlines()
               if 'will resolve to' in s.lower() and '50-50' not in s]
    full = {f'If the {name} win, the market will resolve to "{name}".' for name in labels}
    require(event.get('resolutionSource') == moneyline.get('resolutionSource') == 'https://www.ncaa.com/',
            'recorded source is the general NCAA site')
    require(not any(event.get(k) or (event.get('eventMetadata') or {}).get(k)
                    for k in ('venue', 'neutralSite')), 'unexpected new venue evidence')
    return {'market_home': teams['home']['name'], 'market_away': teams['away']['name'],
            'market_event_id_equals_espn': str(event['gameId']) == str(game['id']),
            'matching_named_win_clauses': sorted(set(clauses) & full),
            'both_directions_have_named_terms': len(clauses) == 2 and set(clauses) == full,
            'paired_team_provider_ids_equal_espn': str(teams['home'].get('providerId')) == official['away'][1]
                                                    and str(teams['away'].get('providerId')) == official['home'][1],
            'market_rules_sha256': digest(moneyline['description'].encode()),
            'outcome_token_sha256': {x: digest(t.encode()) for x,t in zip(labels, tokens, strict=True)}}


def case(db, league, spec):
    board, calendar_at, url = received(db, spec['calendar_receipt_sha256'], spec['calendar_body_sha256'])
    require(url.startswith(capture.ESPN + '/' + capture.ESPN_CODES[league] + '/scoreboard?'), 'calendar source')
    game, official = official_game(board, league, spec['espn_event'])
    tip = at(game['date'])
    # Require a single ordered or reversed pair by full school name on this entire original calendar page.
    named = {name for name, _ in official.values()}
    rivals = [c for entry in board['events'] for c in entry.get('competitions', [])
              if at(c['date']) == tip and len(c['competitors']) == 2
              and {r['team'].get('displayName') for r in c['competitors']} == named]
    require(len(rivals) == 1, 'fixture is not unique on the original calendar')
    windows = {}
    for slot, values in spec['windows'].items():
        envelope, _ = snapshot(db, values['window_record_sha256'])
        note = envelope['document']
        require(note['league'] == league and note['slot'] == slot and at(note['kickoff']) == tip
                and note['fixture_id'] == 'operating/gamma:basketball:' + league + ':' + spec['market_game'],
                'operating capture identity')
        event, market_at, source_url = received(db, values['market_receipt_sha256'], values['market_body_sha256'])
        recorded = at(note['received_at'])
        require(source_url == capture.pm.GAMMA_EVENTS_URL + '/' + spec['market_event']
                and calendar_at <= market_at <= recorded < tip
                and capture_window(tip, market_at) == capture_window(tip, recorded) == slot,
                'market capture time or source')
        ref = {'sha256': values['market_body_sha256'], 'receipt_sha256': values['market_receipt_sha256'],
               'received_at': market_at.isoformat()}
        require(ref in note['references'], 'missing reference in the sealed capture')
        result = market_projection(event, league, spec, official, game)
        require(note['home_id'] == 'operating/' + result['market_home']
                and note['away_id'] == 'operating/' + result['market_away'], 'capture side differs from source')
        result.update(gamma_received_utc=market_at.isoformat(), window_closed_utc=recorded.isoformat(),
                      recorded_complete=note['complete'])
        windows[slot] = result
    return {'official_home': list(official['home']), 'official_away': list(official['away']),
            'neutral_on_calendar': True,'venue_id':str(game['venue']['id']), 'kickoff_utc':tip.isoformat(),
            'calendar_received_utc':calendar_at.isoformat(), 'windows':windows}


def week49(db):
    start, end = at('2026-11-30T00:00:00Z'), at('2026-12-07T00:00:00Z')
    output = {}
    for league in ('cbb','cwbb'):
        fixtures, days, markets = {}, set(), set()
        rows = db.execute('SELECT content,content_sha256 FROM papersim.snapshots WHERE kind=%s AND fetched_at<=%s',
                          (_RECEIPT, CUTOFF))
        for wire, fingerprint in rows:
            raw = bytes(wire)
            row = json.loads(raw)
            url = row['request']['url']
            calendar = url.startswith(capture.ESPN + '/' + capture.ESPN_CODES[league] + '/scoreboard?')
            market = url.startswith(capture.pm.GAMMA_EVENTS_URL + '/')
            if not (calendar or market):
                continue
            require(digest(raw) == fingerprint, 'changed receipt')
            body, when, _ = received(db, fingerprint, row['body_sha256'])
            if market:
                if (body.get('slug','').startswith(league + '-') and not body['slug'].endswith('-more-markets')
                        and body.get('startTime') and start <= at(body['startTime']) < end):
                    markets.add(str(body['id']))
                continue
            days.add(parse_qs(urlsplit(url).query)['dates'][0])
            for event in body['events']:
                for c in event['competitions']:
                    tip = at(c['date'])
                    if start <= tip < end and when < tip and c['status']['type']['state'] == 'pre':
                        k = str(c['id'])
                        val = (tip, c['neutralSite'], sorted((t['homeAway'],str(t['id'])) for t in c['competitors']))
                        require(str(event['id']) == k and at(event['date']) == tip
                                and fixtures.setdefault(k,val) == val,'W49 schedule identity disagreement')
        output[league] = {'archived_calendar_count':len(fixtures),'archived_neutral_count':sum(v[1] is True for v in fixtures.values()),
                          'archived_calendar_dates_eastern':sorted(days),'archived_gamma_count':len(markets)}
    return output


def season_files(directory):
    for league, code in [('cbb','mbb'),('cwbb','wbb')]:
        expected = MANIFEST['week49'][league]['season_projection']
        compressed = (directory / (code + '-2027.csv.gz')).read_bytes()
        raw = gzip.decompress(compressed)
        require(digest(compressed) == expected['gzip_sha256'] and digest(raw) == expected['projected_csv_sha256'],
                'season projection digest')
        fixtures = [r for r in csv.DictReader(io.StringIO(raw.decode())) if r['status_type_state'] == 'pre'
                    and r['start_date'] and at('2026-11-30T00:00:00Z') <= at(r['start_date']) < at('2026-12-07T00:00:00Z')]
        require(len({r['game_id'] for r in fixtures}) == len(fixtures) == expected['count']
                and sum(r['neutral_site'] == 'true' for r in fixtures) == expected['neutral'],'W49 projection')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--research-root', required=True, type=Path)
    parser.add_argument('--season-projections', type=Path)
    args = parser.parse_args()
    with closing(connect_managed(args.research_root)) as db:
        db.read_only = True
        with db.transaction():
            db.execute('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY')
            require(db.execute("SELECT current_setting('transaction_read_only')").fetchone() == ('on',), 'read only')
            cases = {league: case(db,league,spec) for league,spec in MANIFEST['observations'].items()}
            weeks = week49(db)
    require(cases == MANIFEST['verified_cases'], 'published W48 projections differ')
    for league,facts in weeks.items():
        require(all(MANIFEST['week49'][league][k] == v for k,v in facts.items()), 'published W49 counts differ')
    if args.season_projections is not None:
        season_files(args.season_projections)
    print('2 NCAA fixtures, 4 original pregame windows and W49 public archive counts verified')
    if args.season_projections is not None:
        print('W49 ESPN-derived season projections verified: men 363 (18 neutral), women 347 (6 neutral)')


if __name__ == '__main__':
    main()
