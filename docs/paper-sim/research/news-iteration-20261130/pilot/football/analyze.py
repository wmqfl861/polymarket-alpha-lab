"""Re-score the original pregame forecasts. Only Python's standard library is needed."""
import csv
import gzip
import hashlib
import json
import math
from collections import Counter
from pathlib import Path
from statistics import mean, median

HERE = Path(__file__).resolve().parent
DIRECTIONS = ('home','draw','away')
SIDES = ('home','away')
EPS = 1e-12

def write_json(name,data):
    (HERE/name).write_text(json.dumps(data,ensure_ascii=False,indent=2,sort_keys=True)+'\n')

def win_distribution(goal_rates):
    # The registered model uses a normalized 0:10 score grid and Dixon-Coles rho = -0.1.
    lh,la=goal_rates
    rho=-0.1
    adjust={(0,0):1-lh*la*rho,(0,1):1+lh*rho,(1,0):1+la*rho,(1,1):1-rho}
    grid=[[math.exp(-lh)*lh**i/math.factorial(i)*math.exp(-la)*la**j/math.factorial(j)*max(.01,adjust.get((i,j),1)) for j in range(11)] for i in range(11)]
    total=sum(sum(row) for row in grid)
    home=sum(grid[i][j] for i in range(11) for j in range(i))/total
    draw=sum(grid[i][i] for i in range(11))/total
    return {'home':home,'draw':draw,'away':1-home-draw}

def prob(p):
    if p is None:
        return None
    return {'home':p['home_win'],'draw':p['draw'],'away':p['away_win']}

def close(a,b):
    assert max(abs(a[k]-b[k]) for k in DIRECTIONS)<EPS, (a,b)

def side_delta(history, report, count, without_injuries=False, omit_player=None):
    absent={p for p,reason in report['unavailable'] if p!=omit_player and not (without_injuries and reason=='injury')}
    expected=set(report['starters'] or [])
    if expected:
        weights=[len(set(h['starters'])&expected) for h in history]
    else:
        weights=[len(set(h['starters'])-absent) for h in history]
    if sum(w>0 for w in weights)<3 or min(weights)==max(weights):
        return (0.0,0.0)
    scale=len(weights)/sum(weights)
    # Only the history with recorded XIs receives differential weights. All other
    # games stay at one. Their contribution is already in the sealed team rates.
    return tuple(sum((scale*w-1)*h[k] for h,w in zip(history,weights))/count for k in ['attack','concede'])

def replay(row,without_injuries=False,omit_player=None):
    h,a=(side_delta(row['history'][s],row['news'][s],row['teams'][s]['matches'],without_injuries,omit_player) for s in SIDES)
    return win_distribution((row['baseline']['home_xg']+(h[0]+a[1])/2,row['baseline']['away_xg']+(a[0]+h[1])/2))

def score(distribution,outcome):
    label=outcome['label']
    return {'brier':sum((distribution[k]-int(k==label))**2 for k in DIRECTIONS),'log_loss':-math.log(distribution[label])}

def delta(a,b):
    return {k:(a[k]-b[k] if abs(a[k]-b[k])>EPS else 0.0) for k in DIRECTIONS}

def ranking_class(r):
    statuses={r['teams'][s].get('basis') for s in SIDES if r['teams'][s]['status']=='lineup_weighted'}
    if not r['context']:
        return 'baseline_only'
    if statuses=={'starting_eleven_overlap'}:
        return r['news']['lineup_mode']+'_XI'
    assert statuses=={'available_historical_starters'}
    reasons={why for s in SIDES if r['teams'][s]['status']=='lineup_weighted' for pid,why in r['news'][s]['unavailable']}
    return 'explicit_'+ '_and_'.join(sorted(reasons))

def to_summary(rows,models):
    if not rows:
        return {'n':0}
    out={'n':len(rows),'by_league':dict(Counter(r['league'] for r in rows))}
    for model in models:
        pairs=[score(r[model],r['result']) for r in rows]
        out[model]={k:mean(pair[k] for pair in pairs) for k in ('brier','log_loss')}
    return out

def shifts(rows,delta_key):
    if not rows:
        return {'n':0}
    ds=[r[delta_key] for r in rows]
    return {'n':len(rows),'mean_signed_pp':{k:100*mean(d[k] for d in ds) for k in DIRECTIONS},
            'mean_abs_pp':{k:100*mean(abs(d[k]) for d in ds) for k in DIRECTIONS},
            'median_fixture_largest_abs_pp':100*median(max(abs(d[k]) for k in DIRECTIONS) for d in ds),
            'mean_fixture_largest_abs_pp':100*mean(max(abs(d[k]) for k in DIRECTIONS) for d in ds),
            'max_abs_pp':100*max(abs(d[k]) for d in ds for k in DIRECTIONS)}

def compact_history(r,side,player):
    return [{'fixture_id':h['fixture_id'],'in_historical_starting_XI':player in h['starters'],'attack':h['attack'],'concede':h['concede'],'source_sha256':h['sha256']}
            for h in r['history'][side]]

def build_rows(observations):
    matches=[]
    people=[]
    for r in observations:
        if 'outcome' not in r:
            continue
        base=prob(r['baseline']); context=prob(r['context'])
        effective=context or base
        expected_without=replay(r,without_injuries=True)
        actual=replay(r)
        close(win_distribution((r['baseline']['home_xg'],r['baseline']['away_xg'])),base)
        close(actual,effective)
        x=delta(effective,expected_without)
        s={'fixture_id':r['id'],'league':r['league'],'home':r['home'],'away':r['away'],'slot':r['slot'],'kickoff_utc':r['kickoff'],
           'news_fetched_utc':r['news']['fetched_at'],'forecast_utc':r['forecast_as_of'],'market_utc':r['market_as_of'],
           'information_used':ranking_class(r),'lineup_mode':r['news']['lineup_mode'],'n_reported_injuries':sum(why=='injury' for side in SIDES for pid,why in r['news'][side]['unavailable']),
           'n_uncertain_statuses':sum(len(r['news'][side]['uncertain']) for side in SIDES),'base':base,'with_context':context,
           'used_prob':effective,'injury_suppressed_fixed_lineups_and_other_absences':expected_without,'market':r['market'],'result':r['outcome'],
           'context_minus_baseline':delta(effective,base),'injury_increment':x,'changed_by_injury':any(abs(v)>EPS for v in x.values()),
           'news_body_verified_in_archive':r['raw_news_body_available'],'news_body_sha256':r['news']['source_refs'][0],
           'news_url':r['source_url'],'sealed_sha256':r['sealed_document_sha256']}
        for sname in SIDES:
            side=r['news'][sname]
            for key,why in side['unavailable']:
                if why!='injury':
                    continue
                removed=replay(r,omit_player=key)
                direct=delta(effective,removed)
                named=r['people_in_same_window'].get(sname,{}).get(key,{})
                people.append({'fixture_id':r['id'],'slot':r['slot'],'side':sname,'team':r[sname],'player_id':key,
                               'name_in_same_window_original':named.get('name'),'expected_return_in_same_window_original':named.get('expected_return'),
                               'source_sha256':r['news']['source_refs'][0],'source_fetched':r['news']['fetched_at'],
                               'full_minus_without_this_report_pp':{k:v*100 for k,v in direct.items()},
                               'same_team_same_venue_historical_starts':sum(key in h['starters'] for h in r['history'][sname]),
                               'detailed_history_count':len(r['history'][sname])})
        matches.append(s)
    return matches,people

def summarize(matches,observations):
    out={}
    for slot in ['preview','forward']:
        inv=[r for r in observations if r['slot']==slot]
        rows=[r for r in matches if r['slot']==slot]
        pair=[r for r in rows if r['with_context']]
        with_market=[r for r in pair if r['market']]
        pure=[r for r in pair if r['information_used']=='explicit_injury']
        effective=[r for r in rows if r['changed_by_injury']]
        model_names=['base','used_prob','injury_suppressed_fixed_lineups_and_other_absences']
        out[slot]={'inventory':len(inv),'inventory_information':dict(Counter(ranking_class(r) for r in inv)),
             'with_published_result':len(rows),'settled_information':dict(Counter(r['information_used'] for r in rows)),
             'with_a_definitive_injury_listed_including_while_XI_used':sum(r['n_reported_injuries']>0 for r in rows),
             'with_at_least_one_uncertain_status':sum(r['n_uncertain_statuses']>0 for r in rows),
             'raw_current_body_verified':sum(r['news_body_verified_in_archive'] for r in rows),
             'roster_position_fields_used_by_model':0,'official_or_media_article_used_by_model':0,
             'scenarios_that_move_an_outcome':sum(any(abs(v)>EPS for v in r['context_minus_baseline'].values()) for r in pair),
             'injury_increment_nonzero':len(effective),'full_minus_no_context_changes_pp':shifts(pair,'context_minus_baseline'),
             'injury_increment_changes_pp_on_nonzero':shifts(effective,'injury_increment'),
             'injury_increment_changes_pp_all_settled':shifts(rows,'injury_increment'),
             'scores':{
                 'baseline_and_context_all_available':to_summary(pair,model_names),
                 'three_models_same_window_market_available':to_summary(with_market,model_names+['market']),
                 'baseline_with_context_fallback_and_market':to_summary([r for r in rows if r['market']],model_names+['market']),
                 'pure_injury_active_teams_all':to_summary(pure,model_names),
                 'pure_injury_active_teams_same_market':to_summary([r for r in pure if r['market']],model_names+['market']),
                 'nonzero_injury_increment_all':to_summary(effective,model_names),
                 'nonzero_injury_increment_same_market':to_summary([r for r in effective if r['market']],model_names+['market'])}}
    return out

def position_coverage(observations):
    confirmed = [r for r in observations if r['slot']=='forward' and r['news']['lineup_mode']=='confirmed']
    starter_facts = [r['people_in_same_window'][side][pid] for r in confirmed for side in SIDES for pid in r['news'][side]['starters']]
    injured_facts = [r['people_in_same_window'][side][pid] for r in observations if r['slot']=='forward'
                     for side in SIDES for pid,why in r['news'][side]['unavailable'] if why=='injury']
    assert all(p['list']=='unavailable' for p in injured_facts)
    return {'confirmed_XI_fixtures':len(confirmed),'current_starter_appearances':len(starter_facts),
            'current_starter_appearances_with_formation_and_usual_position':sum(p['formation_position_id'] is not None and p['role_position_id'] is not None for p in starter_facts),
            'definite_injury_player_appearances':len(injured_facts),
            'definite_injury_appearances_with_usual_position':sum(p['role_position_id'] is not None for p in injured_facts),
            'definite_injury_appearances_with_formation_position_field':sum(p['formation_position_id'] is not None for p in injured_facts),
            'registered_model_position_or_replacement_weight':False}

def row_csv(rows):
    grouped=['base','with_context','used_prob','injury_suppressed_fixed_lineups_and_other_absences','market','context_minus_baseline','injury_increment']
    header=['fixture_id','league','home','away','slot','kickoff_utc','forecast_utc','news_fetched_utc','market_utc','information_used','n_reported_injuries','n_uncertain_statuses','changed_by_injury','game_score','result_label']
    header += [model+'_'+k for model in grouped for k in DIRECTIONS]+['news_body_verified_in_archive','sealed_sha256','news_url','news_body_sha256']
    with (HERE/'matches.csv').open('w',newline='',encoding='utf-8') as f:
        w=csv.DictWriter(f,header);w.writeheader()
        for row in rows:
            v={k:row[k] for k in header if k in row};v['game_score']='-'.join(map(str,row['result']['score']));v['result_label']=row['result']['label']
            for model in grouped:
                for k in DIRECTIONS:
                    v[model+'_'+k]=(row[model] or {}).get(k)
            w.writerow(v)

def main():
    payload=json.loads(gzip.decompress((HERE/'evidence.json.gz').read_bytes()));obs=payload['observations']
    matches,people=build_rows(obs); assert len({r['fixture_id'] for r in matches})==20
    summary=summarize(matches,obs)
    summary['forward_position_field_coverage']=position_coverage(obs)
    summary['source_metadata']=payload['sources']
    summary['records']=len(matches)
    summary['unique_settled_fixtures_across_both_windows']=20
    summary['input_file_sha256']=hashlib.sha256((HERE/'evidence.json.gz').read_bytes()).hexdigest()
    summary['score_definitions']={'brier':'sum((p[k] - 1[k == observed result])^2) over home/draw/away','log_loss':'negative natural log of probability of observed result; lower is better','market':'same-window normalized YES midpoints across three match-winner contracts','injury_increment':'published actual scenario including baseline fallback minus the same forecast after removing only explicit injury flags, holding actual or prospective starting XIs and every non-injury reported absence fixed'}
    write_json('summary.json',summary)
    write_json('player-removals.json',people)
    row_csv(matches)
    print(json.dumps({slot:{'paired':summary[slot]['scores']['three_models_same_window_market_available'],'nonzero_injury':summary[slot]['injury_increment_nonzero']} for slot in ['preview','forward']},indent=2))
if __name__=='__main__':
    main()
