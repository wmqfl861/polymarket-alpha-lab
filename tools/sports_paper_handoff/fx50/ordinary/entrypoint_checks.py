"""Exercise the restored business functions with an existing disposable database connection."""
from contextlib import ExitStack
from datetime import UTC, datetime, timedelta
from functools import partial
import importlib
import sys
from unittest.mock import patch


def no_external_calls(*args, **kwargs):
    raise AssertionError("only the supplied disposable database connection may be used")


def verify_business_calls(scripts, project_src, db, catalog_digest, entrypoints):
    with ExitStack() as safety:
        safety.enter_context(patch.object(sys, "path", [str(scripts), str(project_src), *sys.path]))
        for symbol in ("psycopg.connect", "socket.socket.connect", "socket.create_connection", "subprocess.Popen"):
            safety.enter_context(patch(symbol, side_effect=no_external_calls))

        store = importlib.import_module("football_store")
        for symbol in ("connect", "owner_proof", "native_session"):
            safety.enter_context(patch.object(store, symbol, side_effect=no_external_calls))

        forward = importlib.import_module("football_forward")
        learning = importlib.import_module("football_learning")
        admission = importlib.import_module("football_admission")
        sports = importlib.import_module("sports_runtime")
        portfolio = importlib.import_module("sports_portfolio")
        basketball = importlib.import_module("basketball_forward")
        college = importlib.import_module("basketball_college_forward")
        now = datetime.now(UTC)
        registry = {"version": college.model.VERSION, "registered_at": str(now - timedelta(days=1))}
        safety.enter_context(patch.object(college, "cached", return_value=registry))

        restart = partial(portfolio.restart, db, restart_key="fx50-fixture", opening_cash_fen=100)
        calls = {
            "football_store.initialize": partial(store.initialize, db),
            "football_store.ensure_round_schema": partial(store.ensure_round_schema, db),
            "football_forward.ensure_schema": partial(forward.ensure_schema, db),
            "football_admission.evaluate": partial(admission.evaluate, db),
            "football_learning.models": partial(learning.models, db, study=True),
            "sports_runtime.study": partial(sports.study, db),
            "sports_portfolio.restart": restart,
            "basketball_forward._register": partial(basketball._register, db),
            "basketball_college_forward.collect": partial(college.collect, db, now=now),
        }
        expected = {f"{module}.{function}" for module, funcs in entrypoints.items() for function in funcs}
        assert set(calls) == expected

        for name, call in calls.items():
            try:
                call()
            except store.StoreError as error:
                assert error.args == ("runtime_schema_migration_required",), name
            else:
                raise AssertionError(f"entry accepted an absent business schema: {name}")

        absent = db.execute("SELECT to_regnamespace('football_notify') IS NULL AS missing").fetchone()
        assert absent["missing"]

        with db.transaction(force_rollback=True):
            # These frozen historical definitions create the disposable fixture.
            for statement in (store.SCHEMA, forward.SCHEMA, basketball.SCHEMA, portfolio.SCHEMA):
                db.execute(statement)
            before = catalog_digest(db)
            with db.transaction():
                forward.ensure_schema(db)
                store.ensure_round_schema(db)

            registration_time = basketball._register(db)
            assert basketball._register(db) == registration_time
            rows = db.execute("SELECT count(*) AS n FROM football_notify.basketball_forward_study").fetchone()
            assert rows["n"] == 1

            first, second = restart(), restart()
            assert first == second
            assert first["opening_cash_fen"] == first["available_cash_fen"] == 100
            accounts = db.execute("SELECT count(*) AS n FROM football_notify.sports_portfolio_account").fetchone()
            positions = db.execute("SELECT count(*) AS n FROM football_notify.sports_portfolio_position").fetchone()
            assert accounts["n"] == 1 and positions["n"] == 0
            assert catalog_digest(db) == before

    return {
        "actual_entrypoints_refused_absent_schema": sorted(calls),
        "missing_schema_created": False,
        "confirmed_forward_schema_readback": True,
        "confirmed_round_schema_readback": True,
        "basketball_study_registered_once_across_two_calls": True,
        "paper_portfolio_initialized_once_across_two_calls": True,
        "paper_positions_created": 0,
        "healthy_business_schema_unchanged": True,
    }
