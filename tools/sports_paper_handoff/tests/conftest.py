"""Use synthetic feeds and the restored runtime's disposable Unix-socket PostgreSQL."""

import importlib.util
from pathlib import Path
import socket
import subprocess

import pytest

import football_feed
import football_store
import sports_portfolio


@pytest.fixture(autouse=True)
def offline_sources(monkeypatch):
    def no_external_source(*_args, **_kwargs):
        pytest.fail("offline price regressions must use synthetic feeds and their scratch database")

    monkeypatch.setattr(socket, "getaddrinfo", no_external_source)
    monkeypatch.setattr(socket.socket, "connect", no_external_source)
    monkeypatch.setattr(football_store, "connect", no_external_source)


@pytest.fixture
def account():
    helper_path = Path(football_feed.__file__).resolve().parents[1] / "tests" / "offline_postgres.py"
    spec = importlib.util.spec_from_file_location("sports_price_offline_postgres", helper_path)
    helper = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(helper)
    pg_bin = Path(subprocess.check_output(["pg_config", "--bindir"], text=True).strip())
    key = "synthetic-depth-freeze-account"
    with helper.temporary_postgres(pg_bin):
        # The retained helper publishes its instance for the lifetime of this context.
        scratch = helper.scratch_database(None)
        with scratch.connect() as db:
            if hasattr(football_store, "require_relations"):
                # FX-50 delegates schema creation to fixture setup before ordinary business calls.
                from tests.test_sports_paper_runtime_adoption import seed_definition
                from tools.sports_paper_handoff.fx50.adoption import load_catalog

                data_dir = db.execute("SELECT current_setting('data_directory') AS path").fetchone()["path"]
                assert Path(data_dir).resolve() == scratch.socket_dir.parent / "pgdata"
                assert db.info.dbname == helper.DATABASE
                with db.transaction():
                    (migration,) = load_catalog()
                    db.execute(seed_definition(migration[1]))
                    db.execute("SET search_path TO football_notify, pg_catalog")
            sports_portfolio.restart(db, restart_key=key)
            yield db, key
