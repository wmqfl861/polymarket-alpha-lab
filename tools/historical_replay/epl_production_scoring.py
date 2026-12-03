"""Score the registered, as-of EPL production and WP-P4 replay from sealed originals."""

import argparse
from collections import Counter, defaultdict
from contextlib import closing
import gzip
from hashlib import sha256
import json
from pathlib import Path
from statistics import fmean
from tempfile import TemporaryDirectory

from polymarket_alpha_lab.papersim import gates, soccer_model, strategy_diagnostics as diagnostics
from polymarket_alpha_lab.papersim.adapters import understat
from polymarket_alpha_lab.papersim.store_psycopg import connect_managed
from tools.historical_replay import epl_scores, epl_xg_asof, epl_xg_sources
from tools.historical_replay.epl_production_scoring_inputs import bind_seasons, csv_prices
from tools.historical_replay.epl_production_scoring_models import WalkForward


REGISTRATION = 'afb28e2c0a09836a8b812bd7feb34bbe6b20d018'
MODELS = ('production10', 'wp_p4')
DIRECTIONS = {'winner': ('home', 'draw', 'away'), 'over_2_5': ('over', 'under')}
WINDOWS = ('preclose', 'close')


def vector(prediction, market):
    if market == 'winner':
        return prediction[market]
    over = prediction[market]
    return [over, 1 - over]


def direction_checks(model, market, prices, closing, outcome, window, *, o25_hits=None):
    variants = [vector(v, market) for v in model['variants']]
    checks = []
    for i, name in enumerate(DIRECTIONS[market]):
        entry = prices[i] + 0.005
        gate = epl_xg_asof.price_checks([v[i] for v in variants], entry)
        # evaluate_candidate walks and rounds the proxy to four decimal places before computing the fee.
        execution_price = gates.walk_book([(entry, gates.DEFAULT_NOTIONAL_USD / entry)]).vwap
        fee = round(gates.fee_cost(execution_price, gates.FEE_RATE_SPORTS), 4) if execution_price <= 1 else None
        quote = {'direction': name, 'price': prices[i], 'proxy_ask': entry, 'gate_price': execution_price,
                 'fee': fee, **gate, 'passes_price_checks': all(gate['checks'].values()),
                 'payout': int(outcome == i), 'realized': int(outcome == i) - execution_price - fee if fee is not None else None}
        applicable = market == 'over_2_5' and name == 'over'
        flagged = False
        if applicable:
            lambdas = model.get('lambdas')
            if o25_hits is None or lambdas is None:
                flagged = None
            else:
                home, away = lambdas
                flagged, _ = gates.under_risk_check(kind='total', side='over', o25_hits=o25_hits,
                                                   lambda_home=home, lambda_away=away, lambda_total=home + away)
        sensitivity = None if flagged is None else gate
        if flagged:
            sensitivity = epl_xg_asof.price_checks([v[i] for v in variants], entry, under_risk=True)
        quote['under_risk'] = {'applicable': applicable, 'flagged': flagged,
                               'o25_hits': o25_hits if applicable else None,
                               'lambdas': model.get('lambdas') if applicable else None,
                               'passed': all(sensitivity['checks'].values()) if sensitivity else None}
        if window == 'preclose' and closing is not None:
            quote.update(close_minus_preclose=closing[i] - prices[i], close_minus_proxy_ask=closing[i] - entry)
        checks.append(quote)
    return checks


def replay_rows(audit, targets):
    rows = []
    walk_forwards = {}
    for game, target, reason in targets:
        h, a = game['score']
        row = {**game, 'block': diagnostics.kickoff_week(game['kickoff']), 'binding': reason or 'matched',
               'outcomes': {'winner': 0 if h > a else 1 if h == a else 2, 'over_2_5': 0 if h + a > 2.5 else 1},
               'forecasts': {}, 'price_gates': {}}
        rows.append(row)
        if target is None:
            continue
        raw = epl_xg_asof.forecast(audit, target)
        if target.season not in walk_forwards:
            walk_forwards[target.season] = WalkForward(audit, target.season)
        recalibrated = walk_forwards[target.season].predict(target)
        baseline = raw.get('league')
        if baseline is None:
            fold, _ = epl_xg_asof.fixture_inputs(audit, target)
            if fold.train:
                outputs = soccer_model.variant_outputs(fmean(m.home_goals for m in fold.train),
                                                      fmean(m.away_goals for m in fold.train))
                baseline = {'winner': [outputs.home_win, outputs.draw, outputs.away_win],
                            'over_2_5': soccer_model.over_probability(outputs, 2.5)}
        if raw['status'] == 'available' and len(raw['variants']) != 10:
            raise ValueError(f'Incomplete production envelope for {target.match_id}')
        row.update(cutoff=raw['cutoff'], source_match_id=target.source_match_id, match_id=target.match_id,
                   xg_home=target.home_team, xg_away=target.away_team, league=baseline,
                   forecasts={'production10': raw, 'wp_p4': recalibrated})
        for name, model in row['forecasts'].items():
            if model['status'] != 'available':
                continue
            row['price_gates'][name] = {
                window: {market: direction_checks(model, market, prices, row['close'][market], row['outcomes'][market],
                                                  window, o25_hits=raw['o25_hits'])
                         for market, prices in row[window].items() if prices is not None} for window in WINDOWS}
    return rows


def observations(rows, name, market, window):
    for r in rows:
        model = r['forecasts'].get(name, {})
        if model.get('status') != 'available' or r[window][market] is None:
            continue
        probabilities = vector(model, market)
        mass = sum(probabilities)
        yield {'block': r['block'], 'season': r['season'], 'model': [p / mass for p in probabilities], 'market': r[window][market],
               'league': vector(r['league'], market) if r['league'] else None, 'outcome': r['outcomes'][market],
               'gates': r['price_gates'][name][window][market]}


def scoring(observed, draws):
    pairs = [row for row in observed if row['league'] is not None]
    blocks = [r['block'] for r in pairs]
    losses = {key: [epl_scores.scores(r[key], r['outcome']) for r in pairs] for key in ('model', 'market', 'league')}
    out = {}
    for metric in ('brier', 'log_loss'):
        series = {key: [loss[metric] for loss in values] for key, values in losses.items()}
        for ref in ('market', 'league'):
            series[f'gain_vs_{ref}'] = [b - m for b, m in zip(series[ref], series['model'], strict=True)]
        out[metric] = {key: diagnostics.week_mean(zip(blocks, values, strict=True), blocks, draws)
                       for key, values in series.items()}
    return out


def realization(observed, draws):
    blocks = {r['block'] for r in observed}
    directions = [(row['block'], gate) for row in observed for gate in row['gates']]
    selected = [(b, g) for b, g in directions if g['passes_price_checks']]

    def summary(items):
        claimed = [(b, 100 * g['adjusted_edge']) for b, g in items]
        actual = [(b, 100 * g['realized']) for b, g in items]
        return {'bets': len(items), 'claimed_cents': diagnostics.week_mean(claimed, blocks, draws),
                'realized_cents': diagnostics.week_mean(actual, blocks, draws)}

    primary = gates.GATES['exec_edge_min']
    bands = ((gates.ENTRY_WINDOW[0], .30), (.30, .45), (.45, .55), (.55, gates.ENTRY_WINDOW[1]))
    by_minimum = {}
    for threshold in (.03, primary, .08):
        cohort = [(b, g) for b, g in directions if all(p for k, p in g['checks'].items() if k != 'net_after_haircut')
                  and g['adjusted_edge'] is not None and g['adjusted_edge'] >= threshold - gates.GATE_EPSILON]
        by_minimum[str(threshold)] = summary(cohort)
    clv = [(b, g) for b, g in selected if 'close_minus_preclose' in g]
    known = [(b, g) for b, g in directions if g['under_risk']['passed'] is not None]
    sensitivity = {'assessable_directions': len(known), 'unknown_directions': len(directions) - len(known),
                   'flagged_directions': sum(g['under_risk']['flagged'] is True for _, g in known),
                   'primary_pass_excluded': sum(g['passes_price_checks'] and not g['under_risk']['passed'] for _, g in known),
                   **summary([(b, g) for b, g in known if g['under_risk']['passed']])}
    return {'primary': summary(selected), 'under_risk_sensitivity': sensitivity, 'by_minimum_adjusted_edge': by_minimum,
            'by_entry_price': [{'lower': lo, 'upper': hi, **summary([(b, g) for b, g in selected if
                               lo <= g['gate_price'] and (g['gate_price'] < hi or g['gate_price'] == hi == gates.ENTRY_WINDOW[1])])}
                               for lo, hi in bands],
            'closing_movement': {'selected_bets': len(selected), 'paired_bets': len(clv),
                'favorable': sum(g['close_minus_preclose'] > 0 for _, g in clv),
                **{col + '_cents': diagnostics.week_mean([(b, 100 * g[col]) for b, g in clv], blocks, draws)
                   for col in ('close_minus_preclose', 'close_minus_proxy_ask')}}}


def stopping_lines(info, primary):
    n = info['fixtures']
    interval = info['model']['interval_95']
    realized = primary['realized_cents']['interval_95']
    l1 = n >= 1000 and interval is not None and interval[1] < .5
    l2 = primary['bets'] >= 300 and realized is not None and realized[1] < 0
    shadow = n >= 1000 and interval is not None and interval[0] > 0
    return {'L1_record_only': l1, 'L2_record_only': l2, 'L1_positive_lower_bound': shadow,
            'status': 'record_only' if l1 or l2 else 'shadow_calibration_eligible' if shadow else 'collect_more',
            'next_fixture_count': None if l1 or l2 or shadow else n + 380,
            'information_fixtures': n, 'preclose_bets': primary['bets'],
            'L1_measurable': n >= 1000 and interval is not None,
            'L2_measurable': primary['bets'] >= 300 and realized is not None}


def summarize(rows, *, fit_draws=400, mean_draws=4000):
    out = {}
    seasons = sorted({r['season'] for r in rows})
    for name in MODELS:
        out[name] = {}
        for market in DIRECTIONS:
            report = {}
            for window in WINDOWS:
                observed = list(observations(rows, name, market, window))
                by_season = defaultdict(list)
                for observation in observed:
                    by_season[observation['season']].append(observation)
                realization_table = realization(observed, mean_draws)
                if window == 'close':
                    realization_table.pop('closing_movement')
                report[window] = {
                    'csv_fixtures': len(rows),
                    'quotes_available': sum(r[window][market] is not None for r in rows),
                    'paired_scores': scoring(observed, mean_draws),
                    'by_season': {s: scoring(by_season[s], mean_draws) for s in seasons},
                    'information': diagnostics.information(observed, draws=fit_draws),
                    'realization': realization_table,
                }
            report['stopping_lines'] = stopping_lines(report['close']['information'], report['preclose']['realization']['primary'])
            out[name][market] = report
    missing = {model: dict(Counter(r['forecasts'].get(model, {}).get('status', r['binding']) for r in rows)) for model in MODELS}
    return {'registration': REGISTRATION, 'fixtures': len(rows), 'availability': missing, 'models': out,
            'information_bootstrap': {'draws': fit_draws, 'seed': 17}, 'mean_bootstrap': {'draws': mean_draws, 'seed': 13}}


def source_references(conn):
    references = {}
    for year in epl_xg_sources.SEASONS:
        url = understat._league_source_reference('EPL', str(year))
        record = conn.execute(
            'SELECT content, content_sha256 FROM papersim.snapshots WHERE kind = %s AND source = %s '
            'ORDER BY fetched_at, content_sha256 LIMIT 1', ('opt18_epl_xg_receipt', url),
        ).fetchone()
        receipt = json.loads(bytes(record[0]))
        references[str(year)] = {k: receipt[k] for k in ('source', 'received_utc', 'bytes', 'sha256')}
        references[str(year)]['receipt_sha256'] = record[1]
    return references


def verified_code():
    root = Path(__file__).resolve().parents[2]
    manifest = root / 'docs/paper-sim/research/full-review-20261201/epl-production-sources.json'
    expected = json.loads(manifest.read_bytes())['frozen_sha256']
    actual = {path: sha256((root / path).read_bytes()).hexdigest() for path in expected}
    if actual != expected:
        raise ValueError('Code differs from the audited frozen EPL model or gates')
    return actual


def dump(data):
    return (json.dumps(data, sort_keys=True, ensure_ascii=False, allow_nan=False, separators=(',', ':')) + '\n').encode()


def publish(directory, rows, source_manifest, frozen):
    raw = gzip.compress(dump(rows), mtime=0)
    report = summarize(rows)
    report.update(rows_sha256=sha256(raw).hexdigest(), xg_sources=source_manifest, frozen_sha256=frozen)
    with TemporaryDirectory(dir=directory.parent) as temp:
        batch = Path(temp) / 'output'
        batch.mkdir()
        (batch / 'epl-production-rows.json.gz').write_bytes(raw)
        (batch / 'epl-production-scores.json').write_bytes(dump(report))
        if directory.exists():
            raise FileExistsError('Replay output directory already exists')
        batch.rename(directory)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument('--study', type=Path, help='Managed research checkout containing the original receipts')
    mode.add_argument('--summarize-rows', type=Path, help='Rebuild the tables from the published compressed rows')
    parser.add_argument('--output', type=Path, help='New directory for both replay artifacts')
    parser.add_argument('--csv-source', choices=('center', 'study'), default='center',
                        help='Origin of the five registered odds files when scoring (default: center)')
    args = parser.parse_args(argv)
    if args.summarize_rows:
        if args.output:
            parser.error('--summarize-rows writes the tables to stdout')
        with gzip.open(args.summarize_rows, 'rt', encoding='utf-8') as reader:
            print(dump(summarize(json.load(reader))).decode(), end='')
        return 0
    if args.output is None:
        parser.error('--study requires --output')
    if args.output.exists():
        parser.error('the replay output directory already exists')
    frozen = verified_code()
    with closing(connect_managed(args.study)) as conn:
        conn.read_only = True
        # Bind the manifest, xG seasons and prices to the same immutable database view.
        with conn.transaction():
            conn.execute('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY')
            payloads, missing = epl_xg_sources.load_seasons(conn)
            if missing:
                print(json.dumps({'status': 'missing_verified_season_files', 'missing': missing,
                                  'available': sorted(payloads), 'scored': False}))
                return 2
            sources = source_references(conn)
            csv_seasons = csv_prices(conn, reader=epl_scores.HistoryReader() if args.csv_source == 'center' else None)
    audit, targets = bind_seasons(payloads, csv_seasons)
    rows = replay_rows(audit, targets)
    publish(args.output, rows, sources, frozen)
    print(json.dumps({'status': 'complete', 'csv_fixtures': len(rows)}))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
