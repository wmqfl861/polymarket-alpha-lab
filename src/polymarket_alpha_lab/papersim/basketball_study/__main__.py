"""Run the registered daily basketball study on its verified local sports database."""

import argparse
import json


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check-database", action="store_true", help="verify the registered database and business privileges in read-only mode")
    args, extra = parser.parse_known_args(argv)
    if extra:
        parser.error("the basketball study takes no arguments")
    try:
        from . import database

        if args.check_database:
            with database.connect(read_only=True) as connection:
                database.require_relations(connection, tables=("basketball_daily_study", "source_cache"))
                row = connection.execute("""
                    SELECT current_setting('transaction_read_only') = 'on' AS read_only,
                           bool_and(has_table_privilege(current_user, rel::regclass, privilege)) AS can_study
                    FROM unnest(ARRAY['football_notify.basketball_daily_study','football_notify.source_cache']) AS r(rel)
                    CROSS JOIN unnest(ARRAY['SELECT','INSERT','UPDATE']) AS p(privilege)
                """).fetchone()
                if row != {"read_only": True, "can_study": True}:
                    raise database.StoreError("sports_database_preflight_failed")
                result = {"state": "ready", "read_only": True, "tables_verified": 2, "write_privileges_verified": True}
        else:
            from . import daily

            with database.connect() as connection:
                result = daily.study(connection)
    except Exception as error:
        # Native driver messages and HTTP errors can identify the deployment.
        raise SystemExit(f"basketball_study_failed_{type(error).__name__}") from None
    print(json.dumps(result, ensure_ascii=False, default=str))


if __name__ == "__main__":
    main()
