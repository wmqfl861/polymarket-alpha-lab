"""The ordinary football admission task preserves registered scopes and existing paper balances."""
from datetime import UTC, datetime
from pathlib import Path
import subprocess
import sys

import pytest

from polymarket_alpha_lab.papersim.football_admission import policy, registry, service
from polymarket_alpha_lab.papersim import sports_paper_portfolio as portfolio
from tests.test_sports_paper_runtime_adoption import db as db, native as native


NOW = datetime(2026, 11, 29, 0, 0, tzinfo=UTC)


def test_unavailable_managed_manifest_preserves_registered_scopes(tmp_path, monkeypatch):
    monkeypatch.setenv('PAPERSIM_MANAGED_REPO_ROOT', str(tmp_path))
    assert policy._formal_promotions(None, {}, NOW) == ({}, 'managed_papersim_database_unavailable')
    assert len(policy.EXISTING_SCOPES) == 432
    assert len(list(registry.registered_scopes())) == 30
    assert registry.historical_evidence('bra', 'total', 3.5)['league'] == 'bra'


def test_driverless_import_and_safe_error_from_normal_entry(tmp_path):
    root = Path(__file__).resolve().parents[1]
    code = """import sys
sys.path.insert(0, sys.argv[1])
from polymarket_alpha_lab.papersim.football_admission import __main__, policy
assert 'psycopg' not in sys.modules
__main__.main([])
"""
    result = subprocess.run([sys.executable, '-I', '-S', '-B', '-c', code, str(root / 'src')],
                            cwd=tmp_path, capture_output=True, text=True,
                            env={'PATH':'/usr/bin:/bin','HOME':'/nonexistent'})
    assert result.returncode == 1 and result.stdout == ''
    assert result.stderr.strip() == 'football_admission_failed_StoreError'


def test_native_admission_existing_account_and_repeat(db, tmp_path, monkeypatch):
    connect, _dump = db
    monkeypatch.setenv('PAPERSIM_MANAGED_REPO_ROOT', str(tmp_path))
    monkeypatch.setattr(policy.store, 'db_now', lambda _connection: NOW)
    with connect() as connection:
        connection.execute('SET search_path = football_notify, pg_catalog')
        key = 'synthetic-admission'
        portfolio.restart(connection, restart_key=key)
        before = connection.execute('SELECT xmin::text, to_jsonb(a) AS value FROM sports_portfolio_account a').fetchall()
        first = service.admission(connection)
        count = connection.execute('SELECT count(*) AS n FROM football_admission_history').fetchone()['n']
        state = connection.execute('SELECT count(*) AS n FROM football_admission_state').fetchone()['n']
        assert state == count == sum(first['counts'].values()) == 34
        assert first['counts'] == {'shadow': 32, 'conditional': 2}
        assert first['admitted'] == [] and first['newly_admitted'] == []
        second = service.admission(connection)
        assert second == first
        assert connection.execute('SELECT count(*) AS n FROM football_admission_history').fetchone()['n'] == count
        assert connection.execute("SELECT payload FROM source_cache WHERE cache_key='football_learning/admission'").fetchone()['payload'] == second
        assert connection.execute('SELECT xmin::text, to_jsonb(a) AS value FROM sports_portfolio_account a').fetchall() == before
        assert connection.execute('SELECT count(*) AS n FROM sports_portfolio_position').fetchone()['n'] == 0


def test_failure_rolls_back_all_decisions_and_preserves_cache(db, tmp_path, monkeypatch):
    connect, _dump = db
    monkeypatch.setenv('PAPERSIM_MANAGED_REPO_ROOT', str(tmp_path))
    with connect() as connection:
        connection.execute('SET search_path = football_notify, pg_catalog')
        connection.execute("INSERT INTO source_cache (cache_key, payload) VALUES ('football_learning/admission', '{\"before\":true}')")
        old_record = policy._record_decision
        writes = 0
        def fail_after_two(connection, decision, now):
            nonlocal writes
            old_record(connection, decision, now)
            writes += 1
            if writes == 2:
                raise RuntimeError('injected_after_two_decisions')
        monkeypatch.setattr(policy, '_record_decision', fail_after_two)
        with pytest.raises(RuntimeError, match='injected_after_two_decisions'):
            service.admission(connection)
        assert writes == 2
        for table in ('football_admission_state', 'football_admission_history', 'football_admission_study'):
            assert connection.execute(f'SELECT count(*) AS n FROM {table}').fetchone()['n'] == 0
        assert connection.execute("SELECT payload FROM source_cache WHERE cache_key='football_learning/admission'").fetchone()['payload'] == {'before':True}


def test_read_only_preflight_and_root_presence(db, tmp_path):
    connect, _dump = db
    with connect() as connection, connection.transaction():
        connection.execute('SET TRANSACTION READ ONLY')
        actual = service.preflight(connection, tmp_path)
        assert actual == {'state':'ready','read_only':True,'tables_verified':8,'registered_managed_ledger_present':False}
    with connect() as connection:
        with pytest.raises(policy.store.StoreError, match='preflight'):
            service.preflight(connection, tmp_path)


def test_retries_the_cache_after_committed_decisions(db, tmp_path, monkeypatch):
    connect, _dump = db
    monkeypatch.setenv('PAPERSIM_MANAGED_REPO_ROOT', str(tmp_path))
    monkeypatch.setattr(policy.store, 'db_now', lambda _connection: NOW)
    with connect() as connection:
        connection.execute('SET search_path = football_notify, pg_catalog')
        with monkeypatch.context() as temporarily:
            def fail_cache(*_args):
                raise RuntimeError('synthetic_cache_failure')
            temporarily.setattr(service, 'save_cache', fail_cache)
            with pytest.raises(RuntimeError, match='synthetic_cache_failure'):
                service.admission(connection)
        previous = connection.execute('SELECT id, decision_sha256 FROM football_admission_history ORDER BY id').fetchall()
        assert len(previous) == 34
        assert not connection.execute("SELECT 1 FROM source_cache WHERE cache_key='football_learning/admission'").fetchone()
        result = service.admission(connection)
        assert connection.execute('SELECT id, decision_sha256 FROM football_admission_history ORDER BY id').fetchall() == previous
        assert connection.execute("SELECT payload FROM source_cache WHERE cache_key='football_learning/admission'").fetchone()['payload'] == result


def test_promotion_connection_failure_keeps_original_reason(tmp_path, monkeypatch):
    from polymarket_alpha_lab.papersim import store_psycopg

    root = tmp_path / '.local/postgres'
    root.mkdir(parents=True)
    (root / 'instance.json').write_text('{}')
    monkeypatch.setenv('PAPERSIM_MANAGED_REPO_ROOT', str(tmp_path))
    monkeypatch.setattr(policy, '_contract_scopes', lambda _conn, _reg: {('synthetic',): True})

    class DriverError(Exception):
        pass

    monkeypatch.setattr(store_psycopg, 'driver_error_type', lambda: DriverError)

    def fail_managed(_root):
        raise DriverError('synthetic unavailable')

    monkeypatch.setattr(store_psycopg, 'connect_managed', fail_managed)
    assert policy._formal_promotions(None, {}, NOW) == ({}, 'managed_papersim_evidence_unavailable')
