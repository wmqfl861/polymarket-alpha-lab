"""Replay Westerlo–RAAL using the distributed raw archive and the version-checked project model."""
import argparse
from dataclasses import replace
from datetime import datetime
import gzip
import hashlib
import json
from pathlib import Path
import subprocess
import sys

sys.dont_write_bytecode=True
root=Path(__file__).resolve().parent
parser=argparse.ArgumentParser(description=__doc__)
parser.add_argument('--repo',type=Path,required=True)
args=parser.parse_args()
pack=json.loads(gzip.decompress((root/'westerlo-originals.json.gz').read_bytes()))
game=pack['pinned_export_fixture']
pin=pack['public_export_revision']
source_file='docs/paper-sim/research/phase-zero-20261128/forward-20261129/europe-inputs.json'
publication=json.loads(subprocess.check_output(['git','-C',str(args.repo),'show',pin+':'+source_file]))
assert [x for x in publication['fixtures'] if x['fixture_id']=='5811826']==[game]
for name in ['euro_soccer_model.py','euro_soccer_sources.py','euro_soccer_team_news.py','soccer_model.py','fotmob.py','xg.py']:
    path='src/polymarket_alpha_lab/papersim/'+name
    assert (args.repo/path).read_bytes()==subprocess.check_output(['git','-C',str(args.repo),'show',pack['official_model_revision']+':'+path])
sys.path.insert(0,str(args.repo/'src'))
from polymarket_alpha_lab.papersim import euro_soccer_model as model,euro_soccer_sources as src
def moment(v):
    return datetime.fromisoformat(v)
def sha(b):
    return hashlib.sha256(b).hexdigest()
blobs={h:value.encode('utf8') for h,value in pack['blobs'].items()}
assert all(sha(v)==h for h,v in blobs.items())
def obj(h):
    return json.loads(blobs[h])
def hmap(o):
    return sha(json.dumps(o,sort_keys=True,ensure_ascii=False,separators=(',',':')).encode())
forward=game['forward']
doc=obj(forward['sealed_document_sha256'])['document']
pred=doc['forecast']
cut=moment(pred['as_of'])
gameday=moment(game['kickoff'])
assert cut<gameday
all_receipts={h:obj(h) for h in blobs if isinstance(obj(h),dict) and 'request' in obj(h) and 'body_sha256' in obj(h)}
forecast_input_refs={}
def match_input(h, when, url):
    receipt,=[a for a,r in all_receipts.items() if r['body_sha256']==h and moment(r['received_at'])==moment(when) and r['request']['url']==url]
    assert moment(all_receipts[receipt]['requested_at'])<=moment(when)<=cut
    forecast_input_refs[h]=receipt
calendar=[]
for c in doc['calendar_receipts']:
    match_input(c['sha256'],c['received_at'],src.calendar_url(doc['league'],c['season']))
    calendar.extend(src.parse_calendar(doc['league'],c['season'],blobs[c['sha256']],observed_at=moment(c['received_at'])))
fixture,=[x for x in calendar if x.fixture_id==game['fixture_id']]
assert fixture.status=='scheduled' and fixture.score is None and fixture.kickoff==gameday
recent={g.fixture_id:g for g in src.recent_fixtures(fixture,calendar,as_of=cut)}
details={}
for fid,c in doc['history_detail_receipts'].items():
    match_input(c['sha256'],c['received_at'],src.match_url(fid))
    details[fid]=src.parse_history_detail(recent[fid],blobs[c['sha256']],observed_at=moment(c['received_at']))
history=src.team_history(fixture,calendar,details,as_of=cut)
received=pred['news']['fetched_at']; news_hash,=pred['news']['source_refs']
match_input(news_hash,received,src.match_url(game['fixture_id']))
assert hmap(forecast_input_refs)==forward['forecast_input_body_and_receipt_set_sha256']
news=model.parse_prematch_news(fixture,blobs[news_hash],source_url=src.match_url(game['fixture_id']),
                                fetched_at=moment(received),registered_sha256=news_hash,as_of=cut)
reproduced=model.forecast(fixture,history,news=news,as_of=cut)
assert json.loads(json.dumps(reproduced))==pred
def win(f):
    p=f['context'] or f['baseline']
    return [p['home_win'],p['draw'],p['away_win']]
def remove_injuries(player=None):
    def restricted(team):
        retain=tuple((pid,kind) for pid,kind in team.unavailable if kind!='injury' or (player is not None and pid!=player))
        return replace(team,unavailable=retain)
    return replace(news,home=restricted(news.home),away=restricted(news.away))
def toggled(player=None):
    return win(model.forecast(fixture,history,news=remove_injuries(player),as_of=cut))
all_in=win(reproduced)
raw_lineup=obj(news_hash)['content']['lineup']
per_player=[]
for sname in ('home','away'):
    for pid,reason in getattr(news,sname).unavailable:
        original,=[a for a in raw_lineup[sname+'Team']['unavailable'] if str(a['id'])==pid]
        p0=toggled(pid); d=[100*(x-y) for x,y in zip(all_in,p0)]
        per_player.append({'team':doc[sname+'_name'],'player':original['name'],'reason':reason,
            'historical_starts':sum(pid in (getattr(detail,sname+'_starters') or ()) for detail in history if getattr(detail.fixture,sname+'_id')==doc[sname+'_id']),
            'without_only_this_injury':p0,'delta_pp':d})
raw_book=obj(forward['book_response_sha256'])
assert obj(forward['book_receipt_sha256'])['body_sha256']==forward['book_response_sha256']
mids={}
for side,contract in doc['markets']['families']['match_winner']['contracts'].items():
    quoted=contract['tokens']['yes']
    book,=[b for b in raw_book if b['asset_id']==quoted['token_id']]
    midpoint=(max(float(x['price']) for x in book['bids'] if float(x['size'])>0)+min(float(x['price']) for x in book['asks'] if float(x['size'])>0))/2
    assert abs(midpoint-quoted['midpoint'])<1e-12
    mids[side]=midpoint
market={s:m/sum(mids.values()) for s,m in mids.items()}
result=game['result']
finished=obj(result['sealed_document_sha256'])['document']
receipt=obj(result['calendar_receipt_sha256'])
assert receipt['body_sha256']==result['calendar_response_sha256'] and moment(receipt['received_at'])==moment(result['received_utc'])>gameday
final_calendar=src.parse_calendar(doc['league'],doc['season'],blobs[result['calendar_response_sha256']],observed_at=moment(result['received_utc']))
final,=[x for x in final_calendar if x.fixture_id==fixture.fixture_id]
assert final.home_id==fixture.home_id and final.away_id==fixture.away_id and final.kickoff==fixture.kickoff and list(final.score)==finished['score']==result['score']
print(json.dumps({'fixture':doc['fixture'],'source':src.match_url(game['fixture_id']),'source_sha256':news_hash,
    'source_received_at':received,'forecast_at':pred['as_of'],'news_lineup_mode':news.lineup_mode,'raw_objects_verified':len(blobs),
    'official_forecast_all_fields_match':True,'without_injuries_HDA':toggled(),'with_injuries_HDA':all_in,'market_same_window':market,
    'player_removals':per_player,'regulation_90_minute_score':result['score']},ensure_ascii=False,indent=2))
