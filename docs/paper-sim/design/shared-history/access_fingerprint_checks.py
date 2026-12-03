"""Check catalog drift on disposable copies of the registered PostgreSQL installation."""

from psycopg import sql


def check_access_fingerprint(connect, psql, installer_directory, database):
    inventory = installer_directory / "restore-inventory.psql"
    baseline = psql(inventory, "-d", database, "-At")
    changes = {
        "function settings": (
            "ALTER FUNCTION sports_history_access.register_dataset(text,text,text,text,text) "
            "SET statement_timeout = '5s'"
        ),
        "view definition": (
            "CREATE OR REPLACE VIEW sports_history_access.shared_versions WITH (security_barrier=true) AS "
            "SELECT * FROM sports_history.alpha_versions WHERE false"
        ),
        "view owner": "ALTER VIEW sports_history_access.shared_files OWNER TO pm_history_center_writer",
        "view grant": "REVOKE SELECT ON sports_history_access.shared_files FROM pm_history_public_read",
        "column grant": "GRANT SELECT(predecessor) ON sports_history_access.increment_successor TO PUBLIC",
        "namespace grant": "GRANT CREATE ON SCHEMA sports_history_access TO pm_history_center_writer",
        "function grant": "GRANT EXECUTE ON FUNCTION sports_history_access.register_dataset(text,text,text,text,text) TO PUBLIC",
        "publication table index": "CREATE UNIQUE INDEX extra ON sports_history_access.increment_successor (lower(version))",
        "publication table trigger": (
            "CREATE TRIGGER extra BEFORE UPDATE ON sports_history_access.increment_successor "
            "FOR EACH STATEMENT EXECUTE FUNCTION sports_history.reject_mutation()"
        ),
        "publication table rule": "CREATE RULE extra AS ON DELETE TO sports_history_access.increment_successor DO INSTEAD NOTHING",
        "publication table policy": "CREATE POLICY extra ON sports_history_access.increment_successor USING (false)",
        "publication table column": "ALTER TABLE sports_history_access.increment_successor ADD COLUMN extra boolean",
        "publication table constraint": (
            "ALTER TABLE sports_history_access.increment_successor ADD CHECK (predecessor > 0)"
        ),
    }
    # The restore script owns its read-only transaction. Each altered catalog belongs to a fresh database.
    scratch = "shared_access_regression"
    create = sql.SQL("CREATE DATABASE {} TEMPLATE {}").format(sql.Identifier(scratch), sql.Identifier(database))
    drop = sql.SQL("DROP DATABASE {}").format(sql.Identifier(scratch))
    with connect("postgres") as admin:
        for label, change in changes.items():
            admin.execute(create)
            try:
                with connect(scratch) as changed:
                    changed.execute(change)
                try:
                    psql(inventory, "-d", scratch, "-At")
                except AssertionError as error:
                    if "Shared history access definition fingerprint differs" not in str(error):
                        raise AssertionError(f"{label} produced an unexpected database error") from error
                else:
                    raise AssertionError(f"Access restore inventory accepted altered {label}")
            finally:
                admin.execute(drop)
    if psql(inventory, "-d", database, "-At") != baseline:
        raise AssertionError("The original catalog changed during the restore checks")
    print(f"access restore fingerprint rejected {len(changes)} altered catalogs")
