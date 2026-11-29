"""Export the existing, published sports paper business schema through its verified local session."""

from pathlib import Path
import re
import subprocess
from time import monotonic


BUSINESS_SCHEMA = "football_notify"
_HEADER = re.compile(r"-- Name: .+; Type: [A-Z ]+; Schema: [^;]+; Owner: .+")


def _normalize_dump(raw):
    """Remove generated psql keys and dump headings, keeping every definition in dump order."""
    lines = raw.decode("utf-8").splitlines()
    starts = [i for i, line in enumerate(lines) if line.startswith("\\restrict ")]
    ends = [i for i, line in enumerate(lines) if line.startswith("\\unrestrict ")]
    if len(starts) != 1 or len(ends) != 1 or starts[0] >= ends[0]:
        raise ValueError("unrecognized PostgreSQL dump controls")
    key = lines[starts[0]].removeprefix("\\restrict ")
    if not re.fullmatch(r"[a-zA-Z0-9]+", key) or lines[ends[0]] != "\\unrestrict " + key:
        raise ValueError("mismatched PostgreSQL dump controls")
    kept = []
    for index, line in enumerate(lines):
        if index in (starts[0], ends[0]):
            continue
        if (line in {"--", "-- PostgreSQL database dump", "-- PostgreSQL database dump complete"}
                or re.fullmatch(r"-- Dumped (from database|by pg_dump) version .+", line)
                or _HEADER.fullmatch(line)):
            continue
        if line.startswith(("--", "\\")):
            raise ValueError("unexpected dump comment or psql command")
        kept.append(line)
    sql = "\n".join(kept).strip() + "\n"
    # A changed object class or a quoted routine body needs a fresh source review.
    if ("$$" in sql or re.search(r"\$[A-Za-z_][A-Za-z_0-9]*\$", sql)
            or re.search(r"(?im)^\s*(?:INSERT|COPY|DO|GRANT|REVOKE|CREATE (?:FUNCTION|PROCEDURE|FOREIGN|SERVER|"
                         r"USER|ROLE|PUBLICATION|SUBSCRIPTION)|SECURITY LABEL|SELECT pg_catalog\.setval)\b", sql)):
        raise ValueError("dump is outside the registered business definitions")
    return sql.encode("utf-8")


def export_business_schema(connection, pg_dump, scope, *, timeout_seconds=60):
    """Read definitions from the caller's current transaction snapshot; never execute the dump.

    psycopg connection must be the existing application-validated Unix socket connection, already
    inside an explicit transaction. A baseline transaction may own its serialization locks.
    """
    if type(timeout_seconds) not in (int, float) or not 0 < timeout_seconds <= 60:
        raise ValueError("business export requires a finite timeout between zero and sixty seconds")
    deadline = monotonic() + timeout_seconds

    def remaining():
        seconds = deadline - monotonic()
        if seconds <= 0:
            raise ValueError("business schema export exceeded its deadline")
        return seconds

    if scope != BUSINESS_SCHEMA or connection.info.transaction_status.name != "INTRANS":
        raise ValueError("expected the registered business scope and an existing transaction")
    fields = connection.execute(
        "SELECT current_setting('server_version_num')::int / 10000 AS major, "
        "inet_client_addr() IS NULL AS local, current_setting('listen_addresses') = '' AS private, "
        "current_database() = %s AND current_user = %s AS peer_matches, "
        "current_setting('transaction_isolation') AS isolation, has_schema_privilege(%s, 'USAGE') AS usage",
        (connection.info.dbname, connection.info.user, scope),
    ).fetchone()
    if (fields["major"] != 18 or not fields["local"] or not fields["private"] or not fields["usage"]
            or not fields["peer_matches"] or not Path(connection.info.host).is_absolute()
            or fields["isolation"] not in ("read committed", "repeatable read", "serializable")):
        raise ValueError("business schema export connection is outside the registered scope")
    env = {"PATH": "/usr/bin:/bin", "LANG": "C", "LC_ALL": "C", "HOME": "/nonexistent",
           "PGHOST": connection.info.host, "PGPORT": str(connection.info.port),
           "PGDATABASE": connection.info.dbname, "PGUSER": connection.info.user,
           "PGPASSFILE": "/nonexistent/fx50-no-password-file", "PGSERVICEFILE": "/dev/null",
           "PGCONNECT_TIMEOUT": "5", "PGOPTIONS": "-c default_transaction_read_only=on",
           "PGSSLMODE": "disable", "PGGSSENCMODE": "disable"}
    executable = str(Path(pg_dump).resolve(strict=True))
    version = subprocess.run([executable, "--version"], env=env, stdin=subprocess.DEVNULL,
                             capture_output=True, timeout=min(5, remaining()))
    if version.returncode or not re.match(rb"pg_dump \(PostgreSQL\) 18(?:\.|\s|$)", version.stdout):
        raise ValueError("business export requires the matching PostgreSQL major")
    snapshot = connection.execute("SELECT pg_export_snapshot() AS snapshot").fetchone()["snapshot"]
    command = [executable, "--format=plain", "--schema-only", "--strict-names", "--schema", scope,
               "--no-owner", "--no-privileges", "--no-comments", "--no-security-labels",
               "--no-publications", "--no-subscriptions", "--no-tablespaces", "--no-password",
               "--lock-wait-timeout=5s", "--snapshot", snapshot]
    try:
        read = subprocess.run(command, env=env, stdin=subprocess.DEVNULL, capture_output=True, timeout=remaining())
    except (OSError, subprocess.TimeoutExpired):
        raise ValueError("business schema dump failed or timed out") from None
    if read.returncode or read.stderr.strip() or not 0 < len(read.stdout) < 4 * 1024 * 1024:
        raise ValueError("business schema dump failed its process checks")
    return _normalize_dump(read.stdout)
