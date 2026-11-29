"""Run the registered football fixture scan and update its existing queue."""

import argparse
import json
from subprocess import TimeoutExpired

from . import database, service
from ..sports_paper_portfolio_store import StoreError, require_relations
from ..store_psycopg import connect_sports_paper_peer as connect
from ..store_psycopg import driver_error_type


def preflight(connection):
    require_relations(
        connection, tables=("binding", "fixture", "fixture_alias", "job", "source_cache", "scan_state")
    )
    database.binding(connection)
    return {"state": "ready", "task": "scan"}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument(
        "--check-database", action="store_true", help="check the queue and activation in a read-only session"
    )
    modes.add_argument(
        "--preview", action="store_true", help="inspect discovery without persisting queue updates"
    )
    args = parser.parse_args(argv)
    try:
        with connect(read_only=args.preview or args.check_database) as connection:
            result = (
                preflight(connection)
                if args.check_database
                else service.scan(connection, preview=args.preview)
            )
    except StoreError as error:
        result = {"state": "error", "reason": str(error)}
    except (OSError, TimeoutExpired):
        result = {"state": "error", "reason": "notification_operation_unavailable"}
    except Exception as error:
        if not isinstance(error, driver_error_type()):
            raise
        result = {"state": "error", "reason": "notification_postgres_unavailable_or_query_failed"}
    print(json.dumps(result, ensure_ascii=False, default=lambda value: value.isoformat()))
    return int(result.get("state") == "error")


if __name__ == "__main__":
    raise SystemExit(main())
