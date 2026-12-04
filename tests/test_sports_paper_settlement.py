"""Regression coverage for the standalone scheduled settlement and its retained market evidence."""
from datetime import UTC, datetime, timedelta
from hashlib import sha256
import json
import os
from pathlib import Path
import subprocess
import sys
from contextlib import nullcontext
from types import SimpleNamespace

import pytest

from polymarket_alpha_lab.papersim import sports_paper_portfolio as ledger
from polymarket_alpha_lab.papersim import sports_paper_portfolio_store as storage
from polymarket_alpha_lab.papersim.basketball_study.book_archive import RetainedBook
from polymarket_alpha_lab.papersim.sports_settlement import __main__ as ordinary, basketball
from tests.test_sports_paper_runtime_adoption import db as db, native as native


NOW = datetime(2026, 11, 28, tzinfo=UTC)
RAW = {'asset_id': '402', 'market': 'synthetic-condition', 'timestamp': str(int(NOW.timestamp() * 1000)),
       'asks': [{'price':'0.56', 'size':'99'}], 'bids': [{'price':'0.54', 'size':'99'}]}


def parse(raw, received=NOW):
    return basketball._parsed_book(SimpleNamespace(condition_id=RAW['market']), SimpleNamespace(token_id='402'),
                                   (raw, received))


def test_retained_snapshot_preserves_plain_market_fields_and_original_response_reference():
    original_bytes = json.dumps([RAW], sort_keys=True).encode()
    digest = sha256(original_bytes).hexdigest()
    frozen = RetainedBook(RAW, digest, 0)
    ordinary_book = parse(dict(RAW))
    retained = parse(frozen)
    assert retained is not None and ordinary_book is not None
    evidence = ordinary_book.pop('displayed_book')
    retained_evidence = retained.pop('displayed_book')
    assert retained == ordinary_book
    assert retained['ask'] == .56 and evidence['best_ask_size'] == '99'
    assert retained_evidence == evidence | {'book_response_sha256': digest, 'book_response_index': 0}
    assert json.dumps(frozen, sort_keys=True) == json.dumps(RAW, sort_keys=True)
    assert (evidence['book_response_sha256'], evidence['book_response_index']) == (None, None)


@pytest.mark.parametrize('bad, delay', [
    ({'market':'different-condition'}, 0),
    ({'asset_id':'different-token'}, 0),
    ({'bids':[{'price':'0.56', 'size':'99'}]}, 0),
    ({'asks':[{'price':'1.00', 'size':'99'}]}, 0),
    ({'asks':{'price':'0.56'}}, 0),
    ({}, 900),
])
def test_invalid_retained_quotes_remain_ineligible(bad, delay):
    raw = RetainedBook(RAW | bad, 'a' * 64, 0)
    assert parse(raw, NOW + timedelta(seconds=delay)) is None


def test_missing_key_before_native_driver_or_database(monkeypatch, capsys):
    monkeypatch.delenv('PAL_PAPER_ACCOUNT_KEY', raising=False)
    def unexpected(**_):
        raise AssertionError('unexpected database access')
    monkeypatch.setattr(ordinary, 'connect_sports_paper_peer', unexpected)
    with pytest.raises(SystemExit, match='sports_settlement_failed_ValueError'):
        ordinary.main([])
    assert capsys.readouterr().out == ''


@pytest.mark.parametrize('stages, exit_code', [
    (('complete', 'registered', 'idle'), 0),
    (('another_settlement_running', 'running', 'awaiting_registration'), 0),
    (('needs_retry', 'registered', 'complete'), 1),
    (('failed', 'failed', 'failed'), 1),
])
def test_scheduled_command_propagates_stage_failures_after_printing_all_reports(monkeypatch, capsys, stages, exit_code):
    result = {name: {'state': state} for name, state in zip(
        ('settlement', 'basketball_observations', 'college_price_window'), stages, strict=True)}
    monkeypatch.setenv('PAL_PAPER_ACCOUNT_KEY', 'synthetic-test')
    monkeypatch.setattr(ordinary, 'connect_sports_paper_peer', lambda **_: nullcontext(object()))
    monkeypatch.setattr(ordinary, 'require_existing_account', lambda *_: None)
    monkeypatch.setattr(ordinary.service, 'settle_and_collect', lambda *_, **__: result)
    assert ordinary.main([]) == exit_code
    assert json.loads(capsys.readouterr().out) == result
    result['basketball_observations']['errors'] = [{'reason_code': 'capture_write_failed'}]
    assert ordinary.main([]) == 1
    assert json.loads(capsys.readouterr().out) == result


def test_driverless_entry_uses_fixed_error(tmp_path):
    source = Path(__file__).resolve().parents[1] / 'src'
    code = ('import sys; sys.path.insert(0,sys.argv[1]); '
            'from polymarket_alpha_lab.papersim.sports_settlement.__main__ import main; main([])')
    result = subprocess.run([sys.executable, '-I', '-S', '-c', code, str(source)], cwd=tmp_path,
                            env={k:v for k,v in os.environ.items() if k != 'PAL_PAPER_ACCOUNT_KEY'},
                            capture_output=True, text=True)
    assert result.returncode == 1 and result.stdout == ''
    assert result.stderr.strip() == 'sports_settlement_failed_ValueError'


def test_database_preflight_checks_lock_and_raw_book_grants(db):
    connect, _ = db
    role = 'settle_preflight_fixture'
    synthetic = 'synthetic-bound-scope'
    with connect() as admin:
        admin.execute('SET search_path = football_notify, pg_catalog')
        ledger.restart(admin, restart_key=synthetic)
        admin.execute(f'CREATE ROLE {role}')
        admin.execute(f'GRANT USAGE ON SCHEMA football_notify TO {role}')
        for name, privileges in ordinary.RELATIONS.items():
            admin.execute(f'GRANT {privileges} ON {name} TO {role}')
        with connect() as worker:
            worker.execute(f'SET ROLE {role}')
            worker.execute('SET search_path = football_notify, pg_catalog')
            worker.execute('SET default_transaction_read_only = ON')
            with pytest.raises(storage.StoreError, match='preflight_failed'):
                ordinary.preflight(worker, synthetic)
            admin.execute(f'GRANT UPDATE (opening_cash_fen) ON sports_portfolio_account TO {role}')
            assert ordinary.preflight(worker, synthetic)['read_only'] is True
            admin.execute(f'REVOKE INSERT ON paper_book_response FROM {role}')
            with pytest.raises(storage.StoreError, match='preflight_failed'):
                ordinary.preflight(worker, synthetic)
            with pytest.raises(storage.StoreError, match='account_missing'):
                ordinary.preflight(worker, 'synthetic-missing-scope')
