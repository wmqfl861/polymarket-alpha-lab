"""Run the registered football fixture scan and update its existing queue."""

import argparse
import json
from subprocess import TimeoutExpired

from . import database, service
from ..euro_soccer_store import calendar_status, recover_calendar
from ..sports_paper_portfolio_store import StoreError, require_relations
from ..store_psycopg import connect_sports_paper_peer as connect
from ..store_psycopg import driver_error_type


def preflight(connection):
    require_relations(
        connection, tables=("binding", "fixture", "fixture_alias", "job", "source_cache", "scan_state")
    )
    database.binding(connection)
    return {"state": "ready", "task": "scan"}


def calendar_command(connection, pause_id, basis):
    events = database.CalendarEvents(connection)
    if pause_id is None:
        with connection.transaction():
            connection.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
            return {"scope": database.CALENDAR_SCOPE, **calendar_status(events)}
    database.binding(connection)
    if not database.lock_scan(connection):
        raise StoreError("another_scan_running")
    try:
        recovery = recover_calendar(events, pause_id, basis)
    except ValueError as error:
        raise StoreError(str(error)) from None
    return {"scope": database.CALENDAR_SCOPE, "status": "active", "last_recovery": recovery}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument(
        "--check-database", action="store_true", help="check the queue and activation in a read-only session"
    )
    modes.add_argument(
        "--preview", action="store_true", help="inspect discovery without persisting queue updates"
    )
    modes.add_argument(
        "--calendar-status", action="store_true", help="read the seven-league FotMob calendar source status"
    )
    modes.add_argument(
        "--resume-calendar", metavar="PAUSE_SHA256", help="release the specified seven-league calendar pause"
    )
    parser.add_argument("--basis", help="record the basis for releasing this calendar pause")
    args = parser.parse_args(argv)
    if (args.resume_calendar is None) != (args.basis is None):
        parser.error("--resume-calendar and --basis must be supplied together")
    try:
        with connect(read_only=args.preview or args.check_database or args.calendar_status) as connection:
            if args.check_database:
                result = preflight(connection)
            elif args.calendar_status or args.resume_calendar is not None:
                result = calendar_command(connection, args.resume_calendar, args.basis)
            else:
                result = service.scan(connection, preview=args.preview)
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
