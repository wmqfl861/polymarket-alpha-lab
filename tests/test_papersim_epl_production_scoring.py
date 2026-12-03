from contextlib import nullcontext
from copy import deepcopy
from datetime import UTC, datetime, timedelta
from itertools import permutations
import json
from math import log

import pytest

from polymarket_alpha_lab.papersim import gates, recalib
from polymarket_alpha_lab.papersim.optimize import dataset
from tools import wp_p4_walkforward as p4
from tools.historical_replay import epl_production_scoring as scoring
from tools.historical_replay.epl_production_scoring_inputs import bind_seasons
from tools.historical_replay.epl_production_scoring_models import round_fold


def seasons():
    clubs = ['Manchester City', 'Manchester United', *(f'Club {i}' for i in range(2, 20))]
    teams = {str(i): {'title': name} for i, name in enumerate(clubs)}

    def original(i, kickoff, home, away, week=None):
        return {'id': str(i), 'h': {'title': clubs[home]}, 'a': {'title': clubs[away]},
                'datetime': kickoff.strftime('%Y-%m-%d %H:%M:%S'), 'isResult': True,
                'goals': {'h': i % 4, 'a': (i + i // 5) % 3},
                'xG': {'h': 1 + home / 14, 'a': 1.8 - away / 25}, 'round': week}

    start = datetime(2020, 8, 8, 15, tzinfo=UTC)
    prior = [original(i, start + timedelta(hours=12 * i), h, a) for i, (h, a) in enumerate(permutations(range(20), 2))]
    current, games = [], []
    order = list(range(20))
    for week in range(1, 7):
        at = start.replace(year=2021) + timedelta(weeks=week)
        for j in range(10):
            h, a = order[j], order[-1-j]
            match = original(500 + week * 10 + j, at, h, a, week)
            current.append(match)
            homes = {'Manchester City': 'Man City', 'Manchester United': 'Man United'}
            games.append({'season': '2122', 'home': homes.get(clubs[h], clubs[h]), 'away': homes.get(clubs[a], clubs[a]),
                          'kickoff': at.isoformat(), 'score': [match['goals']['h'], match['goals']['a']],
                          'preclose': {'winner': [.3, .3, .4], 'over_2_5': [.34, .66]},
                          'close': {'winner': [.32, .32, .36], 'over_2_5': [.38, .62]}})
        order = [order[0], order[-1], *order[1:-1]]
    return {2020: {'teams': teams, 'dates': prior}, 2021: {'teams': teams, 'dates': current}}, {2021: games}


def test_future_changes_leave_ten_predictions_recalibration_and_nested_selection_unchanged():
    xg, csv = seasons()
    audit, targets = bind_seasons(xg, csv)
    game, target, reason = next(t for t in targets if t[1].matchweek == 5)
    row, = scoring.replay_rows(audit, [(game, target, reason)])
    prod, wp = (row['forecasts'][key] for key in scoring.MODELS)
    assert len(prod['variants']) == 10 and len(wp['variants']) == 9
    assert wp['selection']['inner_fold_count'] == 2
    assert len(wp['selection']['candidate_scores']) == 9
    assert target.match_id not in wp['selection']['inner_fixture_ids']
    assert row['league'] and wp['training_fixtures'] == 420
    fold = round_fold(audit, target, [target], datetime.fromisoformat(row['cutoff']))
    cfg = recalib.Config(**wp['selection']['config'])
    direct = recalib.fit(dataset.to_model_history(fold), config=cfg).predict(p4.model_fixture(target))
    assert wp['winner'] == [direct.home_win, direct.draw, direct.away_win]
    assert wp['over_2_5'] == direct.over_probability(2.5)
    changed = deepcopy(xg)
    changed_csv = deepcopy(csv)
    for i, raw in enumerate(changed[2021]['dates']):
        if raw['round'] >= 5:
            raw['xG']['h'] = 9.23
            raw['goals']['a'] = 7
            changed_csv[2021][i]['score'][1] = 7
    after, updated = bind_seasons(changed, changed_csv)
    second, = scoring.replay_rows(after, [t for t in updated if t[1].match_id == target.match_id])
    assert row['forecasts'] == second['forecasts']
    assert row['league'] == second['league']
    assert row['outcomes'] != second['outcomes']


def test_missing_round_keeps_production_and_excludes_recalibration_without_inventing_a_round():
    xg, csv = seasons()
    for game in xg[2021]['dates']:
        game.pop('round')
    audit, targets = bind_seasons(xg, csv)
    row, = scoring.replay_rows(audit, targets[35:36])
    assert len(row['forecasts']['production10']['variants']) == 10
    assert row['forecasts']['wp_p4'] == {'status': 'missing_published_matchweek'}
    assert 'wp_p4' not in row['price_gates']


def test_fixture_date_and_orientation_bind_prices_and_conflicts_remain_in_denominator():
    xg, csv = seasons()
    csv[2021][0]['kickoff'] = (datetime.fromisoformat(csv[2021][0]['kickoff']) + timedelta(days=1)).isoformat()
    csv[2021][1]['score'][0] += 1
    audit, targets = bind_seasons(xg, csv)
    excluded = [t for t in targets if t[1] is None]
    assert sorted(t[2] for t in excluded) == ['missing_or_ambiguous_fixture_identity', 'source_scores_disagree']
    assert len(audit.matches) == 380 + 58
    assert len(targets) == 60


def test_two_price_windows_use_same_direction_four_gates_and_registered_costs():
    probabilities = {'winner': [.60, .25, .15], 'over_2_5': .26}
    model = {**probabilities, 'variants': [probabilities] * 10}
    pre, close = [.65, .35], [.59, .41]
    early = scoring.direction_checks(model, 'over_2_5', pre, close, 1, 'preclose')
    late = scoring.direction_checks(model, 'over_2_5', close, close, 1, 'close')
    over, under = early
    assert not over['passes_price_checks'] and under['passes_price_checks']
    assert under['direction'] == 'under' and under['median'] == pytest.approx(.74)
    assert under['close_minus_preclose'] == pytest.approx(.06)
    assert under['close_minus_proxy_ask'] == pytest.approx(.055)
    assert under['realized'] == pytest.approx(1 - .355 - round(gates.fee_cost(.355, gates.FEE_RATE_SPORTS), 4))
    assert late[1]['gate_price'] == pytest.approx(.415)
    assert 'close_minus_preclose' not in late[1]
    winner = scoring.direction_checks(model, 'winner', [.56, .20, .24], [.51, .29, .20], 1, 'preclose')
    assert [q['direction'] for q in winner] == ['home', 'draw', 'away']
    assert [q['payout'] for q in winner] == [0, 1, 0]
    row = {'block': '2021-W36', 'model': [.26, .74], 'league': [.5, .5], 'market': pre, 'outcome': 1, 'gates': early}
    realized = scoring.realization([row], 25)
    assert realized['primary']['bets'] == 1
    assert realized['closing_movement']['favorable'] == 1
    assert realized['primary']['realized_cents']['mean'] == pytest.approx(100 * under['realized'])
    assert realized['by_entry_price'][1]['bets'] == 1
    losses = scoring.scoring([row], 25)
    assert losses['brier']['gain_vs_market']['mean'] == pytest.approx(.65**2 - .26**2)
    assert losses['log_loss']['model']['mean'] == pytest.approx(-log(.74))
    assert losses['log_loss']['model']['interval_95'] is None


def test_stopping_lines_respect_sample_sizes_and_both_strict_bounds():
    info = {'fixtures': 999, 'model': {'interval_95': [.01, .49]}}
    bets = {'bets': 299, 'realized_cents': {'interval_95': [-8, -.00001]}}
    assert scoring.stopping_lines(info, bets)['status'] == 'collect_more'
    info['fixtures'] = 1000
    both = scoring.stopping_lines(info, bets)
    assert both['L1_record_only'] and both['L1_positive_lower_bound'] and both['status'] == 'record_only'
    info['model']['interval_95'] = [0, .5]
    assert scoring.stopping_lines(info, bets)['next_fixture_count'] == 1380
    bets['bets'] = 300
    assert scoring.stopping_lines(info, bets)['L2_record_only']
    bets['realized_cents']['interval_95'] = [-.1, 0]
    assert not scoring.stopping_lines(info, bets)['L2_record_only']


def test_low_scoring_sensitivity_rejects_a_primary_pass_and_marks_missing_form():
    model = {'variants': [{'over_2_5': .57}] * 10, 'lambdas': [1.6, 1.4]}
    prices = [.495, .505]
    args = model, 'over_2_5', prices, prices, 0, 'preclose'
    over, under = scoring.direction_checks(*args, o25_hits=3)
    assert over['adjusted_edge'] == .0575 and over['passes_price_checks']
    assert over['under_risk']['flagged'] is True and over['under_risk']['passed'] is False
    assert not under['under_risk']['applicable'] and under['under_risk']['passed'] == under['passes_price_checks']
    unknown, _ = scoring.direction_checks(*args, o25_hits=None)
    assert unknown['under_risk']['passed'] is None and unknown['passes_price_checks']
    tables = scoring.realization([{'block': 'w1', 'gates': [over, under, unknown]}], 10)
    assert tables['primary']['bets'] == 2
    sensitivity = tables['under_risk_sensitivity']
    assert (sensitivity['bets'], sensitivity['unknown_directions'], sensitivity['primary_pass_excluded']) == (0, 1, 1)


def test_cli_missing_seasons_exits_without_artifacts(tmp_path, monkeypatch, capsys):
    class EmptyStore:
        read_only = False

        def transaction(self):
            return nullcontext()

        def execute(self, sql, params=None):
            assert self.read_only and (sql.startswith('SELECT') or 'READ ONLY' in sql)
            return self

        def fetchall(self):
            return []

        def close(self):
            pass

    monkeypatch.setattr(scoring, 'connect_managed', lambda study: EmptyStore())
    output = tmp_path / 'results'
    assert scoring.main(['--study', str(tmp_path), '--output', str(output)]) == 2
    assert not output.exists()
    assert json.loads(capsys.readouterr().out) == {'status': 'missing_verified_season_files', 'missing': list(range(2020, 2026)),
                                                  'available': [], 'scored': False}


def test_bound_csv_bytes_keep_preclose_close_separate_and_are_checked(tmp_path, monkeypatch):
    import csv
    from hashlib import sha256
    from io import StringIO
    from tools.historical_replay import epl_production_scoring_inputs as inputs

    buf = StringIO()
    writer = csv.writer(buf)
    writer.writerow(['Div', 'Date', 'Time', 'HomeTeam', 'AwayTeam', 'FTHG', 'FTAG', 'FTR',
                     *inputs.PRE_FIELDS['winner'], *inputs.PRE_FIELDS['over_2_5'],
                     *scoring.epl_scores.FIELDS['winner'], *scoring.epl_scores.FIELDS['over_2_5']])
    for a, b in permutations(range(20), 2):
        writer.writerow(['E0', '14/08/2021', '12:30', f'Club {a}', f'Club {b}', 2, 1, 'H',
                         4, 4, 2, 4, 2, 2, 4, 4, 2, 4])
    body = buf.getvalue().encode()
    source = {'url': 'https://football-data.co.uk/mmz4281/2122/E0.csv',
              'bytes': len(body), 'sha256': sha256(body).hexdigest(), 'received_at': '2026-12-01T09:21:41+00:00'}
    receipt = json.dumps(source).encode()
    receipt_hash = sha256(receipt).hexdigest()
    (tmp_path / 'sources.json').write_text(json.dumps({'2122': {**source, 'receipt_sha256': receipt_hash}}))
    snapshots = {receipt_hash: {'kind': 'epl_score_replay_csv_receipt', 'source': source['url'], 'content': receipt},
                 source['sha256']: {'content': body}}
    monkeypatch.setattr(scoring.epl_scores, 'SEASONS', ('2122',))
    monkeypatch.setattr(scoring.epl_scores, 'RESEARCH', tmp_path)
    monkeypatch.setattr(inputs.snapshots, 'read_snapshot', lambda db, key: snapshots[key])
    first, *others = inputs.csv_prices(None)[2021]
    assert len(others) == 379 and first['published_round'] is None
    assert first['kickoff'] == '2021-08-14T11:30:00+00:00'
    assert first['preclose'] == {'winner': [.25, .25, .5], 'over_2_5': [1/3, 2/3]}
    assert first['close'] == {'winner': [.5, .25, .25], 'over_2_5': [2/3, 1/3]}
    class Center:
        def manifest(self, *pin):
            return {'files': [{'path': '2122/E0.csv', 'receipt_id': 'research/' + receipt_hash,
                               'bytes': len(body), 'sha256': source['sha256'], 'publisher_received_at': source['received_at']}]}

        def read(self, _manifest, selected):
            assert [r['path'] for r in selected] == ['2122/E0.csv']
            return {'2122/E0.csv': body}

    del snapshots[source['sha256']]
    assert inputs.csv_prices(None, reader=Center())[2021] == [first, *others]
    snapshots[receipt_hash]['kind'] = 'wrong_acquisition_kind'
    with pytest.raises(ValueError, match='receipt mismatch'):
        inputs.csv_prices(None, reader=Center())
    snapshots[receipt_hash]['kind'] = 'epl_score_replay_csv_receipt'
    snapshots[source['sha256']] = {}
    snapshots[source['sha256']]['content'] = body[:-2]
    with pytest.raises(ValueError, match='receipt mismatch'):
        inputs.csv_prices(None)


def test_tables_and_rows_round_trip_through_offline_cli(tmp_path, capsys):
    import gzip
    from hashlib import sha256

    xg, csv = seasons()
    audit, targets = bind_seasons(xg, csv)
    rows = scoring.replay_rows(audit, targets[21:22])
    output = tmp_path / 'published'
    scoring.publish(output, rows, {}, scoring.verified_code())
    raw = output / 'epl-production-rows.json.gz'
    report = json.loads((output / 'epl-production-scores.json').read_bytes())
    assert report['rows_sha256'] == sha256(raw.read_bytes()).hexdigest()
    assert json.loads(gzip.decompress(raw.read_bytes())) == rows
    assert scoring.main(['--summarize-rows', str(raw)]) == 0
    recomputed = json.loads(capsys.readouterr().out)
    assert recomputed['models'] == report['models']
    for model in scoring.MODELS:
        market = report['models'][model]['over_2_5']
        assert market['preclose']['paired_scores']['brier']['model']['n'] == 1
        assert market['preclose']['by_season']['2122'] == market['preclose']['paired_scores']
        assert market['close']['information']['fixtures'] == 1
        assert market['stopping_lines']['L1_measurable'] is False
    with pytest.raises(FileExistsError):
        scoring.publish(output, rows, {}, scoring.verified_code())
