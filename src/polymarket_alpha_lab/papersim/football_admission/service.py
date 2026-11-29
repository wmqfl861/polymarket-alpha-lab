"""Run only the registered football admission task on its existing sports database."""
from ..basketball_study.cache import save_cache
from ..store_psycopg import connect_sports_paper_peer as connect


def source_cache(connection):
    row = connection.execute("SELECT payload FROM source_cache WHERE cache_key = 'feed/1'").fetchone()
    return row["payload"] if row else None


def admission(connection):
    from .policy import evaluate

    result = evaluate(connection)
    summary = {key: result[key] for key in ("evaluated_at", "counts", "admitted", "newly_admitted", "studies")}
    save_cache(connection, "football_learning/admission", summary)
    return summary


def preflight(connection, managed_root):
    """Check the existing research inputs and write privileges without executing admission."""
    from ..sports_paper_portfolio_store import StoreError, require_relations

    tables = ('football_admission_state', 'football_admission_study', 'football_admission_history',
              'source_cache', 'fixture', 'football_forward_contract', 'football_forward_observation', 'football_forward_result')
    require_relations(connection, tables=tables)
    row = connection.execute("""
        SELECT current_setting('transaction_read_only') = 'on' AS read_only,
               bool_and(has_table_privilege(current_user, relation::regclass, privilege)) AS allowed
        FROM (VALUES ('football_notify.football_admission_state','SELECT,INSERT,UPDATE'),
                     ('football_notify.football_admission_study','SELECT,INSERT'),
                     ('football_notify.football_admission_history','INSERT'),
                     ('football_notify.source_cache','SELECT,INSERT,UPDATE'),
                     ('football_notify.fixture','SELECT'), ('football_notify.football_forward_contract','SELECT'),
                     ('football_notify.football_forward_observation','SELECT'),
                     ('football_notify.football_forward_result','SELECT')) AS required(relation, privileges)
        CROSS JOIN LATERAL unnest(string_to_array(privileges, ',')) AS grants(privilege)
    """).fetchone()
    if row != {'read_only': True, 'allowed': True}:
        raise StoreError('football_admission_preflight_failed')
    return {'state': 'ready', 'read_only': True, 'tables_verified': len(tables),
            'registered_managed_ledger_present': (managed_root / '.local/postgres/instance.json').is_file()}
