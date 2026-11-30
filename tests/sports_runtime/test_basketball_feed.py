import json
from datetime import UTC, datetime, timedelta
from urllib.parse import parse_qs, urlsplit
from unittest.mock import patch

from polymarket_alpha_lab.papersim.basketball_scan import league_feed as scanner, models
from polymarket_alpha_lab.papersim.basketball_study import models as history, research
from polymarket_alpha_lab.papersim.sports_settlement import basketball as feed


TIP = datetime(2026, 11, 22, 20, 30, tzinfo=UTC)
FIXTURE = {
    'id': 'gamma:basketball:nba:20024157', 'sport': 'basketball', 'league': 'nba',
    'home': 'Hawks', 'away': 'Pistons', 'home_abbr': 'atl', 'away_abbr': 'det',
    'kickoff': feed.utc_iso(TIP), 'state': 'scheduled', 'base_slug': 'nba-det-atl-2026-11-22',
    'events': [{'id': '1338695', 'slug': 'nba-det-atl-2026-11-22'}], 'game_id': '20024157',
}
OFFICIAL = {
    'provider': 'espn:nba', 'id': '401910029', 'home_id': '1', 'away_id': '8', 'home_code': 'ATL', 'away_code': 'DET',
    'kickoff': FIXTURE['kickoff'], 'state': 'scheduled', 'schedule_source': feed.ESPN + '/nba/summary?event=401910029',
}
RULES = ('If the Pistons win, the market will resolve to "Pistons".\n'
         'If the Hawks win, the market will resolve to "Hawks".\n'
         'If the game is canceled, this market will resolve 50-50.\n'
         'The result will be determined based on the final score including any overtime periods.')
RAW = {
    'id': '6840919', 'conditionId': '0x' + '1' * 64, 'slug': FIXTURE['base_slug'], 'question': 'Pistons vs. Hawks',
    'gameStartTime': FIXTURE['kickoff'], 'sportsMarketType': 'moneyline', 'line': None,
    'description': RULES, 'resolutionSource': 'https://www.nba.com/',
    'outcomes': json.dumps(['Pistons', 'Hawks']), 'clobTokenIds': json.dumps(['301', '302']),
    'active': True, 'closed': False, 'archived': False, 'acceptingOrders': True, 'enableOrderBook': True,
    'feesEnabled': True, 'feeSchedule': {'exponent': 1, 'rate': 0.05, 'takerOnly': True}, 'liquidityNum': 12000,
}


def test_cursor_pages_under_gamma_identity_encoding_limit():
    def response(url, *_):
        query = parse_qs(urlsplit(url).query)
        assert int(query['limit'][0]) <= 50
        assert query['include_markets'] == ['false']
        return ({'events': [{'id': '1'}], 'next_cursor': 'test-cursor'}, TIP) if 'after_cursor' not in query else (
            {'events': [{'id': '2'}]}, TIP)

    with patch.object(scanner, '_get_safe', side_effect=response):
        events, stats = scanner._gamma_lane('28', TIP, TIP + timedelta(hours=48), lambda: TIP, float('inf'))
    assert set(events) == {'1', '2'}
    assert stats['pages'] == 2 and not stats['partial']


def test_total_requires_same_exact_line_with_or_without_definite_article():
    base = 'euroleague-besiktas-paris-2026-11-24'
    info = FIXTURE | {'base_slug': base, 'league': 'euroleague', 'home': 'Besiktas', 'away': 'Paris Basketball'}
    raw = RAW | {'sportsMarketType': 'totals', 'line': 179.5, 'slug': base + '-total-179pt5',
                 'question': 'Besiktas vs. Paris Basketball: O/U 179.5', 'outcomes': '["Over","Under"]',
                 'resolutionSource': 'https://www.euroleaguebasketball.net/euroleague/',
                 'description': 'This market will resolve to "Over" if Besiktas and Paris Basketball combine to score 180 or more points in this game.\n'
                                'If the combined total is less than 180, this market will resolve to "Under".\n'
                                'The result will be determined based on the final score including any overtime periods.'}
    market = feed._contract(info, raw, '123', base)
    assert market.line == 179.5 and market.scope == feed.EXPLICIT_OT
    assert feed._contract(info, raw | {'question': raw['question'].replace('179.5', '180.5')}, '123', base) is None
    assert feed._contract(info, raw | {'outcomes': '["Over","no"]'}, '123', base) is None
    updated = raw['description'].replace('including any overtime', 'excluding any overtime')
    assert feed._contract(info, raw | {'description': updated}, '123', base).scope == research.AMBIGUOUS_OT


def _passing_report(now):
    return {'policy_version': research.POLICY_VERSION, 'observed_at': feed.utc_iso(now), 'status': 'evaluated', 'nba_season': '2026-27',
            'nba': {'eligible_games': 100, 'retest_ready': True, 'model_version': models.NBA_VERSION,
                    'A': {'passed': True}, 'C': {'passed': True}, 'D': {'passed': True},
                    'E': {'passed': True, 'polymarket_at_bar': True}, 'B': {'passed': True},
                    'same_line_totals': {'polymarket_strict_n': 20, 'model_beats_coin': True}}}


def _model(now):
    return models.model_document(FIXTURE, OFFICIAL, models.NBA_VERSION, {
        'variant_names': list(models.nba_model.VARIANT_NAMES), 'distributions': [[8.0, 12.0, 235.5, 17.0]] * 6,
        'expected_total': 235.5, 'expected_margin': 8.0,
    }, now - timedelta(minutes=2))


def test_scope_opens_automatically_per_market_and_closes_when_gate_regresses():
    now = TIP - timedelta(minutes=28)
    market = feed._contract(FIXTURE, RAW, '1338695', FIXTURE['base_slug'])
    fixture = FIXTURE | {'model': _model(now), 'basketball_official': OFFICIAL, 'basketball_contracts': [
        market.document(), {'market_kind': 'total', 'line': 229.5, 'team_side': None, 'settlement_scope': feed.EXPLICIT_OT},
        {'market_kind': 'total', 'line': 230.5, 'team_side': None, 'settlement_scope': research.AMBIGUOUS_OT},
        {'market_kind': 'spread', 'line': 4.5, 'team_side': 'home', 'settlement_scope': feed.EXPLICIT_OT},
    ]}
    report = _passing_report(now)
    expected_ml = ('nba', 'match_winner', None, None, models.NBA_VERSION)
    expected_total = ('nba', 'total', 229.5, None, models.NBA_VERSION)
    assert scanner.approved_scopes(report, now=now, fixture=fixture) == {expected_ml, expected_total}
    report['nba']['B']['passed'] = False
    assert scanner.approved_scopes(report, now=now, fixture=fixture) == {expected_ml}
    report['nba']['E']['passed'] = False
    assert scanner.approved_scopes(report, now=now, fixture=fixture) == set()
    future = now + timedelta(hours=3)
    assert scanner.approved_scopes(_passing_report(now), now=future, fixture=fixture) == set()


def test_pre_match_news_checks_genuine_earlier_espn_availability():
    now = TIP - timedelta(minutes=27)
    earlier = OFFICIAL | {'schedule_observed_at': feed.utc_iso(TIP - timedelta(hours=2))}
    current = OFFICIAL | {'schedule_observed_at': feed.utc_iso(now)}
    payload = {'injuries': [{'team': {'id': '8'}, 'injuries': [{'date': '2026-11-22T12:00:00Z', 'athlete': {'id': '123'}, 'status': 'Out'}]}]}
    fixture = FIXTURE | {'basketball_official': current}
    baseline = feed._news_snapshot(payload, earlier, fixture)
    fixture['basketball_news_baseline'] = baseline
    live = feed._news_snapshot(payload, current, fixture)
    assert feed.validate_news_baseline(fixture, baseline) == baseline
    assert feed._lineup_check(payload, current, fixture, 't30', TIP - timedelta(minutes=30), live).concordant
    changed = {'injuries': []}
    newer = feed._news_snapshot(changed, current, fixture)
    assert not feed._lineup_check(changed, current, fixture, 't30', TIP - timedelta(minutes=30), newer).concordant
    assert feed.validate_news_baseline(fixture, baseline | {'kickoff': feed.utc_iso(now)}) is None


def test_review_returns_qualifying_nba_signal_with_scopes_and_exact_requoted_price():
    now = TIP - timedelta(minutes=28)
    model = _model(now)
    official = OFFICIAL | {'schedule_observed_at': feed.utc_iso(now)}
    earlier = OFFICIAL | {'schedule_observed_at': feed.utc_iso(TIP - timedelta(hours=2))}
    payload = {'injuries': []}
    fixture = FIXTURE | {'model': model, 'basketball_official': official}
    fixture['basketball_news_baseline'] = feed._news_snapshot(payload, earlier, fixture)
    fixture['_paper_scopes'] = frozenset({('nba', 'match_winner', None, None, models.NBA_VERSION)})
    raw = {key: val for key, val in RAW.items() if key != 'liquidityNum'}
    market = feed._contract(fixture, raw, '1338695', fixture['base_slug'])
    asks = {'301': .57, '302': .45}
    bids = {'301': .55, '302': .43}

    def parse(contract, opt, raw):
        return {'asks': [(asks[opt.token_id], .01), (.85, 10000)], 'bid': bids[opt.token_id], 'ask': asks[opt.token_id],
                'midpoint': (asks[opt.token_id] + bids[opt.token_id]) / 2, 'at': now, 'received': now}

    with patch.object(feed, '_fixture_markets', return_value=('scheduled', None, [market], False)), \
         patch.object(feed, '_official_summary', return_value=(official, payload)), \
         patch.object(feed, '_books', return_value={}), patch.object(feed, '_parsed_book', side_effect=parse), \
         patch.object(feed, '_market_direct', return_value=(raw, now)):
        reviewed = feed.review(fixture, now, 't30')
        forward = feed.review(fixture, now, 'forward')
        watched = feed.review(fixture | {'_paper_scopes': frozenset()}, now, 't30')
    assert watched['status'] == 'watch' and watched['signals'] == []
    assert reviewed['status'] == 'paper'
    assert len(reviewed['signals']) == 1
    signal = reviewed['signal']
    assert signal['token_id'] == '302' and signal['price'] == .45 and signal['fee_rate'] == .05
    assert signal['price_basis'] == 'best_ask' and signal['entry_price'] == signal['price']
    assert 'depth_filled_usd' not in signal
    official_side = next(item for item in forward['observations'] if item['token_id'] == signal['token_id'])
    assert official_side['entry_price'] == .85 and official_side['depth_filled_usd'] == 250
    assert 'fee_depth_or_liquidity_unverified' in official_side['reasons']
    assert signal['direct_contract_verified'] and len(signal['variants']) == 6
    assert signal['valid_until'] == feed.utc_iso(now + feed.common.BOOK_AGE)


def test_result_reconciles_overtime_and_token_before_payment():
    now = TIP + timedelta(hours=5)
    market = feed._contract(FIXTURE, RAW, '1338695', FIXTURE['base_slug'])
    submitted = market.document() | {'fixture_key': FIXTURE['id'], 'event_id': market.event_id, 'token_id': '302',
                                     'outcome': 'Hawks', 'side': 'home', 'independent_fixture': OFFICIAL}
    final = OFFICIAL | {'state': 'final', 'home_score': 122, 'away_score': 119, 'overtime': True}
    terminal = RAW | {'closed': True, 'umaResolutionStatus': 'resolved', 'closedTime': feed.utc_iso(now), 'outcomePrices': '["0","1"]'}
    with patch.object(feed, '_official_summary', return_value=(final, None)), patch.object(feed, '_market_direct', return_value=(terminal, now)):
        results = feed.result(FIXTURE, submitted, now)
        different_token = feed.result(FIXTURE, submitted | {'token_id': '301'}, now)
    assert different_token is None
    assert results['result'] == 'win' and results['evidence']['official_overtime']
    assert results['evidence']['final_total'] == 241 and results['evidence']['selected_payout'] == 1
    cancelled = final | {'state': 'cancelled'}
    split = terminal | {'outcomePrices': '["0.5","0.5"]'}
    with patch.object(feed, '_official_summary', return_value=(cancelled, None)), patch.object(feed, '_market_direct', return_value=(split, now)):
        assert feed.result(FIXTURE, submitted, now)['result'] == 'split'
    with patch.object(feed, '_official_summary', return_value=(final, None)), patch.object(feed, '_market_direct', return_value=(split, now)):
        assert feed.result(FIXTURE, submitted, now) is None


def test_result_requires_both_sources_to_confirm_a_changed_tip():
    now = TIP + timedelta(hours=10)
    revised = feed.utc_iso(TIP + timedelta(hours=4))
    market = feed._contract(FIXTURE, RAW, '1338695', FIXTURE['base_slug'])
    signal = market.document() | {'fixture_key': FIXTURE['id'], 'event_id': market.event_id, 'token_id': '302',
                                  'outcome': 'Hawks', 'side': 'home', 'independent_fixture': OFFICIAL}
    final = OFFICIAL | {'state': 'final', 'home_score': 122, 'away_score': 119, 'overtime': True, 'kickoff': revised}
    terminal = RAW | {'closed': True, 'umaResolutionStatus': 'resolved', 'closedTime': feed.utc_iso(now), 'outcomePrices': '["0","1"]'}
    with patch.object(feed, '_official_summary', return_value=(final, None)), patch.object(feed, '_market_direct', return_value=(terminal, now)):
        assert feed.result(FIXTURE, signal, now) is None
    terminal['gameStartTime'] = revised
    with patch.object(feed, '_official_summary', return_value=(final, None)), patch.object(feed, '_market_direct', return_value=(terminal, now)):
        outcome = feed.result(FIXTURE, signal, now)
    assert outcome['result'] == 'win'
    assert outcome['evidence']['settled_market_kickoff'] == revised
    assert outcome['evidence']['entry_market_kickoff'] == FIXTURE['kickoff']


def test_bbl_history_joins_official_calendar_and_preserves_official_score_on_conflict():
    now = TIP - timedelta(hours=1)
    deadline = now + timedelta(seconds=1)
    calendar = ('BEGIN:VCALENDAR\r\nX-WR-TIMEZONE:Europe/Berlin\r\n'
                'BEGIN:VEVENT\r\nUID:10cfa8ff-c401-436d-b580-92be36c2283a\r\n'
                'DTSTART:20261120T190000\r\nSUMMARY:easyCredit BBL Spiel ALBA BERLIN vs NINERS Chemnitz\r\nEND:VEVENT\r\n'
                'BEGIN:VEVENT\r\nUID:77cfa8ff-c401-436d-b580-92be36c2283a\r\n'
                'DTSTART:20261121T190000\r\nSUMMARY:easyCredit BBL Spiel MHP RIESEN Ludwigsburg vs Basketball Löwen\r\n  Braunschweig\r\nEND:VEVENT\r\n'
                'END:VCALENDAR\r\n')
    prefix = 'https://www.betexplorer.com/basketball/germany/bbl/'
    alba = prefix + 'alba-berlin-chemnitz/AA11BB22/'
    ludwigsburg = prefix + 'ludwigsburg-braunschweig/XZ11XZ22/'
    scores = '\n'.join([
        f'URL Source: {research.BBL_HISTORY_SOURCE}', 'BBL 2026/2027',
        f'| [Alba Berlin - **Chemnitz**]({alba}) | [87:91 AET]({alba}) | 1.1 | 2.5 | 20.11. |',
        f'| [**Ludwigsburg** - Basketball Braunschweig]({ludwigsburg}) | [85:75]({ludwigsburg}) | 1.1 | 2.5 | 21.11. |',
    ])
    official = {'kickoff': '2026-11-20T18:00:00Z', 'home_code': 'Alba Berlin', 'away_code': 'Chemnitz',
                'home_score': 87, 'away_score': 92}
    cache = {'europe_finals': {'bkbbl': {'12': official}}}

    def response(url, *_):
        return (calendar if url == research.BBL_CALENDAR else scores, feed.utc_iso(now))

    with patch.object(research, '_bbl_text', side_effect=response), patch.object(history, 'euro_archive', return_value=[]):
        coverage = research._bbl_training(cache, 2026, now, lambda: deadline, float('inf'))
    assert coverage['complete'] and coverage['calendar_due'] == coverage['covered'] == 2
    assert coverage['recent_official_score_discrepancies'][0]['official_score'] == [87, 92]
    assert cache['bbl_training']['fixtures'][0]['kickoff'] == '2026-11-21T18:00:00Z'
    assert cache['bbl_training']['fixtures'][0]['home_code'] == 'Ludwigsburg'


EURO_INFO = FIXTURE | {'id': 'gamma:basketball:bkeurocup:456', 'league': 'bkeurocup', 'home': 'Bonn', 'away': 'Ulm',
                       'base_slug': 'bkeurocup-bon-ulm-2026-11-22', 'events': [{'id': '234', 'slug': 'bkeurocup-bon-ulm-2026-11-22'}]}
EURO_OFFICIAL = OFFICIAL | {'provider': 'euroleague', 'id': 'U2026_142', 'season_year': 2026,
                            'home_id': 'BON', 'away_id': 'ULM', 'home_code': 'BON', 'away_code': 'ULM'}
EURO_RAW = RAW | {'sportsMarketType': 'totals', 'line': 171.5, 'slug': EURO_INFO['base_slug'] + '-total-171pt5',
                  'question': 'Bonn vs. Ulm: O/U 171.5', 'outcomes': ['Over', 'Under'],
                  'resolutionSource': 'https://www.euroleaguebasketball.net/eurocup/',
                  'description': 'This market will resolve to "Over" if Bonn and Ulm combine to score 172 or more points in this game.\n'
                                 'If the combined total is less than 172, this market will resolve to "Under".\n'
                                 'The result will be determined based on the final score including any overtime periods.'}


def _euro_data(now):
    evidence = EURO_OFFICIAL | {'schedule_source': feed._eurocup_game_url(EURO_OFFICIAL), 'schedule_observed_at': feed.utc_iso(now)}
    model = models.model_document(EURO_INFO, evidence, models.EURO_VERSION, {
        'variant_names': ['baseline', 'registered-candidate'], 'distributions': [[0, 12, 183.5, 16], [0, 12, 183.5, 16]],
        'expected_total': 183.5, 'expected_margin': 0,
    }, now - timedelta(minutes=2))
    market = feed._contract(EURO_INFO, EURO_RAW, '234', EURO_INFO['base_slug'])
    contract = market.document() | {'direct_contract_verified': True, 'direct_contract_observed_at': feed.utc_iso(now),
                                    'fixture_key': EURO_INFO['id'], 'kickoff': EURO_INFO['kickoff']}
    return EURO_INFO | {'basketball_official': evidence, 'basketball_contracts': [contract], 'model': model}, market


def test_managed_europe_requires_exact_scope_current_model_and_direct_fixture_proof():
    now = TIP - timedelta(minutes=28)
    info, _ = _euro_data(now)
    market, = info['basketball_contracts']
    scope = ('bkeurocup', 'total', 171.5, None, models.EURO_VERSION)
    wrong_scope = [(scope[0], scope[1], 172.5, None, scope[-1]), ('bkeurocup', 'spread', 171.5, None, scope[-1]),
                   ('euroleague', 'total', 171.5, None, scope[-1]), (scope[0], 'total', 171.5, 'home', scope[-1]),
                   (scope[0], 'total', 171.5, None, models.NBA_VERSION)]
    assert scanner.approved_scopes({}, now=now, fixture=info) == set()
    assert scanner.approved_scopes({}, now=now, fixture=info, managed_scopes=[scope, *wrong_scope]) == {scope}
    assert scanner.approved_scopes({}, now=now, fixture=info, managed_scopes=wrong_scope) == set()
    for changed in ({'fixture_key': 'other-fixture'}, {'direct_contract_verified': False}, {'settlement_scope': research.AMBIGUOUS_OT},
                    {'direct_contract_observed_at': feed.utc_iso(now - timedelta(hours=3))}):
        assert scanner.approved_scopes({}, now=now, fixture=info | {'basketball_contracts': [market | changed]}, managed_scopes=[scope]) == set()


def _euro_stats(*, confirmed=False, changed=False):
    return {side: {'players': [
        {'player': {'person': {'code': team + str(8 if changed and index == 5 else index)}, 'active': True,
                    'club': {'code': team}, 'season': {'code': 'U2026'}},
         'stats': {'timePlayed': 0, 'points': 0, 'startFive': bool(confirmed and index < 5)}}
        for index in range(6)]} for side, team in [('local', 'BON'), ('road', 'ULM')]}


def test_eurocup_official_team_rosters_fives_and_availability_change():
    now = TIP - timedelta(minutes=27)
    info, _ = _euro_data(now)
    official = info['basketball_official']
    source = feed._eurocup_game_url(official) + '/stats'
    early = TIP - timedelta(hours=2)
    opening = TIP - timedelta(minutes=30)
    current_stats = _euro_stats()
    registered = feed._eurocup_lineup(current_stats, official, source, now)
    live = feed._news_snapshot(registered, official, info)
    assert not feed._lineup_check(registered, official, info, 't30', opening, live).concordant
    prior = feed._eurocup_lineup(current_stats, official, source, early)
    earlier = feed._news_snapshot(prior, official, info)
    info['basketball_news_baseline'] = earlier
    assert feed.validate_news_baseline(info, earlier) == earlier
    assert feed._lineup_check(registered, official, info, 't30', opening, live).concordant
    changed = feed._eurocup_lineup(_euro_stats(changed=True), official, source, now)
    discordant = feed._lineup_check(changed, official, info, 't30', opening, feed._news_snapshot(changed, official, info))
    assert discordant.blockers == ('pregame_basketball_availability_changed',)
    confirmed = feed._eurocup_lineup(_euro_stats(confirmed=True), official, source, now)
    assert feed._lineup_check(confirmed, official, info | {'basketball_news_baseline': None}, 't30', opening,
                              feed._news_snapshot(confirmed, official, info)).concordant
    game_in_play = _euro_stats(confirmed=True)
    game_in_play['local']['players'][0]['stats']['timePlayed'] = 1
    assert feed._eurocup_lineup(game_in_play, official, source, now) is None
    assert feed._eurocup_lineup(_euro_stats(confirmed=True), official, source, TIP) is None


def test_eurocup_review_needs_live_scope_and_real_source_evidence_to_publish():
    now = TIP - timedelta(minutes=27)
    info, market = _euro_data(now)
    official = info['basketball_official']
    source = feed._eurocup_game_url(official) + '/stats'
    stats = feed._eurocup_lineup(_euro_stats(confirmed=True), official, source, now)
    scope = ('bkeurocup', 'total', 171.5, None, models.EURO_VERSION)
    info['_paper_scopes'] = {scope}
    asks = {'301': .45, '302': .57}
    bids = {'301': .43, '302': .55}

    def parse(contract, opt, raw):
        return {'asks': [(asks[opt.token_id], 1000)], 'bid': bids[opt.token_id], 'ask': asks[opt.token_id],
                'midpoint': (asks[opt.token_id] + bids[opt.token_id]) / 2, 'at': now, 'received': now}

    with patch.object(feed, '_fixture_markets', return_value=('scheduled', None, [market], False)), \
         patch.object(feed, '_official_summary', return_value=(official, stats)) as summary, \
         patch.object(feed, '_books', return_value={}), patch.object(feed, '_parsed_book', side_effect=parse), \
         patch.object(feed, '_market_direct', return_value=(EURO_RAW, now)):
        actual = feed.review(info, now, 't30')
        assert actual['status'] == 'paper' and actual['signal']['outcome'] == 'Over'
        assert actual['signal']['availability_evidence_sha256']
        assert feed.review(info | {'_paper_scopes': set()}, now, 't30')['reason_code'] == 'research_only'
        assert feed.review(info | {'basketball_contracts': []}, now, 't30')['status'] == 'watch'
        summary.return_value = (official, None)
        assert feed.review(info, now, 't30')['reason_code'] == 'basketball_availability_unavailable'
