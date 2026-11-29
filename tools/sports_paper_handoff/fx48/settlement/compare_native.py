"""Run the original settlement schedule and its project entry on paired, private PG18 databases."""
from contextlib import ExitStack, contextmanager, redirect_stdout
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from io import StringIO
import json
import os
from pathlib import Path
import socket
import sys
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

import pytest

from polymarket_alpha_lab.papersim import sports_paper_portfolio as ledger
from polymarket_alpha_lab.papersim import sports_paper_portfolio_store as storage
from polymarket_alpha_lab.papersim.basketball_study import book_archive
from polymarket_alpha_lab.papersim.sports_settlement import __main__ as ordinary
from polymarket_alpha_lab.papersim.sports_settlement import basketball, college, forward
from tests.test_sports_paper_cny_portfolio import quote
from tests.test_sports_paper_runtime_adoption import native as native
from tools.sports_paper_handoff.fx48.settlement.verify_source import restore_reference, verify

# Times are synthetic and identical in the two private database clones.
NOW = datetime(2026, 11, 28, 18, 30, tzinfo=UTC)
TIP = NOW - timedelta(hours=4)
UPCOMING = NOW + timedelta(minutes=25)
EXISTING = 'synthetic-sports-settlement'
DECOY = 'synthetic-other-paper-scope'
EVIDENCE_TABLES = (
    'sports_portfolio_account', 'sports_portfolio_position', 'basketball_forward_study',
    'basketball_forward_snapshot', 'basketball_forward_result', 'basketball_forward_result_retry',
    'college_basketball_day', 'college_basketball_forecast', 'paper_book_response', 'source_cache',
)


def iso(value):
    return basketball.utc_iso(value)


def fixture(league, when):
    slug = f'{league}-det-atl-{when.date()}'
    return {'id': f'{league}-synthetic-{when:%H%M}', 'league': league, 'sport': 'basketball', 'state': 'scheduled',
            'home': 'Hawks', 'away': 'Pistons', 'home_abbr': 'atl', 'away_abbr': 'det', 'kickoff': iso(when),
            'base_slug': slug, 'root_event_id': '101', 'events': [{'id': '101', 'slug': slug}]}


def market(info):
    return {
        'id': '211', 'slug': info['base_slug'], 'conditionId': '0x' + '1' * 64, 'question': 'Pistons vs. Hawks',
        'gameStartTime': info['kickoff'], 'sportsMarketType': 'moneyline', 'line': None,
        'description': ('If the Pistons win, the market will resolve to "Pistons".\n'
                        'If the Hawks win, the market will resolve to "Hawks".\n'
                        'The result is based on the final score including any overtime periods.'),
        'resolutionSource': 'https://www.nba.com/' if info['league'] == 'nba' else 'https://www.ncaa.com/',
        'outcomes': ['Pistons', 'Hawks'], 'clobTokenIds': ['401', '402'],
        'active': True, 'closed': False, 'acceptingOrders': True, 'enableOrderBook': True, 'archived': False,
        'events': info['events'], 'liquidityNum': 10000,
    }


def official(when, *, final):
    slots = []
    for side, code, team_id, name, points in [('home', 'ATL', '1', 'Hawks', 25), ('away', 'DET', '8', 'Pistons', 20)]:
        slot = {'id': team_id, 'homeAway': side,
                'team': {'id': team_id, 'abbreviation': code, 'displayName': name, 'name': name}}
        if final:
            slot.update({'score': str(points * 4), 'linescores': [{'displayValue': str(points)}] * 4})
        slots.append(slot)
    status = {'type': {'name': 'STATUS_FINAL' if final else 'STATUS_SCHEDULED',
                       'state': 'post' if final else 'pre', 'completed': final}, 'period': 4 if final else 0}
    competition = {'id': '510', 'date': iso(when), 'status': status, 'competitors': slots, 'neutralSite': False}
    return {'id': '510', 'date': iso(when), 'status': status, 'competitions': [competition],
            'season': {'type': 2, 'year': college.SEASON}}


def public_response(url, deadline, clock):
    parts = urlsplit(url)
    if parts.path.endswith('/nba/summary'):
        return {'header': official(TIP, final=True)}, clock()
    if parts.path.endswith('/markets/211'):
        terminal = market(fixture('nba', TIP)) | {
            'closed': True, 'umaResolutionStatus': 'resolved', 'closedTime': iso(TIP + timedelta(hours=3)),
            'outcomePrices': ['0', '1'],
        }
        return terminal, clock()
    if '/markets/slug/' in parts.path:
        info = fixture('cbb', UPCOMING)
        assert parts.path.endswith(info['base_slug'])
        return market(info), clock()
    if parts.path.endswith('/scoreboard'):
        league = parts.path.split('/')[-2]
        day = parse_qs(parts.query)['dates']
        wanted = [college.season_day(UPCOMING).strftime('%Y%m%d')]
        events = [official(UPCOMING, final=False)] if league == 'mens-college-basketball' and day == wanted else []
        return {'leagues': [{'slug': league}], 'events': events}, clock()
    raise AssertionError('unexpected public evidence request')


def book_response(url, *, opener, budget, now_utc):
    assert url.endswith('/books') and set(opener.tokens) == {'401', '402'}
    books = []
    received = now_utc()
    for token, ask, bid in [('401', '0.45', '0.43'), ('402', '0.57', '0.55')]:
        books.append({'asset_id': token, 'market': '0x' + '1' * 64, 'timestamp': str(int(received.timestamp()*1000)),
                       'asks': [{'price': ask, 'size': '4000'}], 'bids': [{'price': bid, 'size': '4000'}]})
    return json.dumps(books, sort_keys=True).encode(), received


def basketball_quote(conn, opened):
    info = fixture('nba', TIP)
    underlying = market(info)
    contract = basketball._contract(info, underlying, info['root_event_id'], info['base_slug'])
    assert contract is not None
    saved = basketball._espn_fixture(official(TIP, final=False))
    side = contract.options[1]
    signal = contract.document() | {'event_id': info['root_event_id'], 'token_id': side.token_id,
                                    'side': side.side, 'outcome': side.outcome, 'model_version': 'original-model',
                                    'independent_fixture': saved, 'direct_contract_verified': True, 'fixture_key': info['id']}
    return replace(quote(conn, 211, sport='basketball', observed=opened, kickoff=TIP, probability='.65', price='.45'),
                   fixture_key=info['id'], outcome=side.outcome, token_id=side.token_id, condition_id=contract.condition_id,
                   settlement_evidence={'fixture': info, 'signal': signal})


def football_contract(conn, paper, *, different_token=False):
    token = 'synthetic-nonmatching-token' if different_token else paper.token_id
    key = (paper.fixture_key, paper.fixture_revision, paper.market_id, paper.outcome, paper.kickoff)
    conn.execute('''INSERT INTO football_forward_contract
        (fixture_key,fixture_revision,market_id,outcome,kickoff,league,fixture_id,team_ids,provider_league_id,
         market_kind,side,condition_id,token_id,rule,source_url,evidence)
        VALUES (%s,%s,%s,%s,%s,'bra','7',ARRAY['1','2'],'268','match_winner','home',%s,%s,
                'regulation_90_plus_stoppage','fixture:contract','{}')''', (*key, paper.condition_id, token))
    proof = {'rule': 'regulation_90_plus_stoppage', 'token_id': token, 'condition_id': paper.condition_id}
    conn.execute('''INSERT INTO football_forward_result
        (fixture_key,fixture_revision,market_id,outcome,kickoff,model_version,observed_at,state,won,
         home_goals,away_goals,source_url,evidence) VALUES (%s,%s,%s,%s,%s,%s,%s,'resolved',false,1,2,
         'fixture:result',%s)''', (*key, paper.model_version, NOW-timedelta(hours=1), storage.jsonb(proof)))


def populate_template(conn):
    conn.execute('SET search_path = football_notify, pg_catalog')
    opened = TIP - timedelta(hours=1)
    for key in (EXISTING, DECOY):
        ledger.restart(conn, restart_key=key)
    conn.execute('UPDATE sports_portfolio_account SET started_at = %s', (opened - timedelta(days=1),))
    soccer = [quote(conn, seed, observed=opened, kickoff=TIP, probability='.65', price='.45') for seed in (10,11,12)]
    good = basketball_quote(conn, opened)
    bad = replace(good, fixture_key='synthetic-identity-refused', market_id='212')
    with patch.object(storage, 'db_now', return_value=opened):
        ledger.enter(conn, [*soccer, good, bad], restart_key=EXISTING, round_key='synthetic-round')
        ledger.enter(conn, [soccer[0]], restart_key=DECOY, round_key='synthetic-decoy-round')
    assert conn.execute('SELECT count(*) AS n FROM sports_portfolio_position').fetchone()['n'] == 6
    football_contract(conn, soccer[0])
    football_contract(conn, soccer[2], different_token=True)
    conn.execute('INSERT INTO basketball_forward_study VALUES (%s,%s,%s)', (forward.STUDY, opened, storage.jsonb({})))
    for league in ('nba','cbb'):
        info = fixture(league, UPCOMING)
        if league == 'nba':
            info = info | {'events': []}  # Published forward reviewer must preserve the missing listing as a gap.
        conn.execute('''INSERT INTO fixture (id,revision,kickoff,fixture_state,info,watch,highlight,first_seen,last_seen)
                        VALUES (%s,1,%s,'scheduled',%s,false,false,%s,%s)''',
                     (info['id'], UPCOMING, storage.jsonb(info), opened, NOW))
    cutoff = college.season_day(NOW) - timedelta(days=2)
    registry = {'version': college.VERSION, 'registered_at': iso(opened),
                'leagues': {lg: {'ratings': {'1':[30,7], '8':[20,9]}, 'through': str(cutoff)} for lg in college.LEAGUES}}
    conn.execute('INSERT INTO source_cache VALUES (%s,%s)', (college.KEY, storage.jsonb(registry)))
    conn.execute('''INSERT INTO college_basketball_forecast
        (model_version,fixture_key,revision,league,kickoff,observed_at,official_id,home_id,away_id,neutral,
         ratings_through,home_probability,source_url) VALUES (%s,%s,1,'cbb',%s,%s,'510','1','8',false,%s,.59,'fixture:board')''',
        (college.VERSION, fixture('cbb',UPCOMING)['id'],UPCOMING,opened,cutoff))
    # Already held verified historical observation, due for its official and exchange result.
    signal = good.settlement_evidence['signal']
    info = good.settlement_evidence['fixture']
    conn.execute('''INSERT INTO basketball_forward_snapshot(study_key, fixture_key, fixture_revision, league, kickoff,
                    phase, started_at, captured_at, complete, reason_code, fixture, observations)
                    VALUES (%s,%s,1,'nba',%s,'forward',%s,%s,true,'observed',%s,%s)''',
                 (forward.STUDY, info['id'], TIP, TIP-timedelta(minutes=26), TIP-timedelta(minutes=25),
                  storage.jsonb(info), storage.jsonb([signal])))


def setup_databases(connect):
    with connect() as admin:
        admin.execute('CREATE ROLE settlement_worker')
        admin.execute('CREATE DATABASE sports_inputs TEMPLATE fx50_template')
    with connect('sports_inputs') as conn:
        populate_template(conn)
        conn.execute('GRANT USAGE ON SCHEMA football_notify TO settlement_worker')
        for name, modes in ordinary.RELATIONS.items():
            conn.execute(f'GRANT {modes} ON football_notify.{name} TO settlement_worker')
        conn.execute('GRANT UPDATE (opening_cash_fen) ON sports_portfolio_account TO settlement_worker')
    with connect() as admin:
        admin.execute('CREATE DATABASE sports_original TEMPLATE sports_inputs')
        admin.execute('CREATE DATABASE sports_bare TEMPLATE sports_inputs')
        admin.execute('CREATE DATABASE sports_candidate TEMPLATE sports_inputs')


def snapshot(conn):
    return {name: conn.execute(f'SELECT to_jsonb(r) AS row FROM {name} r ORDER BY to_jsonb(r)::text').fetchall()
            for name in EVIDENCE_TABLES}


def versions(conn):
    return conn.execute('''SELECT fixture_key, restart_key, xmin::text AS revision, to_jsonb(r) AS row
                           FROM sports_portfolio_position r ORDER BY fixture_key,restart_key''').fetchall()


def run_member(connect, database, *, entry, store, feed, basket, old, tmp_path, bare=False):
    seen_books = []
    @contextmanager
    def scoped_connection(*, read_only=False):
        with connect(database) as conn:
            conn.execute('SET ROLE settlement_worker')
            conn.execute('SET search_path = football_notify, pg_catalog')
            if read_only:
                conn.execute('SET default_transaction_read_only = on')
            yield conn

    def output():
        printed = StringIO()
        with redirect_stdout(printed), patch.object(sys, 'argv', ['original', 'settle'] if old else ['ordinary']):
            entry.main()
        return printed.getvalue()

    original_parse = basket._parsed_book

    def observe_book(market, option, observed):
        raw, received = observed
        ref = getattr(raw, 'response_reference', None)
        parsed = original_parse(market, option, (dict(raw) if bare and isinstance(raw, dict) else raw, received))
        seen_books.append((option.token_id, ref, parsed['displayed_book'] if parsed else None))
        return parsed

    with ExitStack() as stack:
        stack.enter_context(patch.object(basket, '_parsed_book', side_effect=observe_book))
        stack.enter_context(patch.object(store if old else entry, 'connect' if old else 'connect_sports_paper_peer', scoped_connection))
        stack.enter_context(patch.object(store, 'db_now', return_value=NOW))
        stack.enter_context(patch.object(feed, '_clock', side_effect=lambda start: lambda: start))
        stack.enter_context(patch.object(basket, '_get_safe', side_effect=public_response))
        stack.enter_context(patch.object(feed.pm, '_fetch_bytes', side_effect=book_response))
        if not old:
            stack.enter_context(patch.object(book_archive.football_store, 'connect', scoped_connection))
        stack.enter_context(patch.object(socket, 'create_connection', side_effect=AssertionError('network disabled')))
        stack.enter_context(patch.dict(os.environ, {'PAL_PAPER_ACCOUNT_KEY':EXISTING, 'PAPERSIM_MANAGED_REPO_ROOT':str(tmp_path)}))
        with scoped_connection() as conn:
            before = versions(conn)
        reports, tables = [], []
        for _ in range(2):
            reports.append(output())
            with scoped_connection() as conn:
                tables.append(snapshot(conn))
                current = versions(conn)
            if len(reports) == 1:
                assert [r for r in before if r['restart_key']==DECOY] == [r for r in current if r['restart_key']==DECOY]
                initial_settlement = current
            else:
                assert initial_settlement == current
        with scoped_connection() as locker:
            for number in (21,24,26):
                locker.execute('SELECT pg_advisory_lock(%s,%s)', (storage.LOCK_NAMESPACE,number))
            blocked = output()
            assert all(row in blocked for row in ('another_settlement_running','"running"','college_scan_running'))
            with scoped_connection() as conn:
                assert snapshot(conn) == tables[-1]
        if not old:
            with scoped_connection(read_only=True) as conn:
                ordinary.preflight(conn, EXISTING)
            with patch.dict(os.environ, {'PAL_PAPER_ACCOUNT_KEY':'synthetic-absent'}):
                with pytest.raises(SystemExit, match='sports_settlement_failed_StoreError'):
                    output()
            with scoped_connection() as conn:
                assert snapshot(conn) == tables[-1]
    return reports, tables, blocked, sorted(seen_books, key=lambda record:record[0])


def digest(data):
    return sha256(json.dumps(data, separators=(',', ':'), sort_keys=True).encode()).hexdigest()


def test_reference_against_project(native, tmp_path, monkeypatch):
    reference = restore_reference(tmp_path / 'public')
    source = verify(reference)
    monkeypatch.syspath_prepend(str(reference))
    monkeypatch.setenv('PAL_PAPER_ACCOUNT_KEY', EXISTING)
    import basketball_feed
    import football_feed
    import football_store
    import sports_runtime

    connect, _ = native
    setup_databases(connect)
    original = run_member(connect, 'sports_original', entry=sports_runtime, store=football_store, feed=football_feed,
                          basket=basketball_feed, old=True, tmp_path=tmp_path)
    candidate = run_member(connect, 'sports_candidate', entry=ordinary, store=ordinary.service.store,
                           feed=basketball.common, basket=basketball, old=False, tmp_path=tmp_path)
    bare = run_member(connect, 'sports_bare', entry=sports_runtime, store=football_store, feed=football_feed,
                      basket=basketball_feed, old=True, tmp_path=tmp_path, bare=True)
    reports, snapshots, blocked, observed = candidate
    assert bare[:3] == candidate[:3]  # Same bytes and state when the original parser receives plain dictionaries.
    assert original[2] == blocked
    original_reports = list(map(json.loads, original[0]))
    for actual, legacy in zip(map(json.loads, reports), original_reports):
        assert actual['settlement'] == legacy['settlement']
        assert actual['basketball_observations'] == legacy['basketball_observations']
        assert legacy['college_price_window']['new_strict_prices'] == 0
        assert legacy['college_price_window']['price_gaps'] == {'two_sided_book_unverified':1}
    for run, (old_rows, new_rows) in enumerate(zip(original[1], snapshots)):
        for table in EVIDENCE_TABLES:
            if table == 'college_basketball_forecast':
                assert old_rows[table][0]['row']['market'] is None
                assert new_rows[table][0]['row']['market']
                assert old_rows[table][0]['row'] | {'market':new_rows[table][0]['row']['market']} == new_rows[table][0]['row']
            elif table == 'college_basketball_day' and run == 1:
                # The unpriced forecast re-enters college.collect and catches up the next historical days.
                assert all(row in old_rows[table] for row in new_rows[table])
                extra = [row['row'] for row in old_rows[table] if row not in new_rows[table]]
                assert len(extra) == 4 and all(row['scores'] == [] for row in extra)
            elif table == 'source_cache':
                def without_window(rows):
                    return [row for row in rows if row['row']['cache_key'] != 'basketball/college-price-window']
                assert without_window(old_rows[table]) == without_window(new_rows[table])
            else:
                assert old_rows[table] == new_rows[table]
    assert all(parsed is None for _, _, parsed in original[3])
    assert len(bare[3]) == len(observed) == 2
    for (_, ref, parsed), (_, _, unwrapped) in zip(observed, bare[3]):
        assert parsed and ref and unwrapped
        assert parsed['book_response_sha256'] == ref['book_response_sha256']
        assert parsed['book_response_index'] == ref['book_response_index']
        assert parsed['book_snapshot_sha256'] == unwrapped['book_snapshot_sha256']
        assert unwrapped['book_response_sha256'] is None

    first, second = map(json.loads, reports)
    settlement = first['settlement']
    assert settlement['due'] == 5 and settlement['outcomes'] == {'win':1,'loss':1,'awaiting_source':2}
    assert settlement['errors'] == [{'market':'212','error':'ValueError'}] and settlement['state'] == 'needs_retry'
    assert second['settlement']['due'] == 3 and second['settlement']['outcomes'] == {'awaiting_source':2}
    assert first['basketball_observations']['captured_this_run'] == {'forward':1}
    assert first['basketball_observations']['results_this_run'] == {'win':1}
    assert second['basketball_observations']['captured_this_run'] == second['basketball_observations']['results_this_run'] == {}
    assert first['college_price_window']['new_strict_prices'] == 1
    assert second['college_price_window']['state'] == 'idle'
    assert first['college_price_window']['new_forecasts'] == 0
    (response,) = snapshots[0]['paper_book_response']
    retained = response['row']
    assert sha256(bytes.fromhex(retained['raw_body'][2:])).hexdigest() == retained['response_sha256']
    assert snapshots[0]['paper_book_response'] == snapshots[1]['paper_book_response']
    original_bytes = bytes.fromhex(retained['raw_body'][2:])
    saved_books = json.loads(original_bytes)
    assert {op['asset_id'] for op in saved_books} == {'401','402'}
    for token, ref, parsed in observed:
        assert ref['book_response_sha256'] == retained['response_sha256']
        book = saved_books[ref['book_response_index']]
        assert book['asset_id'] == parsed['book_token_id'] == token
        assert book['market'] == parsed['book_condition_id']
        assert digest(book) == parsed['book_snapshot_sha256']
        assert iso(NOW) == parsed['book_observed_at']
    assert {ref['book_response_index'] for _,ref,_ in observed} == {0,1}

    settled = sorted((row['row']['sport'], row['row']['result'], row['row']['payout_fen'])
                     for row in snapshots[0]['sports_portfolio_position'] if row['row']['result'])
    assert [row[:2] for row in settled] == [('basketball','win'),('football','loss')]
    with connect() as metadata:
        version = metadata.info.server_version
    report = {'source':source, 'database_engine':version, 'fixture_databases':3,
              'complete_schedule_executions_per_entry':2, 'additional_concurrent_execution_per_entry':1,
              'bare_original_and_corrected_three_stage_stdout_bytes_equal':True,
              'bare_original_and_corrected_all_table_rows_equal_after_each_run':True,
              'historical_wrapped_and_corrected_settlement_professional_outputs_equal':True,
              'historical_wrapped_and_corrected_row_differences':['college_basketball_forecast.market','source_cache college price-window report',
                                                      'college_basketball_day catch-up on legacy retry'],
              'original_with_retention':{'new_strict_prices':0,'reason':'two_sided_book_unverified'},
              'original_with_plain_dict':{'new_strict_prices':1,'response_reference_available_to_parser':False},
              'project_with_retention':{'new_strict_prices':1,'response_reference_available_to_parser':True},
              'original_response_sha256':retained['response_sha256'],'original_response_byte_count':len(original_bytes),
              'book_metadata':[{'book_response_index':ref['book_response_index'],'book_snapshot_sha256':p['book_snapshot_sha256'],
                                'best_ask_price':p['best_ask_price'],'best_ask_size':p['best_ask_size'],'book_observed_at':p['book_observed_at']}
                               for _,ref,p in observed],
              'compared_business_tables':list(EVIDENCE_TABLES), 'ledger_rows_and_versions_preserved_by_repeat':True,
              'unrelated_scope_positions_and_versions_unchanged':True, 'missing_bound_scope_failed_before_writes':True,
              'native_dedicated_role_read_only_schema_preflight':True, 'fixture_positions_before_each_schedule':6,
              'first_settlement':settlement, 'repeat_settlement':second['settlement'],
              'settled_fixture_payouts_fen':settled, 'professional_gap_added':1, 'professional_results_added':1,
              'college_strict_price_added':1, 'college_strict_prices_on_repeat':0,
              'raw_two_sided_response_retained_and_hash_recomputed':True,
              'locks_refused_concurrent_execution_without_changes':True, 'public_external_requests':0,
              'canonical_table_hashes_after_first_run':{n:digest(values) for n,values in snapshots[0].items()},
              'source_inputs':'Synthetic official score and settlement response plus college schedule, market and two books.',
              'limits':'The independent formal promotion database and a fully observed pregame professional snapshot are outside this pair.'}
    if output := os.environ.get('SETTLEMENT_TRIAL_RECEIPT'):
        Path(output).write_text(json.dumps(report,indent=2,sort_keys=True)+'\n')
