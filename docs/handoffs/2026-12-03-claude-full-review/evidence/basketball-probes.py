"""Exercise the reviewed basketball call paths with synthetic inputs and no external I/O."""
from contextlib import ExitStack
from datetime import UTC, datetime, timedelta
import json
from unittest.mock import Mock, patch
from polymarket_alpha_lab.papersim.basketball_scan import prediction_report
from polymarket_alpha_lab.papersim.sports_settlement import college, forward, service

def tick_probe():
    now=datetime(2026,12,3,12,tzinfo=UTC)
    con=Mock()
    con.execute.return_value.fetchone.return_value={'held':True}
    fixtures=[{'phase':'forward','kickoff':now+timedelta(minutes=25),'info':{'sample':i},'forward_market_ids':[]} for i in (0,1)]
    def review(info, *args):
        if info['sample']==0:
            raise AttributeError('synthetic review failure')
        return {'state':'synthetic_result'}
    with ExitStack() as stack:
        for obj, name, value in ((service,'settle',{}),(forward,'_register',now),(forward.store,'db_now',now),(forward,'_due_fixtures',fixtures),(forward.feed,'_clock',lambda:now)):
            stack.enter_context(patch.object(obj,name,return_value=value))
        stack.enter_context(patch.object(forward.basketball,'review',side_effect=review))
        saved=stack.enter_context(patch.object(forward,'_record'))
        finals=stack.enter_context(patch.object(forward,'_due_results'))
        window=stack.enter_context(patch.object(service,'college_scan'))
        try:
            service.settle_and_collect(con,restart_key='synthetic')
        except AttributeError as exc:
            assert str(exc)=='synthetic review failure'
        else:
            raise AssertionError('expected per-fixture exception to escape')
        assert not any([saved.call_count,finals.call_count,window.call_count])
        return {'due_fixtures':2,'exception_in_first_fixture':'AttributeError','forward_writes':saved.call_count,
                'terminal_retry_queries':finals.call_count,'ncaa_window_calls':window.call_count}

def ratings_probe():
    start=college.SEED_THROUGH
    dates=[start+timedelta(days=n) for n in (1,2)]
    now=datetime.combine(dates[1]+timedelta(days=1),datetime.min.time(),tzinfo=UTC)
    registry={'version':college.VERSION,'registered_at':datetime.combine(start,datetime.min.time(),tzinfo=UTC).isoformat(),
              'leagues':{'cbb':{'through':start.isoformat(),'ratings':{}}}}
    def sample(selected):
        connection=Mock()
        header=Mock()
        header.fetchone.return_value={'payload':registry}
        rows=[{'league':'cbb','day':d,'observed_at':now,'scores':[]} for d in selected]
        connection.execute.side_effect=[header,rows]
        return sorted(prediction_report._current_college_ratings(connection,{'cbb'},now,dates[-1]))
    complete, missing=sample(dates),sample(dates[1:])
    assert complete==['cbb'] and missing==[]
    return {'league':'cbb','ratings_available_with_both_dates':bool(complete),'ratings_available_with_middle_date_missing':bool(missing)}
if __name__=='__main__':
    print(json.dumps({'basketball_tick':tick_probe(),'daily_history_gap':ratings_probe()},indent=2))
