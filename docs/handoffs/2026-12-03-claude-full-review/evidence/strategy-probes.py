"""Reproduce the review's synthetic cases against the pinned repository, using no network or database."""
from datetime import UTC, datetime, timedelta
from decimal import Decimal
import json
from polymarket_alpha_lab.papersim import gates, strategy_diagnostics, strategy_weekly
from polymarket_alpha_lab.papersim.football_admission import policy
from tools.historical_replay import epl_xg_asof

def probes():
    variants = [0.57] * 10
    ask = 0.50
    flagged, reason = gates.under_risk_check(kind='total', side='over', line=2.5, o25_hits=3,
                                              lambda_total=3.0, lambda_home=1.6, lambda_away=1.4)
    replay = epl_xg_asof.price_checks(variants, ask)
    live = gates.evaluate_candidate({'model_median':variants[0], 'qs_variants':variants},
                                    [(ask, gates.DEFAULT_NOTIONAL_USD/ask)],
                                    fee_rate=gates.FEE_RATE_SPORTS, under_risk=flagged)
    assert flagged and all(replay['checks'].values()) and not live.checks['exec>=+8c']
    assert live.exec_edge_haircut == replay['adjusted_edge'] == 0.0575
    subset = strategy_diagnostics.week_mean([('week1',-3.0)], {'week1','week2'})
    assert subset['interval_95'] == [-3.0,-3.0] and subset['valid_draws'] == 3031
    monday=datetime(2026,11,23,tzinfo=UTC)
    try:
        strategy_weekly.weekly_report([], monday, monday+timedelta(days=14))
    except ValueError as exc:
        multi_week_result=str(exc)
    else:
        raise AssertionError('expected single-week limit')
    scope=('epl','total',Decimal('2.5'),None,policy.MODEL_VERSION_SOCCER)
    assert scope in policy.EXISTING_SCOPES
    formal={'status':'not_assessable','paused':True}
    choices=policy._decisions([],{}, {scope:{}}, {scope:{}}, {scope:formal}, None, set())
    chosen=next(c for c in choices if c['scope']==policy._scope_document(scope))
    assert chosen['status']=='existing_approved' and chosen['formal_promotion']['paused']
    return {'replay_over_2_5':{'ask':ask,'median':variants[0],'recent_over_hits':3,
               'combined_expected_goals':3.0,'risk_reason':reason,'after_fees_edge':live.exec_edge_haircut,
               'all_registered_replay_price_checks':all(replay['checks'].values()),'operating_risk_price_check':live.checks['exec>=+8c']},
            'bootstrap_one_contributing_week':subset,'fourteen_days_request':multi_week_result,
            'existing_scope_with_synthetic_pause':{'scope':'EPL total 2.5','paused_field':True,
              'admission_status':chosen['status'],'existing_scopes':len(policy.EXISTING_SCOPES)}}

if __name__=='__main__':
    print(json.dumps(probes(),ensure_ascii=False,indent=2))
