"""Run the existing combined paper-settlement and basketball-evidence schedule."""
import argparse
import json
import os

from ..sports_paper_portfolio_store import StoreError, require_account_key, require_relations
from ..store_psycopg import connect_sports_paper_peer
from . import service


# Actual reads and writes by the settled-position, professional window, and college window paths.
RELATIONS = {
    'sports_portfolio_account': 'SELECT',
    'sports_portfolio_position': 'SELECT,UPDATE',
    'football_forward_contract': 'SELECT',
    'football_forward_result': 'SELECT',
    'source_cache': 'SELECT,INSERT,UPDATE',
    'paper_book_response': 'SELECT,INSERT',
    'fixture': 'SELECT',
    'basketball_forward_study': 'SELECT,INSERT',
    'basketball_forward_snapshot': 'SELECT,INSERT',
    'basketball_forward_result': 'SELECT,INSERT',
    'basketball_forward_result_retry': 'SELECT,INSERT,UPDATE',
    'college_basketball_day': 'SELECT,INSERT,UPDATE',
    'college_basketball_forecast': 'SELECT,INSERT,UPDATE',
}
INDEXES = ('sports_portfolio_open_by_kickoff', 'basketball_forward_fixture_window', 'college_basketball_pending')


def require_existing_account(connection, restart_key):
    row = connection.execute(
        'SELECT 1 FROM football_notify.sports_portfolio_account WHERE restart_key = %s', (restart_key,)
    ).fetchone()
    if row is None:
        raise StoreError('paper_settlement_account_missing')


def preflight(connection, restart_key):
    """Inspect the original account binding, business privileges and data dependencies read-only."""
    require_account_key(restart_key)
    require_existing_account(connection, restart_key)
    require_relations(connection, tables=tuple(RELATIONS), indexes=INDEXES)
    row = connection.execute('''
        SELECT current_setting('transaction_read_only') = 'on' AS read_only,
               bool_and(has_table_privilege(current_user, ('football_notify.' || rel)::regclass, priv)) AS allowed,
               has_any_column_privilege(current_user, 'football_notify.sports_portfolio_account', 'UPDATE') AS can_lock_account
        FROM unnest(%s::text[], %s::text[]) AS required(rel, permissions)
        CROSS JOIN LATERAL unnest(string_to_array(permissions, ',')) AS grants(priv)
    ''', (list(RELATIONS), list(RELATIONS.values()))).fetchone()
    if row != {'read_only': True, 'allowed': True, 'can_lock_account': True}:
        raise StoreError('paper_settlement_preflight_failed')
    return {'state': 'ready', 'read_only': True, 'existing_account_bound': True,
            'tables_verified': len(RELATIONS), 'indexes_verified': len(INDEXES)}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--check-database', action='store_true', help='check the approved account, schema and privileges read-only')
    args = parser.parse_args(argv)
    try:
        key = os.environ.get('PAL_PAPER_ACCOUNT_KEY')
        require_account_key(key)
        with connect_sports_paper_peer(read_only=args.check_database) as connection:
            if args.check_database:
                result = preflight(connection, key)
            else:
                require_existing_account(connection, key)
                result = service.settle_and_collect(connection, restart_key=key)
    except Exception as error:
        raise SystemExit('sports_settlement_failed_' + type(error).__name__) from None
    print(json.dumps(result, ensure_ascii=False, default=str))
    if not args.check_database and any(
        stage.get('state') in {'failed', 'needs_retry'} or stage.get('errors') for stage in result.values()
    ):
        return 1
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
