"""Run the registered football fixture scan and update its existing queue."""

import argparse
from contextlib import nullcontext
import json
import os
from pathlib import Path
from subprocess import TimeoutExpired

from polymarket_alpha_lab.project_postgres.files import ProjectDatabaseError
from . import database, pitchapi, service
from ..euro_soccer_store import calendar_status, recover_calendar
from ..sports_paper_portfolio_store import StoreError, require_relations
from ..store_psycopg import connect_managed
from ..store_psycopg import connect_sports_paper_peer as connect
from ..store_psycopg import optional_driver_errors


def _pitchapi_archive():
    configured = os.environ.get("PAPERSIM_MANAGED_REPO_ROOT")
    try:
        root = Path(configured).expanduser() if configured else Path(__file__).resolve().parents[4]
        if not root.is_absolute():
            return nullcontext()
        return connect_managed(root)
    except ModuleNotFoundError as error:
        if error.name != "psycopg":
            raise
        return nullcontext()
    except (OSError, ValueError, KeyError, TypeError, ProjectDatabaseError, *optional_driver_errors()):
        # Discovery can still use its other sources. The scan records this archive failure.
        return nullcontext()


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
    modes.add_argument("--pitchapi-status", action="store_true", help="read the managed PitchAPI source decision")
    modes.add_argument("--resume-pitchapi", metavar="RECEIPT_SHA256", help="release one recorded PitchAPI refusal")
    parser.add_argument("--basis", help="record the owner's basis for releasing the specified source pause")
    args = parser.parse_args(argv)
    if (args.resume_calendar is None and args.resume_pitchapi is None) != (args.basis is None):
        parser.error("a source recovery and --basis must be supplied together")
    try:
        if args.pitchapi_status or args.resume_pitchapi is not None:
            with _pitchapi_archive() as archive:
                if archive is None:
                    raise StoreError("pitchapi_archive_database_unavailable")
                client = pitchapi.PitchAPIClient(archive)
                state = client.source_status() if args.pitchapi_status else client.recover_source(args.resume_pitchapi, args.basis)
                result = {"scope": "pitchapi", **state}
        else:
            with connect(read_only=args.preview or args.check_database or args.calendar_status) as connection:
                if args.check_database:
                    result = preflight(connection)
                elif args.calendar_status or args.resume_calendar is not None:
                    result = calendar_command(connection, args.resume_calendar, args.basis)
                else:
                    archive = nullcontext() if args.preview else _pitchapi_archive()
                    with archive as pitchapi_connection:
                        result = service.scan(connection, preview=args.preview, pitchapi_connection=pitchapi_connection)
    except pitchapi.PitchAPIError as error:
        result = {"state": "error", "reason": error.code}
    except StoreError as error:
        result = {"state": "error", "reason": str(error)}
    except (OSError, TimeoutExpired):
        result = {"state": "error", "reason": "notification_operation_unavailable"}
    except optional_driver_errors():
        reason = ("pitchapi_archive_database_unavailable" if args.pitchapi_status or args.resume_pitchapi is not None
                  else "notification_postgres_unavailable_or_query_failed")
        result = {"state": "error", "reason": reason}
    print(json.dumps(result, ensure_ascii=False, default=lambda value: value.isoformat()))
    return int(result.get("state") == "error")


if __name__ == "__main__":
    raise SystemExit(main())
