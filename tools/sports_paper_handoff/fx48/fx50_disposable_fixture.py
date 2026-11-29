"""Build the FX-50 test schema only in new clusters created by the legacy suite."""

from contextlib import contextmanager
from functools import partial
from hashlib import sha256
import json
from pathlib import Path
import re
import sys
from unittest.mock import patch

import psycopg
from psycopg.conninfo import conninfo_to_dict
from psycopg.rows import tuple_row
import pytest

from tests.test_sports_paper_runtime_adoption import seed_definition


FX50 = Path(__file__).resolve().parents[1] / "fx50"


class FixtureClusters:
    def __init__(self, root):
        self.root = root.resolve(strict=True)
        self.created = set()
        [entry] = json.loads((FX50 / "migrations.lock.json").read_bytes())["migrations"]
        raw = (FX50 / "migrations" / entry["name"]).read_bytes()
        if entry["method"] != "adopt_existing" or sha256(raw).hexdigest() != entry["sha256"]:
            raise ValueError("unexpected_registered_fixture_schema")
        # PG18 deparses four UNION outputs with explicit casts. Use the registered
        # rehearsal's original parse tree when creating an entirely new test schema.
        self.definition = seed_definition(raw)
        self.expected_structure = entry["structure_sha256"]
        self.inventory_sql = (FX50 / "schema-inventory.sql").read_text()

    def observe_initdb(self, event, arguments):
        if event != "subprocess.Popen" or Path(arguments[0]).name != "initdb":
            return
        argv = [str(a) for a in arguments[1]]
        data = Path(argv[argv.index("-D") + 1]).resolve()
        if (data.parent.parent != self.root or data.name not in {"db", "data"}
                or not re.fullmatch(r"(sports-cny-|admission-pg-)[A-Za-z0-9_-]+", data.parent.name)
                or (data.exists() and any(data.iterdir()))):
            raise ValueError("cluster_outside_new_legacy_test_directory")
        self.created.add(data)

    def accepts_socket(self, host):
        if not host or not Path(host).is_absolute():
            return False
        directory = Path(host).resolve()
        return any(directory in {data.parent, data.parent / "socket"} for data in self.created)

    def connect(self, original, conninfo="", **kwargs):
        params = conninfo_to_dict(conninfo) if conninfo else {}
        if (not self.accepts_socket(kwargs.get("host", params.get("host")))
                or kwargs.get("hostaddr", params.get("hostaddr")) not in (None, "")):
            raise ValueError("connection_outside_new_legacy_test_cluster")
        return original(conninfo, **kwargs)

    @contextmanager
    def scratch_transaction(self, connection):
        if (not self.accepts_socket(connection.info.host) or connection.info.dbname != "postgres"
                or not connection.autocommit):
            raise ValueError("unexpected_legacy_fixture_connection")
        with connection.transaction(), connection.cursor(row_factory=tuple_row) as cursor:
            cursor.execute("SELECT current_setting('data_directory')")
            if Path(cursor.fetchone()[0]).resolve() not in self.created:
                raise ValueError("unexpected_test_cluster_data_directory")
            yield cursor

    def prepare(self, connection):
        with self.scratch_transaction(connection) as cursor:
            cursor.execute("SELECT to_regnamespace('football_notify') IS NULL")
            if not cursor.fetchone()[0]:
                raise ValueError("registered_fixture_requires_empty_schema")
            cursor.execute(self.definition)
            cursor.execute("SET LOCAL search_path = pg_catalog")
            cursor.execute(self.inventory_sql)
            if cursor.fetchone()[-1] != self.expected_structure:
                raise ValueError("registered_fixture_structure_mismatch")

    def without_ledger(self, connection):
        # Old research tests assert that their entry point never creates the ledger.
        with self.scratch_transaction(connection) as cursor:
            cursor.execute("""
                SELECT EXISTS (SELECT 1 FROM football_notify.sports_portfolio_account),
                       EXISTS (SELECT 1 FROM football_notify.sports_portfolio_position)
            """)
            if cursor.fetchone() != (False, False):
                raise ValueError("research_fixture_has_preexisting_ledger_rows")
            cursor.execute("DROP TABLE football_notify.sports_portfolio_position, "
                           "football_notify.sports_portfolio_account")


_active = None


@contextmanager
def isolated_runtime(runtime, fixture_root, *, retained_quotes=False):
    global _active
    registered = json.loads((FX50 / "ordinary" / "operating-sha256.json").read_bytes())["files"]
    expected = {name: variants["after"] for name, variants in registered.items()}
    if retained_quotes:
        release = FX50.parent / "fx57_retained"
        for line in (release / "after.sha256").read_text().splitlines():
            digest, name = line.split()
            expected[name] = digest
    for name, digest in expected.items():
        if sha256((runtime / name).read_bytes()).hexdigest() != digest:
            raise ValueError(f"registered runtime digest mismatch for {name}")
    _active = FixtureClusters(fixture_root)
    sys.addaudithook(_active.observe_initdb)
    try:
        with patch.object(psycopg, "connect", partial(_active.connect, psycopg.connect)):
            yield
    finally:
        _active = None


def prepare(connection):
    _active.prepare(connection)


@pytest.fixture(scope="module")
def research_connect(baseline_database):
    with baseline_database() as empty:
        _active.without_ledger(empty)
    return baseline_database
