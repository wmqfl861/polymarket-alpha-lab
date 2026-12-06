from datetime import UTC, datetime, timedelta
from hashlib import sha256

import pytest

from tools.historical_replay import football_data_xg_comparison as audit


HEADER = 'Div,Date,Time,HomeTeam,AwayTeam,FTHG,FTAG,FTR,HxG,AxG\r\n'
ROWS = ('SP1,19/08/2026,20:00,Ath Madrid,Malaga,1,0,H,0,0.61\r\n'
        'SP1,02/12/2026,20:30,Barcelona,Ath Madrid,2,1,H,2.56,0.57\r\n')


def inputs():
    previous = {'home': 'Atlético Madrid', 'away': 'Málaga', 'kickoff': '2026-08-19T19:00:00Z',
                'score': [1, 0], 'state': 'finished'}
    later = {'home': 'Barcelona', 'away': 'Atlético Madrid', 'kickoff': '2026-12-02T20:30:00Z',
             'score': [], 'state': 'scheduled'}
    season = {'calendar': {'1': previous, '2': later}, 'results': {'1': [0.0, 1.11, 1, 0]},
              'calendar_at': '2026-12-01T09:01:16Z'}
    targets = {'2': {k: later[k] for k in ('home', 'away', 'kickoff')} | {'score': [2, 1]}}
    return season, targets


def test_compares_verified_scores_and_exact_british_clocks_in_both_seasons():
    season, targets = inputs()
    result = audit.compare('SP1', (HEADER + ROWS).encode(), season, targets)
    assert result['unique_exact_calendar_matches'] == 2
    assert result['overlap_matches'] == 1 and result['team_observations'] == 2
    assert result['mean_absolute_xg_difference'] == 0.25 and result['max_absolute_xg_difference'] == 0.5
    assert result['team_observations_within_0_005'] == 1 and result['matches_both_within_0_005'] == 0
    assert result['target_matches']['2']['football_data_xg'] == ['2.56', '0.57']
    assert result['unverified_target_ids'] == [] and result['exclusions'] == []


def test_mismatched_kickoff_and_score_cannot_enter_comparison():
    season, targets = inputs()
    season['calendar']['1']['kickoff'] = '2026-08-19T19:05:00Z'
    targets['2']['score'] = [1, 1]
    result = audit.compare('SP1', (HEADER + ROWS).encode(), season, targets)
    assert result['overlap_matches'] == 0 and result['target_matches'] == {} and result['unverified_target_ids'] == ['2']
    assert [row['reason'] for row in result['exclusions']] == ['different_kickoff', 'independent_target_score_or_identity_differs']


def test_duplicate_fixtures_ambiguous_calendar_and_missing_xg():
    season, targets = inputs()
    with pytest.raises(ValueError, match='duplicate season fixture'):
        audit.compare('SP1', (HEADER + ROWS + ROWS).encode(), season, targets)
    season['calendar']['3'] = season['calendar']['1']
    missing = ROWS.replace('2.56,0.57', ',0.57')
    result = audit.compare('SP1', (HEADER + missing).encode(), season, targets)
    assert [r['reason'] for r in result['exclusions']] == ['calendar_pair_not_unique', 'missing_provider_xg']
    assert result['median_absolute_xg_difference'] is None and result['unverified_target_ids'] == ['2']


def test_requires_verified_original_bytes_and_receipt_at_requested_time(monkeypatch):
    now = datetime(2026, 12, 5, 23, 49, tzinfo=UTC)
    raw = b'original CSV bytes'
    digest = sha256(raw).hexdigest()
    stored = {'kind': 'csv', 'byte_length': len(raw), 'content': raw, 'fetched_at': now}
    monkeypatch.setattr(audit.snapshots, 'read_snapshot', lambda *args: stored)
    assert audit._original(None, digest, 'csv', now)['content'] == raw
    with pytest.raises(ValueError, match='after the requested cutoff'):
        audit._original(None, digest, 'csv', now - timedelta(microseconds=1))
    with pytest.raises(ValueError, match='unverified comparison snapshot'):
        audit._original(None, '0' * 64, 'csv', now)
