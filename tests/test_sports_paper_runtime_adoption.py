"""Paper runtime adoption tests; native cases use a new, private and disposable PG18 instance."""

import getpass
import json
import os
import shutil
import subprocess
import tempfile
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from hashlib import sha256
from pathlib import Path
from threading import Event
from time import monotonic, sleep
from uuid import uuid4

import pytest

from tools.sports_paper_handoff.fx50 import adoption as a


@contextmanager
def isolated_cluster(binaries):
    import psycopg
    from psycopg.rows import dict_row

    with tempfile.TemporaryDirectory(prefix="fx50-native-") as tmp:
        root = Path(tmp)
        data = root / "data"
        sock = root / "socket"
        sock.mkdir(mode=0o700)
        role = getpass.getuser()
        env = {
            "PATH": "/usr/bin:/bin",
            "LC_ALL": "C",
            "LANG": "C",
            "TZ": "UTC",
            "HOME": "/nonexistent",
        }

        def pg(tool, args):
            c = subprocess.run(
                [binaries / tool, *map(str, args)],
                env=env,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=25,
            )
            if c.returncode:
                raise RuntimeError("isolated_native_tool_failed_" + tool)

        pg(
            "initdb",
            ["-D", data, "--auth=peer", "--no-sync", "--locale=C", "--encoding=UTF8"],
        )
        with (data / "postgresql.conf").open("a") as f:
            f.write(
                "\nlisten_addresses=''\nunix_socket_directories='"
                + str(sock)
                + "'\nfsync=off\nsynchronous_commit=off\nfull_page_writes=off\n"
            )
        pg("pg_ctl", ["-D", data, "-l", os.devnull, "-w", "start"])
        try:

            def connect(dbname="postgres"):
                return psycopg.connect(
                    host=str(sock),
                    hostaddr="",
                    user=role,
                    dbname=dbname,
                    password="",
                    passfile=str(root / "no-password-file"),
                    options="-c search_path=pg_catalog",
                    autocommit=True,
                    row_factory=dict_row,
                )

            yield connect
        finally:
            pg("pg_ctl", ["-D", data, "-m", "immediate", "-w", "stop"])


def seed_definition(raw):
    # Recreate the original PG parse tree of two untyped UNION ALL values on
    # each of two branches. PG18's own dump makes the inferred casts explicit
    # and a literal replay would give these four subquery columns new labels.
    text = raw.decode()
    for orig in ("SELECT 'weixin_shortlist'::text,", "SELECT 'chat_watch'::text,"):
        assert text.count(orig) == 1
        text = text.replace(orig, orig.replace("::text", ""))
    assert text.count("            NULL::double precision,") == 2
    return text.replace("            NULL::double precision,", "            NULL,")


@pytest.fixture(scope="module")
def native():
    if os.environ.get("POLYMARKET_ALPHA_LAB_RUN_NATIVE_PROJECT_POSTGRES") != "1":
        pytest.skip("native project PostgreSQL binary profile required")
    pg = Path(os.environ["POLYMARKET_ALPHA_LAB_NATIVE_PG_PREFIX"]) / "bin"
    from tools.sports_paper_handoff.fx50.schema_export import export_business_schema

    def dump(conn):
        return export_business_schema(
            conn, pg / "pg_dump", a.BUSINESS, timeout_seconds=3
        )

    with isolated_cluster(pg) as connect:
        with connect() as master:
            master.execute("CREATE DATABASE fx50_template")
        with connect("fx50_template") as conn:
            _, baseline = a.load_catalog()[0]
            conn.execute(seed_definition(baseline))
            with conn.transaction():
                assert dump(conn) == baseline
        yield connect, dump


@pytest.fixture
def db(native):
    from psycopg import sql

    connect, dump = native
    name = "fx50_" + uuid4().hex
    with connect() as master:
        master.execute(
            sql.SQL("CREATE DATABASE {} TEMPLATE fx50_template").format(
                sql.Identifier(name)
            )
        )
    try:
        yield lambda: connect(name), dump
    finally:
        with connect() as master:
            master.execute(sql.SQL("DROP DATABASE {}").format(sql.Identifier(name)))


def test_manifest_exact_bytes_and_protected_inventory(tmp_path):
    ((entry, original),) = a.load_catalog()
    assert len(original) == 37482
    assert sha256(original).hexdigest() == entry["sha256"] == entry["after_dump_sha256"]
    assert (
        entry["sha256"]
        == "5718a561266c2eb48efca2b8e5e0505a6643002f13ca313177e32cb8e759e4b4"
    )
    assert (
        entry["structure_sha256"]
        == "ecccb658c204a352ed864f80ad1a3c0514bc03903866f49b1e99d30a55cdbe30"
    )
    copy_catalog(tmp_path)
    (tmp_path / "migrations" / a.BASELINE).write_bytes(original + b"\n")
    with pytest.raises(a.AdoptionError, match="digest_mismatch"):
        a.load_catalog(tmp_path)
    (tmp_path / "migrations" / a.BASELINE).write_bytes(original)
    (tmp_path / "migrations" / "ignored-file").write_text("extra")
    with pytest.raises(a.AdoptionError, match="inventory_mismatch"):
        a.load_catalog(tmp_path)


def test_runtime_connector_pins_both_field_files_and_the_same_local_function(
    monkeypatch,
):
    assert a.RUNTIME_FILE_SHA256 == {
        "01dc5ecfc2eb614144aef1a85db7873c19ce4fdee520e3f4a107342fab8ddf67",
        "334a55b6129ade18725a9f5c2a0e2956caa76fd936c0e23a3bdf7a623ec5465e",
    }
    assert (
        a.CONNECT_SOURCE_SHA256
        == "4f26cc11b875e199c5088b8960d68144afc84663169b6855c8f4e088288b5987"
    )
    definition = b"def connect(read_only=False):\n    return read_only"
    before = definition + b"\nordinary = 1\n"
    after = before.replace(b"ordinary = 1", b"ordinary = 2")
    bad = after.replace(b"return read_only", b"return True")
    monkeypatch.setattr(
        a, "RUNTIME_FILE_SHA256", {a.digest(raw) for raw in (before, after, bad)}
    )
    monkeypatch.setattr(a, "CONNECT_SOURCE_SHA256", a.digest(definition))
    for raw in (before, after):
        a.check_runtime_connector(raw)
    with pytest.raises(a.AdoptionError, match="runtime_connector_changed"):
        a.check_runtime_connector(after + b" ")
    with pytest.raises(a.AdoptionError, match="runtime_connector_definition_changed"):
        a.check_runtime_connector(bad)


def test_change_file_cannot_escape_the_business_scope():
    ok = b"CREATE TABLE football_notify.study (n integer PRIMARY KEY, active boolean);\nALTER TABLE football_notify.study ADD COLUMN flag boolean DEFAULT false;"
    assert len(a.safe_statements(ok)) == 2
    for bad in (
        "CREATE SCHEMA other;",
        "ALTER TABLE public.study ADD COLUMN n bigint;",
        "ALTER TABLE football_notify.study ADD COLUMN n integer DEFAULT foo();",
        "COMMIT;",
        "CREATE INDEX test ON football_notify.study (other.name);",
        "SELECT 1;",
        "ALTER TABLE football_notify.study ADD COLUMN n integer; DROP TABLE football_notify.study;",
        "CREATE TABLE football_notify.new (n text DEFAULT 'x;y');",
        "CREATE OR REPLACE FUNCTION public.f()",
    ):
        with pytest.raises(a.AdoptionError, match="unsupported_change_ddl"):
            a.safe_statements(bad.encode())


def copy_catalog(dest):
    shutil.copytree(a.HERE / "migrations", dest / "migrations")
    shutil.copyfile(a.HERE / "migrations.lock.json", dest / "migrations.lock.json")
    return dest


def state(conn):
    return conn.execute(
        "SELECT to_regnamespace('football_notify_migrations') IS NOT NULL AS present"
    ).fetchone()["present"]


def test_pg18_plain_dump_restore_relabels_four_union_outputs(native):
    # A new database has no fixtures or rows from the actual runtime.
    from psycopg import sql

    connect, dump = native
    name = "fx50_roundtrip_" + uuid4().hex
    with connect() as admin:
        admin.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(name)))
    baseline = a.load_catalog()[0][1]
    try:
        with connect(name) as conn:
            conn.execute(baseline.decode())
            with conn.transaction():
                actual = dump(conn)
            changed_lines = [
                (left.strip(), right.strip())
                for left, right in zip(
                    baseline.decode().splitlines(),
                    actual.decode().splitlines(),
                    strict=True,
                )
                if left != right
            ]
            assert changed_lines == [
                (
                    "SELECT 'weixin_shortlist'::text,",
                    "SELECT 'weixin_shortlist'::text AS text,",
                ),
                ("NULL::double precision,", "NULL::double precision AS float8,"),
                ("SELECT 'chat_watch'::text,", "SELECT 'chat_watch'::text AS text,"),
                ("NULL::double precision,", "NULL::double precision AS float8,"),
            ]
            assert len(actual) == 37518
            assert (
                a.digest(actual)
                == "17919f7eb0827f9925b63f8388881b86305f8be64e95b1694649ad13c8632c93"
            )
    finally:
        with connect() as admin:
            admin.execute(sql.SQL("DROP DATABASE {}").format(sql.Identifier(name)))


def test_existing_schema_exact_and_guest_rows_survive_and_read_only_verify(db):
    connect, dump = db
    with connect() as c:
        oid = c.execute(
            "SELECT 'football_notify.attempt'::regclass::oid AS value"
        ).fetchone()["value"]
        c.execute(
            "INSERT INTO football_notify.source_cache VALUES ('rehearsal','7'::jsonb)"
        )
        before = a.run(c, "adopt", dump)
        assert (
            c.execute(
                "SELECT payload FROM football_notify.source_cache WHERE cache_key='rehearsal'"
            ).fetchone()["payload"]
            == 7
        )
        assert (
            len(before["applied"]) == 1
            and before["business_before_sha256"] == before["business_after_sha256"]
        )
        assert (
            c.execute(
                "SELECT 'football_notify.attempt'::regclass::oid AS value"
            ).fetchone()["value"]
            == oid
        )
        again = a.run(c, "adopt", dump)
        assert not again["applied"] and again["recorded_utc"] == before["recorded_utc"]
        c.execute("SET default_transaction_read_only=on")
        assert a.run(c, "verify", dump)["recorded_utc"] == before["recorded_utc"]
        with pytest.raises(a.AdoptionError, match="writable_transaction_required"):
            a.run(c, "adopt", dump)


def test_missing_and_full_definition_drift_fail_before_creating_ledger(db):
    connect, dump = db
    with connect() as c:
        # This change is outside the originally registered seven-class inventory.
        c.execute("ALTER TABLE football_notify.attempt SET (fillfactor=80)")
        with pytest.raises(a.AdoptionError, match="unsupported_runtime_structure"):
            a.run(c, "adopt", dump)
        assert not state(c)
        c.execute("ALTER TABLE football_notify.attempt RESET (fillfactor)")
        # The old catalog signature excludes per-column planning statistics.
        initial = a.structure(c, a.BUSINESS)
        c.execute(
            "ALTER TABLE football_notify.attempt ALTER COLUMN key SET STATISTICS 333"
        )
        assert a.structure(c, a.BUSINESS) == initial
        with pytest.raises(a.AdoptionError, match="complete_baseline_dump_mismatch"):
            a.run(c, "adopt", dump)
        assert not state(c)
        c.execute("DROP SCHEMA football_notify CASCADE")
        with pytest.raises(a.AdoptionError, match="missing_runtime_structure"):
            a.run(c, "adopt", dump)
        assert not state(c)


def test_malformed_private_namespace_and_corrupted_ledger_rejected(db):
    connect, dump = db
    with connect() as c:
        c.execute("CREATE SCHEMA football_notify_migrations")
        with pytest.raises(a.AdoptionError, match="unexpected_ledger"):
            a.run(c, "adopt", dump)
        c.execute("DROP SCHEMA football_notify_migrations")
        a.run(c, "adopt", dump)
        c.execute("UPDATE football_notify_migrations.history SET sha256=repeat('0',64)")
        with pytest.raises(a.AdoptionError, match="history_conflict"):
            a.run(c, "adopt", dump)
        c.execute(
            "UPDATE football_notify_migrations.history SET sha256=%s",
            (a.load_catalog()[0][0]["sha256"],),
        )
        c.execute(
            "UPDATE football_notify_migrations.history SET manifest_entry_sha256=repeat('0',64)"
        )
        with pytest.raises(a.AdoptionError, match="history_conflict"):
            a.run(c, "verify", dump)
        c.execute(
            "UPDATE football_notify_migrations.history SET manifest_entry_sha256=%s",
            (a.entry_digest(a.load_catalog()[0][0]),),
        )
        c.execute(
            "ALTER TABLE football_notify_migrations.history ADD COLUMN unexpected text"
        )
        with pytest.raises(a.AdoptionError, match="ledger_structure"):
            a.run(c, "adopt", dump)


def test_empty_existing_ledger_is_never_reinitialized(db):
    connect, dump = db
    with connect() as c:
        a.run(c, "adopt", dump)
        c.execute("DELETE FROM football_notify_migrations.history")
        for mode in ("adopt", "verify", "changes"):
            with pytest.raises(a.AdoptionError, match="empty_existing_ledger"):
                a.run(c, mode, dump)
        assert not a.rows_for(c)


def test_lost_session_rolls_back_before_receipt_acknowledgement(db):
    connect, dump = db
    with connect() as adopter, connect() as observer:
        exports = 0

        def disconnect_late(connection):
            nonlocal exports
            exports += 1
            if exports == 2:
                assert observer.execute(
                    "SELECT pg_terminate_backend(%s) AS terminated",
                    (connection.info.backend_pid,),
                ).fetchone()["terminated"]
            return dump(connection)

        with pytest.raises(a.AdoptionError):
            a.run(adopter, "adopt", disconnect_late)
        assert exports == 2
        assert not state(observer)
        assert len(a.run(observer, "adopt", dump)["applied"]) == 1


def test_rollback_after_insert_and_retry(db):
    connect, dump = db
    with connect() as c:
        count = 0

        def interrupt(db):
            nonlocal count
            count += 1
            if count == 2:
                raise InterruptedError
            return dump(db)

        with pytest.raises(a.AdoptionError, match="operation_failed"):
            a.run(c, "adopt", interrupt)
        assert not state(c)
        assert len(a.run(c, "adopt", dump)["applied"]) == 1


def test_catalog_lock_excludes_uncoordinated_ddl_while_rows_can_be_written(db):
    from psycopg.errors import LockNotAvailable

    connect, dump = db
    with connect() as c:
        entered = Event()
        release = Event()

        def guarded_dump(db):
            if not entered.is_set():
                entered.set()
                assert release.wait(4)
            return dump(db)

        with ThreadPoolExecutor(2) as pool:
            adopt = pool.submit(a.run, c, "adopt", guarded_dump)
            try:
                assert entered.wait(3)
                with connect() as second:
                    second.execute("SET lock_timeout='100ms'")
                    # A data-only operation does not touch the catalogs.
                    second.execute(
                        "INSERT INTO football_notify.source_cache VALUES ('concurrent-write','1'::jsonb)"
                    )
                    second.execute(
                        "UPDATE football_notify.source_cache SET payload='2'::jsonb WHERE cache_key='concurrent-write'"
                    )
                    assert (
                        second.execute(
                            "SELECT payload FROM football_notify.source_cache WHERE cache_key='concurrent-write'"
                        ).fetchone()["payload"]
                        == 2
                    )
                    for ddl in (
                        "CREATE TABLE football_notify.concurrent_new(n int)",
                        "CREATE VIEW football_notify.concurrent_view AS SELECT 1 AS n",
                        "CREATE INDEX fx50_race_idx ON football_notify.attempt(key)",
                        "ALTER TABLE football_notify.attempt ADD COLUMN fx50_race int",
                    ):
                        with pytest.raises(LockNotAvailable):
                            second.execute(ddl)

                def other_adopter():
                    with connect() as b:
                        return a.run(b, "adopt", dump)

                duplicate = pool.submit(other_adopter)
                with connect() as observer:
                    deadline = monotonic() + 1
                    while not observer.execute(
                        "SELECT EXISTS (SELECT FROM pg_locks WHERE locktype='advisory' "
                        "AND database=(SELECT oid FROM pg_database WHERE datname=current_database()) "
                        "AND classid=0 AND objid=%s AND objsubid=1 AND NOT granted) AS waiting",
                        (a.LOCK_KEY,),
                    ).fetchone()["waiting"]:
                        assert monotonic() < deadline, (
                            "second adopter did not queue on the held lock"
                        )
                        sleep(0.01)
            finally:
                release.set()
            results = [adopt.result(timeout=8), duplicate.result(timeout=8)]
        assert sorted(len(r["applied"]) for r in results) == [0, 1]


def test_catalog_lock_busy_and_underprivileged_session_fail_closed(db):
    connect, dump = db
    with connect() as c, connect() as b:
        with b.transaction():
            b.execute("LOCK TABLE pg_catalog.pg_class IN ROW EXCLUSIVE MODE")
            start = monotonic()
            with pytest.raises(a.AdoptionError, match="55P03"):
                a.run(c, "adopt", dump)
            assert monotonic() - start < 2
        assert not state(c)
        role = "fx50_limited_" + uuid4().hex
        from psycopg import sql

        c.execute(sql.SQL("CREATE ROLE {}").format(sql.Identifier(role)))
        try:
            c.execute(sql.SQL("SET ROLE {}").format(sql.Identifier(role)))
            with pytest.raises(a.AdoptionError, match="42501"):
                a.run(c, "adopt", dump)
            c.execute("RESET ROLE")
            assert not state(c)
        finally:
            c.execute("RESET ROLE")
            c.execute(sql.SQL("DROP ROLE {}").format(sql.Identifier(role)))


def test_only_new_manifest_changes_are_applied_with_transactional_receipts(
    db, tmp_path
):
    connect, dump = db
    change = b"CREATE TABLE football_notify.fx50_rehearsal (n integer PRIMARY KEY);"
    path = copy_catalog(tmp_path)
    name = "20261129000001_rehearsal.sql"
    (path / "migrations" / name).write_bytes(change)
    lock = path / "migrations.lock.json"
    doc = json.loads(lock.read_bytes())
    with connect() as c:
        # Isolated fixture authors a manifest by measuring the intended state.
        c.execute(change.decode())
        with c.transaction():
            c.execute("SET LOCAL search_path=pg_catalog")
            post = a.structure(c, a.BUSINESS)
            post_bytes = dump(c)
            post_dump = a.digest(post_bytes)
        c.execute("DROP TABLE football_notify.fx50_rehearsal")
        (path / "expected").mkdir()
        (path / "expected" / name).write_bytes(post_bytes)
        add = dict(
            name=name,
            method="apply_new",
            sha256=a.digest(change),
            structure_sha256=post,
            after_dump_sha256=post_dump,
        )
        doc["migrations"].append(add)
        lock.write_text(json.dumps(doc))
        assert len(a.run(c, "adopt", dump, catalog_root=path)["applied"]) == 1
        assert c.execute(
            "SELECT to_regclass('football_notify.fx50_rehearsal') IS NULL AS absent"
        ).fetchone()["absent"]
        (path / "expected" / name).write_bytes(post_bytes + b"\n")
        with pytest.raises(a.AdoptionError, match="postimage_mismatch"):
            a.run(c, "changes", dump, catalog_root=path)
        assert len(a.rows_for(c)) == 1
        assert c.execute(
            "SELECT to_regclass('football_notify.fx50_rehearsal') IS NULL AS absent"
        ).fetchone()["absent"]
        (path / "expected" / name).write_bytes(post_bytes)
        add["structure_sha256"] = "0" * 64
        lock.write_text(json.dumps(doc))
        with pytest.raises(a.AdoptionError, match="postcondition_mismatch"):
            a.run(c, "changes", dump, catalog_root=path)
        assert len(a.rows_for(c)) == 1
        assert c.execute(
            "SELECT to_regclass('football_notify.fx50_rehearsal') IS NULL AS absent"
        ).fetchone()["absent"]
        add["structure_sha256"] = post
        lock.write_text(json.dumps(doc))
        r = a.run(c, "changes", dump, catalog_root=path)
        assert r["applied"] == [name] and r["business_after_sha256"] == post_dump
        assert a.run(c, "changes", dump, catalog_root=path)["applied"] == []
        c.execute(
            "ALTER TABLE football_notify.fx50_rehearsal ADD COLUMN concurrent text"
        )
        with pytest.raises(a.AdoptionError, match="runtime_structure_mismatch"):
            a.run(c, "verify", dump, catalog_root=path)


def test_private_ledger_privileges_and_busy_history_rejected(db):
    connect, dump = db
    with connect() as c, connect() as peer:
        a.run(c, "adopt", dump)
        with peer.transaction():
            peer.execute(
                "LOCK TABLE football_notify_migrations.history IN ROW EXCLUSIVE MODE"
            )
            with pytest.raises(a.AdoptionError, match="55P03"):
                a.run(c, "adopt", dump)
            assert a.run(c, "verify", dump)["recorded_count"] == 1
        c.execute("GRANT SELECT ON football_notify_migrations.history TO PUBLIC")
        with pytest.raises(
            a.AdoptionError, match="unexpected_ledger_objects_or_privileges"
        ):
            a.run(c, "verify", dump)


def test_committed_change_failed_readback_never_replays_ddl(db, tmp_path):
    connect, dump = db
    root = copy_catalog(tmp_path)
    name = "20261129000001_readback_rehearsal.sql"
    change = b"CREATE TABLE football_notify.readback_rehearsal (n integer);"
    (root / "migrations" / name).write_bytes(change)
    (root / "expected").mkdir()
    with connect() as c:
        c.execute(change.decode())
        with c.transaction():
            post = a.structure(c, a.BUSINESS)
            real_image = dump(c)
        c.execute("DROP TABLE football_notify.readback_rehearsal")
        (root / "expected" / name).write_bytes(real_image)
        lock = root / "migrations.lock.json"
        manifest = json.loads(lock.read_bytes())
        manifest["migrations"].append(
            {
                "name": name,
                "sha256": a.digest(change),
                "method": "apply_new",
                "structure_sha256": post,
                "after_dump_sha256": a.digest(real_image),
            }
        )
        lock.write_text(json.dumps(manifest))
        a.run(c, "adopt", dump, catalog_root=root)
        calls = 0

        def fail_committed_readback(connection):
            nonlocal calls
            calls += 1
            if calls == 2:
                raise InterruptedError
            return dump(connection)

        with pytest.raises(
            a.AdoptionError, match="migration_committed_full_readback_failed"
        ):
            a.run(c, "changes", fail_committed_readback, catalog_root=root)
        assert calls == 2
        assert [row["migration"] for row in a.rows_for(c)] == [a.BASELINE, name]
        assert a.run(c, "verify", dump, catalog_root=root)[
            "business_after_sha256"
        ] == a.digest(real_image)
        assert a.run(c, "changes", dump, catalog_root=root)["applied"] == []
