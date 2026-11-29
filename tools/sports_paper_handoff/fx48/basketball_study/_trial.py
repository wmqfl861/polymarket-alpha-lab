"""Run one test lane, called by verify_native with selectors for its newly created database."""

from contextlib import redirect_stdout
from dataclasses import replace
from datetime import UTC, datetime
from email.message import Message
import gzip
from hashlib import file_digest, sha256
from io import BytesIO, StringIO
import json
import os
from pathlib import Path
import sys
from threading import Lock
from types import ModuleType
from unittest.mock import patch
from urllib import error, request, response
from urllib.parse import parse_qs, urlsplit

REPO = Path(__file__).resolve().parents[4]
NOW = datetime(2026, 11, 19, 1, 0, tzinfo=UTC)
ARCHIVE = REPO / "docs/paper-sim/research/league-admission-20261119/nba/espn-scoreboard-20261118.json.gz"
SCOREBOARD_SHA = "98c3dd4a98da872f0d0c822bc497e859f9e2d1cc469d3f2ce9ff3c055bee2dc8"


def canonical_sha(value):
    raw = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()
    return sha256(raw).hexdigest()


def capture(invoke):
    output = StringIO()
    with redirect_stdout(output):
        invoke()
    return json.loads(output.getvalue())


def assert_refused(db, field, value, reason):
    original = getattr(db, field)
    try:
        setattr(db, field, value)
        try:
            with db.connect():
                raise AssertionError("unverified application database accepted")
        except db.StoreError as error:
            assert error.args == (reason,)
    finally:
        setattr(db, field, original)


def expect_failure(db, reason):
    try:
        with db.connect():
            raise AssertionError("unverified native session accepted")
    except db.StoreError as err:
        assert err.args == (reason,), type(err).__name__


def verify_candidate_guard(db, peer, decoy_socket):
    with patch.dict(os.environ, {"PAL_PG_DATABASE": ""}):
        expect_failure(db, "sports_database_binding_missing")
    with patch.dict(os.environ, {"PGSERVICE": "invalid-fixture"}):
        expect_failure(db, "sports_database_libpq_override_rejected")
    with patch.dict(os.environ, {"PAL_PG_DATABASE": "postgres"}):
        expect_failure(db, "sports_database_identity_mismatch")
    # The second private postmaster has the same role, database, ledger entry and otherwise identical schema.
    trusted = peer.registered_postmaster()
    with patch.object(peer, "registered_postmaster", return_value=replace(trusted, socket_dir=Path(decoy_socket))):
        expect_failure(db, "sports_database_identity_mismatch")
    with db.connect() as fixture:
        fixture.execute("ALTER SCHEMA football_notify_migrations OWNER TO pg_database_owner")
        try:
            expect_failure(db, "sports_database_identity_mismatch")
        finally:
            fixture.execute("ALTER SCHEMA football_notify_migrations OWNER TO CURRENT_USER")
        fixture.execute("UPDATE football_notify_migrations.history SET recorded_at = recorded_at - interval '1 second'")
        try:
            expect_failure(db, "sports_database_identity_mismatch")
        finally:
            fixture.execute("UPDATE football_notify_migrations.history SET recorded_at = recorded_at + interval '1 second'")
    return {"missing_selector_refused": True, "libpq_override_refused": True, "wrong_database_refused": True,
            "other_postmaster_with_identical_adoption_row_refused": True, "wrong_adoption_owner_refused": True,
            "wrong_adoption_timestamp_refused": True, "trusted_peer_from_kernel": True}


def read_business_rows(db):
    with db.connect(read_only=True) as conn:
        study = conn.execute("SELECT study_day, report, observed_at, xmin::text AS xmin FROM basketball_daily_study").fetchall()
        caches = conn.execute("SELECT cache_key, payload, xmin::text AS xmin FROM source_cache ORDER BY cache_key").fetchall()
        assert conn.execute("SELECT current_setting('transaction_read_only') AS mode").fetchone()["mode"] == "on"
    return study, caches


def main():
    case, reference, decoy_socket = sys.argv[1:]
    sys.path.insert(0, str(REPO / "src"))
    if case == "published":
        sys.path.insert(0, reference)
        # An unused top-level dependency of this historical multipurpose launcher.
        sys.modules["football_daily"] = ModuleType("football_daily")
        import basketball_models as models
        import football_feed as common
        import football_store as db
        import sports_runtime as daily

        invoke = daily.main
        sys.argv = ["sports_runtime.py", "basketball-study"]
    else:
        assert case == "candidate"
        from polymarket_alpha_lab.papersim.basketball_study import __main__, daily, database as db, models, public_data as common

        from polymarket_alpha_lab.papersim import sports_paper_peer as peer

        # Substitute only systemd's registered test unit lookup. Inspect /proc, the Unix peer and ledger for real.
        test_pid = int((Path(os.environ["PAL_PG_DATA_DIR"]) / "postmaster.pid").read_text().splitlines()[0])
        peer._registered_postmaster_pid = lambda: test_pid
        invoke = __main__.main
        sys.argv = ["basketball_study"]

    archived_root = Path("docs/paper-sim/research/league-admission-20261119")
    validation_tool = Path("tools/wp_nba_validate.py")
    assert models.ARCHIVE.samefile(REPO / archived_root)
    assert (models.PROJECT / validation_tool).samefile(REPO / validation_tool)
    archive_prefixes = tuple(str(root) + "/" for root in (models.ARCHIVE, REPO / archived_root))
    tool_paths = {str(path / validation_tool) for path in (models.PROJECT, REPO)}
    resources = set()
    wire = gzip.decompress(ARCHIVE.read_bytes())
    assert sha256(wire).hexdigest() == SCOREBOARD_SHA
    counts = {"retained_scoreboard": 0, "other_public_request_unavailable": 0, "forbidden_external_calls": 0}
    counter_lock = Lock()

    def audit(event, args):
        if event == "open" and isinstance(args[0], str):
            path = args[0]
            for prefix in archive_prefixes:
                if path.startswith(prefix):
                    resources.add(archived_root / path.removeprefix(prefix))
                    break
            if path in tool_paths:
                resources.add(validation_tool)
        if ((event == "socket.connect" and not isinstance(args[1], str))
                or event in {"socket.getaddrinfo", "subprocess.Popen", "os.system"}):
            with counter_lock:
                counts["forbidden_external_calls"] += 1
            raise RuntimeError("external access disabled")

    def public_transport(self, req, *args, **kwargs):
        url = req.full_url
        parsed = urlsplit(url)
        fixture = (parsed.hostname == "site.api.espn.com" and parsed.path.endswith("/nba/scoreboard")
                   and parse_qs(parsed.query).get("dates") == ["20261118"])
        with counter_lock:
            counts["retained_scoreboard" if fixture else "other_public_request_unavailable"] += 1
        if not fixture:
            raise error.URLError("archived response unavailable")
        headers = Message()
        headers["Content-Type"] = "application/json"
        headers["Content-Length"] = str(len(wire))
        return response.addinfourl(BytesIO(wire), headers, url, code=200)

    sys.addaudithook(audit)
    request.OpenerDirector.open = public_transport
    common._clock = lambda start: lambda: start
    db.db_now = lambda conn: NOW

    if case == "published":
        assert_refused(db, "DATABASE", "", "notification_postgres_scope_unconfigured")
        assert_refused(db, "PGDATA", str(Path(db.PGDATA) / "different"), "notification_postgres_scope_mismatch")
        guard_checks = {"missing_selector_refused": True, "wrong_data_directory_refused": True}
    else:
        guard_checks = verify_candidate_guard(db, peer, decoy_socket)
        assert capture(lambda: __main__.main(["--check-database"])) == {
            "state": "ready", "read_only": True, "tables_verified": 2, "write_privileges_verified": True,
        }
        assert read_business_rows(db) == ([], [])
        guard_checks["readonly_cli_preflight_without_business_writes"] = True
        # Historical location selectors cannot redirect the package after the service identity has been resolved.
        os.environ.update({"PAL_PG_DATA_DIR": "/absent", "PAL_PG_SOCKET_DIR": decoy_socket, "PAL_PG_PORT": "invalid"})
    with db.connect() as other:
        other.execute("SELECT pg_advisory_lock(%s,%s)", (db.LOCK_NAMESPACE, daily.PUBLIC_LOCK))
        assert capture(invoke) == {"state": "public_update_running"}
    assert read_business_rows(db) == ([], [])

    observations = []
    for _ in range(2):
        result = capture(invoke)
        rows, caches = read_business_rows(db)
        assert len(rows) == 1 and len(caches) == 2
        study = rows[0]
        report = study["report"]
        observations.append((
            study["xmin"],
            {
                "command_output": result, "canonical_report_sha256": canonical_sha(report),
                "report_day": study["study_day"].isoformat(), "observed_utc": study["observed_at"].isoformat(),
                "caches_sha256": {r["cache_key"]: canonical_sha(r["payload"]) for r in caches},
                "europe_scopes": sorted(report["europe"]), "covered_dates": report["coverage"]["attempted_dates"],
            },
        ))
    assert observations[0] == observations[1]
    assert counts["retained_scoreboard"] > 0 and counts["forbidden_external_calls"] == 0
    archived_games, archived_markets = models.nba_archive("2026-27")
    result = observations[0][1]
    assert result["canonical_report_sha256"] == "24fda1ff37ba5fdc039d8dc42e953269b18029564ceb768143fdecaae24ab8af"
    artifact_hashes = {}
    for relative in sorted(resources):
        path = REPO / relative
        if path.is_file():
            with path.open("rb") as artifact:
                artifact_hashes[str(relative)] = file_digest(artifact, "sha256").hexdigest()
    assert str(archived_root / "nba/games-2026-27.json.gz") in artifact_hashes
    print(json.dumps({
        "research_file_sha256": artifact_hashes,
        "result": result, "stable_repeat_report": True, "empty_after_concurrent_refusal": True,
        "guard_checks": guard_checks,
        "retained_scoreboard_sha256": SCOREBOARD_SHA, "retained_scoreboard_events": len(json.loads(wire)["events"]),
        "archived_games": len(archived_games), "archived_markets": len(archived_markets),
        "http_observations": counts,
    }, sort_keys=True))


if __name__ == "__main__":
    main()
