"""Scan the existing basketball markets and persist their paper research records."""

import argparse
import json

from ..sports_paper_portfolio_store import StoreError, require_relations
from ..store_psycopg import connect_sports_paper_peer
from . import service


RELATIONS = {
    "fixture": "SELECT,INSERT,UPDATE",
    "fixture_alias": "SELECT,INSERT",
    "job": "SELECT,INSERT,UPDATE",
    "source_cache": "SELECT,INSERT,UPDATE",
    "paper_book_response": "SELECT,INSERT",
    "basketball_forward_study": "SELECT",
    "basketball_forward_snapshot": "SELECT",
    "college_basketball_day": "SELECT,INSERT,UPDATE",
    "college_basketball_forecast": "SELECT,INSERT,UPDATE",
}


def preflight(connection):
    require_relations(connection, tables=tuple(RELATIONS))
    row = connection.execute(
        """
        SELECT current_setting('transaction_read_only') = 'on' AS read_only,
               bool_and(has_table_privilege(current_user, ('football_notify.' || rel)::regclass, privilege)) AS allowed
          FROM unnest(%s::text[], %s::text[]) AS required(rel, permissions)
         CROSS JOIN LATERAL unnest(string_to_array(permissions, ',')) AS per_table(privilege)
    """,
        (list(RELATIONS), list(RELATIONS.values())),
    ).fetchone()
    if row != {"read_only": True, "allowed": True}:
        raise StoreError("basketball_scan_preflight_failed")
    return {"state": "ready", "read_only": True, "tables_verified": len(RELATIONS)}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--check-database", action="store_true", help="inspect the existing schema and privileges"
    )
    args = parser.parse_args(argv)
    try:
        with connect_sports_paper_peer(read_only=args.check_database) as connection:
            result = preflight(connection) if args.check_database else service.scan(connection)
    except Exception as error:
        raise SystemExit(f"basketball_scan_failed_{type(error).__name__}") from None
    print(json.dumps(result, ensure_ascii=False, default=str))


if __name__ == "__main__":
    main()
