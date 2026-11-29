"""Compare both original admission entry points with a full disposable native schema."""
from contextlib import contextmanager, redirect_stdout
from datetime import UTC, datetime, timedelta
from hashlib import sha256
import io
import json
import os
from pathlib import Path
import sys
from unittest.mock import patch

from polymarket_alpha_lab.papersim import sports_paper_portfolio as portfolio, store_psycopg
from polymarket_alpha_lab.papersim.football_admission import __main__ as ordinary
from polymarket_alpha_lab.papersim.football_admission import calendar, policy, service
from tests.test_sports_paper_cny_portfolio import quote
from tests.test_sports_paper_runtime_adoption import native as native
from tools.sports_paper_handoff.fx48.football_admission.verify_source import restore_reference, verify


NOW = datetime(2026, 11, 29, tzinfo=UTC)


def future_calendar():
    competition = calendar.COMPETITIONS['ere']
    fixtures = {}
    for week in (1, 2):
        for game in range(competition.matches_per_season // competition.rounds):
            fixtures[str(week * 100 + game)] = {
                'round': week, 'home_id': str(game * 2 + 1), 'away_id': str(game * 2 + 2),
                'state': 'scheduled', 'kickoff': (NOW + timedelta(days=week, minutes=game)).isoformat(),
            }
    return {'version': 1, 'seasons': {'ere:2026': {'calendar_at': NOW.isoformat(),
            'calendar_sha256': 'a' * 64, 'source': calendar._calendar_url(competition, 2026), 'calendar': fixtures}}}


def ledger_fingerprint(conn):
    return [conn.execute(f'SELECT xmin::text AS version, to_jsonb(a) AS value FROM {table} a ORDER BY to_jsonb(a)::text').fetchall()
            for table in ('sports_portfolio_account', 'sports_portfolio_position')]


def create_roles_and_template(connect):
    with connect() as admin:
        admin.execute('CREATE ROLE admission_worker')
        admin.execute('CREATE ROLE promotion_reader')
        admin.execute('CREATE DATABASE admission_inputs TEMPLATE fx50_template')
        admin.execute('CREATE DATABASE promotion_source')
    with connect('admission_inputs') as conn:
        conn.execute('SET search_path = football_notify, pg_catalog')
        portfolio.restart(conn, restart_key='synthetic-existing-account')
        paper_quote = quote(conn, 7, probability='0.6', price='0.4')
        portfolio.enter(conn, [paper_quote], round_key='synthetic-existing-round', restart_key='synthetic-existing-account')
        conn.execute("INSERT INTO source_cache(cache_key,payload) VALUES ('feed/1',%s)", (store_psycopg.jsonb(future_calendar()),))
        conn.execute('''INSERT INTO football_forward_contract
            (fixture_key,fixture_revision,market_id,outcome,kickoff,league,fixture_id,team_ids,provider_league_id,
             market_kind,side,condition_id,token_id,rule,source_url,evidence) VALUES
            ('synthetic-contract',1,'202','Yes',%s,'bra','201',ARRAY['1','2'],'268','match_winner','home',
             'synthetic-paper-condition','synthetic-token','regulation_90_plus_stoppage','fixture:test',
             '{"direct_contract_verified":true}')''', (NOW + timedelta(days=2),))
        conn.execute('GRANT USAGE ON SCHEMA football_notify TO admission_worker')
        conn.execute('GRANT SELECT ON ALL TABLES IN SCHEMA football_notify TO admission_worker')
        conn.execute('GRANT INSERT, UPDATE ON football_admission_state,source_cache TO admission_worker')
        conn.execute('GRANT INSERT ON football_admission_history,football_admission_study TO admission_worker')
    with connect('promotion_source') as conn:
        conn.execute('CREATE SCHEMA papersim')
        conn.execute('CREATE TABLE papersim.candidates(candidate_id text, event_start_at timestamptz, model_version text, '
                     'market_id text, condition_id text, evaluated_at timestamptz, conclusion text, is_legacy bool, scan_id int)')
        conn.execute('CREATE TABLE papersim.scan_runs(scan_id int, params jsonb, is_legacy bool, gate_version text)')
        conn.execute('GRANT USAGE ON SCHEMA papersim TO promotion_reader')
        conn.execute('GRANT SELECT ON ALL TABLES IN SCHEMA papersim TO promotion_reader')
    with connect() as admin:
        admin.execute('CREATE DATABASE admission_original TEMPLATE admission_inputs')
        admin.execute('CREATE DATABASE admission_candidate TEMPLATE admission_inputs')


def snapshot(connection):
    rows = {}
    for table, key in [('football_admission_study','study_key'), ('football_admission_state','scope_key'),
                       ('football_admission_history','id'), ('source_cache','cache_key')]:
        rows[table] = connection.execute(f'SELECT to_jsonb(t) AS body FROM {table} t ORDER BY {key}').fetchall()
    return rows


def run_pair_member(connector, dbname, root, old, cli, store, entry):
    queries = []
    @contextmanager
    def business(*, read_only=False):
        assert not read_only
        with connector(dbname) as conn:
            conn.execute('SET ROLE admission_worker')
            conn.execute('SET search_path = football_notify, pg_catalog')
            yield conn

    @contextmanager
    def formal(requested):
        from psycopg.rows import tuple_row
        assert requested == root
        with connector('promotion_source') as conn:
            conn.execute('SET ROLE promotion_reader')
            conn.row_factory = tuple_row
            original_cursor = conn.cursor
            class InspectCursor:
                def __init__(self):
                    self.cursor = original_cursor()
                def execute(self, query, *params):
                    result = self.cursor.execute(query, *params)
                    if 'FROM papersim.candidates' in query:
                        observation = conn.execute("SELECT current_setting('transaction_read_only'), current_setting('transaction_isolation'), "
                                                   "has_table_privilege(current_user, 'papersim.candidates', 'INSERT')").fetchone()
                        queries.append(observation)
                    return result
                def __getattr__(self, name):
                    return getattr(self.cursor, name)
            class ObservedConnection:
                transaction = conn.transaction
                cursor = InspectCursor
            yield ObservedConnection()

    with connector(dbname) as admin:
        admin.execute('SET search_path = football_notify, pg_catalog')
        baseline = ledger_fingerprint(admin)
        assert [len(part) for part in baseline] == [1, 1]
    with patch.object(entry, 'connect', business), patch.object(store, 'db_now', lambda _conn: NOW), \
         patch.object(store_psycopg, 'connect_managed', formal), patch.dict(os.environ, {'PAPERSIM_MANAGED_REPO_ROOT':str(root)}):
        outputs = []
        evidence = []
        for _ in range(2):
            printed = io.StringIO()
            with patch.object(sys, 'argv', ['football_learning', 'admission'] if old else ['football_admission']), redirect_stdout(printed):
                cli.main()
            outputs.append(printed.getvalue())
            with connector(dbname) as admin:
                admin.execute('SET search_path = football_notify, pg_catalog')
                evidence.append(snapshot(admin))
                assert ledger_fingerprint(admin) == baseline
        assert outputs[0] == outputs[1] and evidence[0] == evidence[1]
        assert len(queries) == 2 and all(tuple(row) == ('on', 'repeatable read', False) for row in queries)
    return outputs[0], evidence[0]


def test_reference_against_ordinary(native, tmp_path, monkeypatch):
    reference = restore_reference(tmp_path / 'reference')
    source = verify(reference)
    monkeypatch.syspath_prepend(str(reference))
    import football_learning
    import football_store

    connect, _dump = native
    create_roles_and_template(connect)
    marker = tmp_path / 'managed/.local/postgres/instance.json'
    marker.parent.mkdir(parents=True)
    marker.write_text('{}')
    previous = run_pair_member(connect, 'admission_original', tmp_path/'managed', True, football_learning, football_store, football_store)
    candidate = run_pair_member(connect, 'admission_candidate', tmp_path/'managed', False, ordinary, policy.store, service)
    assert previous == candidate
    stdio, tables = candidate
    output = json.loads(stdio)
    assert len(tables['football_admission_study']) == 1 and output['studies'] == 1
    assert len(tables['football_admission_state']) == len(tables['football_admission_history']) == sum(output['counts'].values())
    assert output['admitted'] == output['newly_admitted'] == []
    report = {'utc':datetime.now(UTC).isoformat(),'source':source,'fixture_dbs':2,'normal_runs_per_database':2,
              'formal_read_only_repeatable_read_queries':4,'formal_role_can_insert':False,
              'existing_accounts_per_fixture':1,'existing_paper_positions_per_fixture':1,
              'row_contents_and_transaction_versions_unchanged_in_paper_ledger':True,
              'equal_stdout_bytes':True,'equal_full_studies_state_history_cache':True,
              'repeated_run_equal':True,'fixture_output':output,
              'rows_by_table':{name:len(rows) for name, rows in tables.items()},
              'canonical_sha256_by_table':{name:sha256(json.dumps(rows,sort_keys=True,separators=(',',':')).encode()).hexdigest() for name,rows in tables.items()},
              'production_database_access':False}
    Path(os.environ['ADMISSION_TRIAL_RECEIPT']).write_text(json.dumps(report,indent=2,sort_keys=True)+'\n')
