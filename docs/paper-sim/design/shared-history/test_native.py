"""Native regression on a newly initialized Unix-socket-only cluster. Takes no DSN."""

import argparse
from concurrent.futures import ThreadPoolExecutor, TimeoutError
from contextlib import contextmanager
from datetime import datetime, timezone
from hashlib import sha256
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory

import psycopg


HERE = Path(__file__).resolve().parent
PILOT = HERE.parent / "shared-sports-pilot"
DB = "pm_shared_sports_pilot_regression"
OWNER = "sports_share_pilot_owner"
ALPHA_WRITER = "sports_history_alpha_publisher"
PEER_WRITER = "sports_share_publisher"
ALPHA = "polymarket-alpha-lab"
PEER = "polymarket861"
PIN = "8d09f0f9846981626cdfec48903e1f21e7c79aabe6f92535c9e092e8e79b808b"
COMMIT = "e6744429ee395bc86f247348c6184bb08d4eb361"


def fail_as(sqlstate, fn):
    try:
        fn()
    except psycopg.Error as error:
        assert error.sqlstate == sqlstate, (error.sqlstate, sqlstate)
    else:
        raise AssertionError(f"Expected SQLSTATE {sqlstate}")


def canonical(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode()


def member(path, receipt, body, *, source_at=None, observed_at=None, supersedes=None):
    return {"path": path, "receipt_id": receipt, "sha256": sha256(body).hexdigest(), "bytes": len(body),
            "source_published_at": source_at, "publisher_received_at": observed_at,
            "supersedes_receipt_id": supersedes}


@contextmanager
def cluster(install):
    with TemporaryDirectory(prefix="sports-history-native-") as tmp:
        root = Path(tmp)
        sock = root / "socket"
        sock.mkdir(mode=0o700)
        data = root / "data"
        env = {"PATH": os.environ["PATH"], "HOME": tmp, "LC_ALL": "C", "PSQLRC": os.devnull}

        def pg(tool, *args):
            proc = subprocess.run([install / tool, *map(str, args)], env=env, capture_output=True, text=True)
            if proc.returncode:
                safe_error = [line for line in proc.stderr.splitlines() if
                              "connection to server" not in line and "port=" not in line and "host=" not in line]
                raise AssertionError("\n".join(safe_error).replace(tmp, "[temp]"))
            return proc.stdout

        pg("initdb", "-D", data, "-A", "trust", "-U", "native_test_admin", "--locale=C", "--encoding=UTF8")
        pg("pg_ctl", "-D", data, "-l", os.devnull, "-o", f"-k {sock} -c listen_addresses=''", "-w", "start")

        def connect(database=DB):
            return psycopg.connect(host=str(sock), dbname=database, user="native_test_admin", autocommit=True)

        def psql(file, *opts):
            return pg("psql", "-Xq", "-h", sock, "-U", "native_test_admin", "-d", DB, "-v", "ON_ERROR_STOP=1",
                      *opts, "-f", file)

        try:
            with connect("postgres") as admin:
                for role in (OWNER, ALPHA_WRITER, PEER_WRITER, "sports_share_alpha_reader", "sports_share_peer_reader"):
                    admin.execute(f"CREATE ROLE {role} NOLOGIN")
                admin.execute(f"CREATE DATABASE {DB} OWNER {OWNER}")
                admin.execute(f"COMMENT ON DATABASE {DB} IS 'Shared sports history disposable regression only'")
            psql(PILOT / "schema.sql", "-c", f"SET ROLE {OWNER}", "-v", f"target_db={DB}")
            yield connect, psql
        finally:
            pg("pg_ctl", "-D", data, "-m", "immediate", "-w", "stop")


def run(connect, psql, pilot_body):
    assert sha256(pilot_body).hexdigest() == PIN and len(pilot_body) == 116149
    psql(HERE / "schema.psql")
    psql(HERE / "schema.psql")
    current = connect()

    def role(name):
        current.execute("RESET ROLE")
        current.execute(f"SET ROLE {name}")

    def one(query, params=()):
        return current.execute(query, params).fetchone()[0]

    def register(dataset, publisher, scope, source="source-a"):
        return one("SELECT sports_history.register_dataset(%s,%s,%s,%s,%s)",
                   (dataset, publisher, source, scope, "approved test fixture"))

    def begin(dataset, version, members, *, raw=None):
        data = raw if raw is not None else canonical(
            {"format": "shared-history-v1", "dataset_id": dataset, "version": version, "files": members})
        return one("SELECT sports_history.begin_batch(%s,%s,%s,%s)",
                   (dataset, version, data, sha256(data).hexdigest()))

    def put(dataset, version, path, body=None):
        return one("SELECT sports_history.put_file(%s,%s,%s,%s)", (dataset, version, path, body))

    def publish(dataset, version):
        return one("SELECT sports_history.publish_batch(%s,%s)", (dataset, version))

    try:
        role(OWNER)
        register("private-a", ALPHA, "alpha")
        register("private-p", PEER, "peer")
        register("common-p", PEER, "shared")
        register("common-a", ALPHA, "shared")
        register("pilot-season", PEER, "shared", "openfootball")
        register("copy-job", ALPHA, "alpha")
        fail_as("23505", lambda: register("private-a", ALPHA, "shared"))
        role(PEER_WRITER)
        old_clock = datetime(2026, 11, 25, 11, 30, tzinfo=timezone.utc)
        one("SELECT sports_share.ingest_openfootball(%s,%s,%s,NULL,%s)", ("pilot/old", COMMIT, pilot_body, old_clock))
        role(OWNER)
        legacy_time = one("SELECT imported_at FROM sports_share.openfootball_batches WHERE original_receipt_id='pilot/old'")
        role(PEER_WRITER)
        files = [member("2022-23/en.1.json", "pilot/old", pilot_body, observed_at=old_clock.isoformat())]
        begin("pilot-season", "1", files)
        assert put("pilot-season", "1", files[0]["path"]) == PIN
        publish("pilot-season", "1")
        role(OWNER)
        assert one("SELECT count(*) FROM sports_history.payload WHERE sha256=%s AND body IS NULL", (PIN,)) == 1
        assert one("SELECT center_received_at FROM sports_history.alpha_files WHERE receipt_id='pilot/old'") == legacy_time
        assert bytes(one("SELECT body FROM sports_history.alpha_raw WHERE receipt_id='pilot/old'")) == pilot_body
        assert one("SELECT count(*) FROM sports_share.payload") == 1

        a = b"private\x00bytes"
        b = b"public\nsource"
        c = b"later revision"
        role(ALPHA_WRITER)
        fail_as("42501", lambda: begin("common-p", "bad", []))
        fail_as("42501", lambda: register("injected", ALPHA, "shared"))
        left = [member("source-a/original", "a/1", a)]
        key = begin("private-a", "1", left)
        assert begin("private-a", "1", left) == key
        fail_as("23505", lambda: begin("private-a", "1", []))
        fail_as("55000", lambda: publish("private-a", "1"))
        fail_as("22023", lambda: put("private-a", "1", left[0]["path"], a[:-1]))
        assert one("SELECT count(*) FROM sports_history.missing_files('private-a','1')") == 1
        put("private-a", "1", left[0]["path"], a)
        role("sports_share_alpha_reader")
        assert one("SELECT count(*) FROM sports_history.alpha_files WHERE dataset_id='private-a'") == 0
        fail_as("42501", lambda: one("SELECT count(*) FROM sports_history.payload"))
        fail_as("42501", lambda: one("SELECT count(*) FROM sports_history.peer_files"))
        role(ALPHA_WRITER)
        cur = publish("private-a", "1")
        assert publish("private-a", "1") == cur
        assert one("SELECT count(*) FROM sports_history.missing_files('private-a','1')") == 0
        role(PEER_WRITER)
        fail_as("42501", lambda: one("SELECT count(*) FROM sports_history.missing_files('private-a','1')"))
        begin("private-p", "1", [member("probe", "p/guess", a)])
        fail_as("22023", lambda: put("private-p", "1", "probe"))
        role("sports_share_peer_reader")
        assert one("SELECT count(*) FROM sports_history.peer_files WHERE sha256=%s", (sha256(a).hexdigest(),)) == 0
        fail_as("42501", lambda: one("SELECT count(*) FROM sports_history.alpha_versions"))

        role(PEER_WRITER)
        both = [member("one", "p/1", b), member("two", "p/2", b)]
        begin("common-p", "1", both)
        put("common-p", "1", "one", b)
        put("common-p", "1", "two")
        role(ALPHA_WRITER)
        begin("common-a", "1", [member("own", "a/own", b)])
        fail_as("22023", lambda: put("common-a", "1", "own"))
        role(PEER_WRITER)
        pub = publish("common-p", "1")
        role(ALPHA_WRITER)
        put("common-a", "1", "own")
        publish("common-a", "1")
        begin("private-a", "2", [member("reuse-shared", "a/2", b)])
        put("private-a", "2", "reuse-shared")
        publish("private-a", "2")
        role(OWNER)
        assert one("SELECT count(*) FROM sports_history.payload WHERE sha256=%s AND body IS NOT NULL",
                   (sha256(b).hexdigest(),)) == 1
        assert bytes(one("SELECT body FROM sports_history.alpha_raw WHERE path='reuse-shared'")) == b
        assert one("SELECT count(*) FROM sports_history.observation WHERE publisher=%s AND sha256=%s",
                   (PEER,sha256(b).hexdigest())) == 2
        role(PEER_WRITER)
        begin("common-p", "2", [member("one", "p/3", c, supersedes="p/1")])
        put("common-p", "2", "one", c)
        new = publish("common-p", "2")
        assert new > pub
        begin("common-p", "contradiction", [member("one", "p/1", c)])
        fail_as("23505", lambda: put("common-p", "contradiction", "one", c))
        fail_as("55000", lambda: publish("common-p", "contradiction"))
        begin("common-p", "dangling", [member("one", "p/4", c, supersedes="absent")])
        put("common-p", "dangling", "one")
        fail_as("23503", lambda: publish("common-p", "dangling"))
        role("sports_share_peer_reader")
        assert one("SELECT count(*) FROM sports_history.peer_files WHERE receipt_id='p/3' AND supersedes_receipt_id='p/1'")==1
        assert one("SELECT count(*) FROM sports_history.peer_versions WHERE version='contradiction'")==0
        assert bytes(one("SELECT body FROM sports_history.peer_raw WHERE batch_id=%s AND path='one'", (pub,))) == b
        role(ALPHA_WRITER)
        fail_as("22023", lambda: begin("common-a","malformed",[],raw=b'{"format":"a","format":"b"}'))
        fail_as("23514", lambda: begin("common-a","bad-path",[member("../a","alpha/invalid",b)]))
        fail_as("23505", lambda: begin("common-a","twice",[member("x","alpha/one",b),member("x","alpha/two",b)]))
        fail_as("22023", lambda: begin("common-a","bad-time",[member("x","alpha/t",b,observed_at="2025-01-31 23:00:00")]))
        role(OWNER)
        fail_as("55000", lambda: current.execute("UPDATE sports_history.observation SET source='changed'"))
        assert one("SELECT count(*) FROM sports_history.version WHERE version IN ('malformed','bad-path','twice','bad-time')")==0

        # A single connection stages a complete 2,000-path manifest, binary-safe
        # COPY in two transactions, and resumes from the exact missing members.
        bulk = [(f"division/{i:04d}/历史", f"bulk/{i}", f"sample-{i % 10}".encode()) for i in range(2000)]
        members = [member(path, receipt, body) for path, receipt, body in bulk]
        key = begin("copy-job", "bulk", members)
        current.execute("CREATE TEMP TABLE transfer (path text PRIMARY KEY,body bytea)")
        for start in (0, 1000):
            with current.transaction():
                with current.cursor().copy("COPY transfer (path,body) FROM STDIN") as copy:
                    for path, receipt, body in bulk[start:start + 1000]:
                        copy.write_row((path, body))
                current.execute("SELECT sports_history.put_file('copy-job','bulk',path,body) FROM transfer").fetchall()
                current.execute("TRUNCATE transfer")
            assert one("SELECT count(*) FROM sports_history.missing_files('copy-job','bulk')") == 1000 - start
        cur = publish("copy-job", "bulk")
        assert begin("copy-job", "bulk", members) == key and publish("copy-job", "bulk") == cur
        assert one("SELECT count(*) FROM sports_history.alpha_files WHERE batch_id=%s", (cur,)) == 2000
        assert one("SELECT count(DISTINCT sha256) FROM sports_history.alpha_raw WHERE batch_id=%s", (cur,)) == 10
        assert one("SELECT count(*) FROM sports_history.peer_files WHERE batch_id=%s", (cur,)) == 0

        role(ALPHA_WRITER)
        begin("common-a", "ordered-1", [])
        begin("common-a", "ordered-2", [])
        with connect() as first, connect() as second, ThreadPoolExecutor(max_workers=1) as pool:
            first.autocommit = False
            first.execute(f"SET ROLE {ALPHA_WRITER}")
            first_id = first.execute("SELECT sports_history.publish_batch('common-a','ordered-1')").fetchone()[0]
            second.execute(f"SET ROLE {ALPHA_WRITER}")
            future = pool.submit(second.execute, "SELECT sports_history.publish_batch('common-a','ordered-2')")
            try:
                future.result(timeout=0.15)
                raise AssertionError("Uncommitted publication did not hold its cursor")
            except TimeoutError:
                pass
            first.commit()
            assert future.result(timeout=5).fetchone()[0] > first_id
        role(OWNER)
        current.execute("GRANT SELECT ON sports_history.payload TO sports_share_peer_reader")
        try:
            psql(HERE / "schema.psql")
        except AssertionError as err:
            assert "Unexpected existing owner or database object grant" in str(err)
        else:
            raise AssertionError("Permission drift accepted")
        current.execute("REVOKE SELECT ON sports_history.payload FROM sports_share_peer_reader")
        psql(HERE / "schema.psql")
    finally:
        current.close()


def test_new_version_reuses_proved_originals_without_transfer(connect, psql, *, pg_bin=None):
    """Cold publishers share only bodies that the production writer can prove for its audience."""
    sys.path.insert(0, str(HERE.parents[3]))
    from tools.shared_history import bulk_publish

    # Use the exact installer names in a second database inside this disposable socket-only cluster.
    demo = "pm_shared_sports_pilot"
    writer = "pm_history_center_writer"
    with connect("postgres") as admin:
        for login in (writer, "pm_history_public_read"):
            admin.execute(f"CREATE ROLE {login} LOGIN")
            admin.execute(f"COMMENT ON ROLE {login} IS 'Two-project history archive role v1'")
        admin.execute(f"GRANT {ALPHA_WRITER}, {PEER_WRITER} TO {writer}")
        admin.execute(f"CREATE DATABASE {demo} OWNER {OWNER}")
        admin.execute(f"COMMENT ON DATABASE {demo} IS 'Shared sports OpenFootball pilot, managed objects v1'")
    psql(PILOT / "schema.sql", "-d", demo, "-c", f"SET ROLE {OWNER}", "-v", f"target_db={demo}")
    psql(HERE / "schema.psql", "-d", demo)
    psql(HERE / "access.psql", "-d", demo)

    with TemporaryDirectory(prefix="history-bulk-reuse-") as tmp:
        root = Path(tmp)
        for name in ("catalogs", "manifests", "blobs"):
            (root / name).mkdir()

        class LocalGateway:
            def __init__(self):
                self.uploaded = 0
                self.originals = []

            @contextmanager
            def stage(self, files):
                payload = bytearray()
                for file, digest, size in files:
                    data = file.read_bytes()
                    assert sha256(data).hexdigest() == digest and len(data) == size
                    if file.parent == root / "blobs":
                        self.originals.append(digest)
                    payload.extend(data)
                self.uploaded += len(payload)
                tag = sha256(payload).hexdigest()
                dest = root / "pm-shared-history-bulk-v1" / tag
                dest.mkdir(parents=True, exist_ok=True)
                (dest / "body.bin").write_bytes(payload)
                yield tag

            def sql(self, statement):
                script = root / "request.psql"
                script.write_text(f"\\setenv LOCALAPPDATA {root}\nSET ROLE {writer};\n" + statement)
                return psql(script, "-d", demo, "-At").splitlines()

        def fresh(dataset, version, scope, source_bodies, *, cached=None):
            publisher = PEER if dataset.startswith("peer-") else ALPHA
            rows = []
            for i, body in enumerate(source_bodies):
                row = member(f"original-{i}", f"{dataset}/{version}/{i}", body)
                (root / "blobs" / row["sha256"]).write_bytes(body)
                rows.append(row)
            raw = canonical(dict(format="shared-history-v1", dataset_id=dataset, version=version, files=rows))
            digest = sha256(raw).hexdigest()
            path = Path("manifests") / (digest + ".json")
            (root / path).write_bytes(raw)
            entry = dict(dataset_id=dataset, version=version, manifest=str(path), manifest_sha256=digest,
                         publisher=publisher, source="fixture-source", audience=scope, rights_basis="isolated fixture")
            gateway = LocalGateway()
            bulk_publish.publish(gateway, root / "catalogs/approved", entry,
                                 cached if cached is not None else {}, root / "receipts")
            receipt = json.loads((root / "receipts" / (digest+".json")).read_bytes())
            return gateway, receipt

        own, shared, peer, unseen = b"private alpha", b"shared source", b"private peer", b"new original"
        for dataset, scope, body in (("alpha-history","alpha",own), ("peer-public","shared",shared),
                                     ("peer-private","peer",peer)):
            gateway, _ = fresh(dataset, "first", scope, [body])
            assert len(gateway.originals) == 1
        gateway, receipt = fresh("alpha-history", "owner's next full list", "alpha", [own,shared,own])
        assert gateway.uploaded > 0 and gateway.originals == []  # New manifest, no original-body frame.
        assert receipt["original_bytes_staged"] == receipt["original_wire_bytes_acknowledged"] == 0
        unverified = {sha256(peer).hexdigest()}
        gateway, receipt = fresh("alpha-history", "later", "alpha", [peer,unseen],
                                 cached={"alpha": unverified.copy(), "shared": unverified.copy()})
        assert gateway.originals == [sha256(body).hexdigest() for body in (peer, unseen)]
        assert receipt["original_bytes_staged"] == len(peer) + len(unseen)
        gateway, _ = fresh("alpha-public", "first", "shared", [own])
        assert gateway.originals == [sha256(own).hexdigest()]
        with connect(demo) as verify:
            assert verify.execute("SELECT count(*) FROM pg_largeobject_metadata").fetchone() == (0,)

    from access_fingerprint_checks import check_access_fingerprint

    check_increment_and_restore(connect, psql, demo, writer)
    check_access_fingerprint(connect, psql, HERE, demo)
    if pg_bin is not None:
        roundtrip_archive(pg_bin, connect, psql, demo)


def check_increment_and_restore(connect, psql, demo, writer):
    coverage = "alpha-history-increment-coverage"
    data = "alpha-runtime-orderbook-responses-increments"
    research = "alpha-research-football-increments"
    first = "20261202T000000Z_20261202T010000Z"
    second = "20261202T010000Z_20261202T020000Z"
    competing = "20261202T010000Z_20261202T030000Z"
    with connect(demo) as db:
        db.execute(f"SET ROLE {writer}")

        def begin(dataset, version, summary=None):
            db.execute("SELECT sports_history_access.register_dataset(%s,%s,'synthetic increment','alpha','test')",
                       (dataset, ALPHA))
            body = canonical(summary) if summary is not None else None
            files = [] if body is None else [member("summary.json", f"increment/{version}/summary", body)]
            raw = canonical(dict(format="shared-history-v1", dataset_id=dataset, version=version, files=files))
            digest = sha256(raw).hexdigest()
            db.execute("SELECT sports_history.begin_batch(%s,%s,%s,%s)", (dataset, version, raw, digest))
            if body is not None:
                db.execute("SELECT sports_history.put_file(%s,%s,'summary.json',%s)", (dataset, version, body))
            return digest

        seed = begin(coverage, first)
        previous = db.execute("SELECT sports_history.publish_batch(%s,%s)", (coverage, first)).fetchone()[0]
        predecessor = {"batch_id": previous, "version": first, "manifest_sha256": seed}
        data_hash = begin(data, second)
        research_hash = begin(research, second)
        required = {data: data_hash, research: research_hash}
        summary_hash = begin(coverage, second, {"predecessor": predecessor, "data_manifests": required})
        begin(coverage, competing, {"predecessor": predecessor, "data_manifests": {}})
        def publish(conn, dataset, version, siblings="{}"):
            return conn.execute("SELECT sports_history_access.publish_increment(%s,%s,%s,%s,%s::jsonb)",
                                (dataset, version, previous, seed, siblings)).fetchone()[0]
        siblings = json.dumps(required)
        fail_as("55000", lambda: publish(db, coverage, second, siblings))
        fail_as("55000", lambda: publish(db, coverage, second))
        fail_as("22023", lambda: publish(db, data, second, siblings))
        db.autocommit = False
        data_id = publish(db, data, second)
        with connect(demo) as other, ThreadPoolExecutor(max_workers=1) as pool:
            other.execute(f"SET ROLE {writer}")
            future = pool.submit(publish, other, coverage, competing)
            try:
                future.result(timeout=0.15)
                raise AssertionError("competing increment ignored the publication lock")
            except TimeoutError:
                pass
            db.commit()
            fail_as("55000", lambda: future.result(timeout=5))
        assert publish(db, data, second) == data_id
        db.commit()
        db.autocommit = True
        fail_as("55000", lambda: publish(db, coverage, second, json.dumps({data: data_hash})))
        fail_as("55000", lambda: publish(db, coverage, second, siblings))
        research_id = publish(db, research, second)
        fail_as("55000", lambda: publish(db, coverage, second, json.dumps({**required, "extra": data_hash})))
        published = publish(db, coverage, second, siblings)
        assert published > research_id > data_id
        assert publish(db, coverage, second, siblings) == published
        fail_as("55000", lambda: publish(db, coverage, second))
        empty = "20261202T020000Z_20261202T030000Z"
        empty_hash = begin(coverage, empty, {"predecessor": {"batch_id": published, "version": second,
                                                             "manifest_sha256": summary_hash}, "data_manifests": {}})
        newest = db.execute("SELECT sports_history_access.publish_increment(%s,%s,%s,%s,'{}')",
                            (coverage, empty, published, summary_hash)).fetchone()[0]
        assert newest > published
        extra = "alpha-research-late-increments"
        begin(extra, second)
        fail_as("23505", lambda: db.execute("SELECT sports_history_access.publish_increment(%s,%s,%s,%s,'{}')",
                                            (extra, second, newest, empty_hash)))
        with connect(demo) as verify:
            assert verify.execute("SELECT count(*) FROM sports_history.alpha_versions WHERE dataset_id=%s",
                                  (extra,)).fetchone() == (0,)
        assert publish(db, coverage, second, siblings) == published
    before = json.loads(psql(HERE / "restore-inventory.psql", "-d", demo, "-At"))
    assert before["tables"]["increment_successor"]["rows"] == 2
    assert before["tables"]["installation"]["rows"] == 1
    psql(HERE / "schema.psql", "-d", demo)
    assert before == json.loads(psql(HERE / "restore-inventory.psql", "-d", demo, "-At"))
    with connect(demo) as admin:
        admin.execute("ALTER TABLE sports_history_access.increment_successor ADD COLUMN unexpected int")
        try:
            psql(HERE / "access.psql", "-d", demo)
        except AssertionError:
            assert admin.execute("SELECT count(*) FROM sports_history_access.increment_successor").fetchone() == (2,)
        else:
            raise AssertionError("A different successor table was accepted")
        admin.execute("ALTER TABLE sports_history_access.increment_successor DROP COLUMN unexpected")
        admin.execute("ALTER VIEW sports_history.alpha_raw SET (security_barrier=false)")
        try:
            psql(HERE / "schema.psql", "-d", demo)
        except AssertionError as err:
            assert "definition fingerprint differs: v:alpha_raw" in str(err)
        else:
            raise AssertionError("Drifted view passed schema reinstallation")
        admin.execute("ALTER VIEW sports_history.alpha_raw SET (security_barrier=true)")
        admin.execute("ALTER FUNCTION sports_history.publish_batch(text,text) SET statement_timeout='5s'")
        try:
            psql(HERE / "schema.psql", "-d", demo)
        except AssertionError as err:
            assert "definition fingerprint differs: f:sports_history.publish_batch" in str(err)
        else:
            raise AssertionError("Drifted function passed schema reinstallation")
        admin.execute("ALTER FUNCTION sports_history.publish_batch(text,text) RESET statement_timeout")


def roundtrip_archive(pg_bin, connect, psql, demo):
    """Compare a single source snapshot with its full restore on a second disposable cluster."""
    env = {"PATH": os.defpath, "LC_ALL": "C", "PGPASSFILE": os.devnull}
    with TemporaryDirectory(prefix="history-synthetic-dump-") as tmp:
        archive = Path(tmp) / "history.dump"

        def pg(command, connection, *args):
            child = subprocess.run([pg_bin / command, "-h", connection.info.host, "-U", connection.info.user,
                                    "-d", demo, *args], env=env, stdin=subprocess.DEVNULL, capture_output=True)
            if child.returncode:
                raise AssertionError(f"{command} failed in the disposable cluster, exit {child.returncode}")

        with connect(demo) as source, source.transaction():
            source.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
            snapshot = source.execute("SELECT pg_export_snapshot()").fetchone()[0]
            inventory = json.loads(psql(HERE / "restore-inventory.psql", "-d", demo, "-At",
                                        "-v", f"snapshot_id={snapshot}"))
            pg("pg_dump", source, "-Fc", "--snapshot", snapshot, "-f", archive)
        with cluster(pg_bin) as (restored, restored_psql):
            with restored("postgres") as admin:
                for login in ("pm_history_center_writer", "pm_history_public_read"):
                    admin.execute(f"CREATE ROLE {login} LOGIN")
                admin.execute(f"CREATE DATABASE {demo} OWNER {OWNER} TEMPLATE template0")
            with restored(demo) as target:
                pg("pg_restore", target, "--exit-on-error", "--single-transaction", archive)
            second = json.loads(restored_psql(HERE / "restore-inventory.psql", "-d", demo, "-At"))
            assert second == inventory
            print("synthetic two-cluster dump/restore inventoried", len(second["tables"]), "nonempty tables",
                  "dump_sha256", sha256(archive.read_bytes()).hexdigest())


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pg-bin", type=Path, required=True)
    parser.add_argument("--pilot-original", type=Path, required=True)
    args = parser.parse_args()
    print("start", datetime.now(timezone.utc).isoformat(timespec="seconds"), flush=True)
    with cluster(args.pg_bin) as setup:
        run(*setup, args.pilot_original.read_bytes())
        test_new_version_reuses_proved_originals_without_transfer(*setup, pg_bin=args.pg_bin)
    print("shared history native regression passed", datetime.now(timezone.utc).isoformat(timespec="seconds"))
