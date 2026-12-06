"""Verify the live scan's two database bindings across the CLI and discovery boundary."""

from contextlib import nullcontext
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from hashlib import sha256
import json
from pathlib import Path
import sys
from unittest.mock import Mock, MagicMock

import pytest

from polymarket_alpha_lab.papersim import snapshots, store_psycopg
from polymarket_alpha_lab.papersim.store import PapersimStoreError
from polymarket_alpha_lab.papersim.football_scan import __main__ as cli
from polymarket_alpha_lab.papersim.football_scan import database, pitchapi, public_data
from polymarket_alpha_lab.papersim.football_scan import pitchapi_lineups, pitchapi_focus
from tests.test_papersim_capture_marks_native import _D1_NATIVE, d1_capture_project as d1_capture_project


@pytest.fixture
def queue(monkeypatch):
    queue = MagicMock()
    queue.transaction.side_effect = nullcontext
    queue_connect = Mock(return_value=nullcontext(queue))
    monkeypatch.setattr(cli, "connect", queue_connect)
    monkeypatch.setattr(database, "binding", Mock())
    monkeypatch.setattr(database, "lock_scan", Mock(return_value=True))
    monkeypatch.setattr(database, "db_now", Mock(return_value=datetime(2026, 12, 6, tzinfo=UTC)))
    monkeypatch.setattr(database, "CalendarEvents", Mock(return_value=None))
    monkeypatch.setattr(database, "source_cache", Mock(return_value={}))
    monkeypatch.setattr(database, "lock_queue", Mock())
    monkeypatch.setattr(database, "save_source_cache", Mock())
    monkeypatch.setattr(database, "save_scan_state", Mock())
    return queue, queue_connect


@pytest.mark.parametrize("configured", [True, False])
def test_scan_opens_verified_archive_separately_and_closes_it(configured, monkeypatch, tmp_path, queue, capsys):
    if configured:
        monkeypatch.setenv("PAPERSIM_MANAGED_REPO_ROOT", str(tmp_path))
        root = tmp_path
    else:
        monkeypatch.delenv("PAPERSIM_MANAGED_REPO_ROOT", raising=False)
        root = Path(cli.__file__).resolve().parents[4]
    archive = MagicMock()
    archive._papersim_managed_root = root
    archive.__enter__.return_value = archive
    connect_archive = Mock(return_value=archive)
    monkeypatch.setattr(cli, "connect_managed", connect_archive)

    def discover(_started, *, pitchapi_connection, **_kwargs):
        assert pitchapi_connection is archive
        assert pitchapi.PitchAPIClient(pitchapi_connection).connection is archive
        return [], {"partial": False}

    monkeypatch.setattr(public_data, "discover", discover)
    assert cli.main([]) == 0
    assert json.loads(capsys.readouterr().out)["state"] == "complete"
    business, connect = queue
    connect.assert_called_once_with(read_only=False)
    database.binding.assert_called_once_with(business)
    database.lock_queue.assert_called_once_with(business)
    connect_archive.assert_called_once_with(root)
    archive.__exit__.assert_called_once()


def test_archive_unavailable_records_the_source_error_and_keeps_fixture_discovery(monkeypatch, queue, capsys):
    monkeypatch.setattr(cli, "connect_managed", Mock(side_effect=OSError("private configuration detail")))

    def discover(started, *, pitchapi_connection, **_kwargs):
        assert pitchapi_connection is None
        fixture = {"id": "public-fixture", "league": "epl", "home": "Home", "away": "Away",
                   "kickoff": (started + timedelta(hours=2)).isoformat()}
        return [fixture], {"partial": False, "model_partial": True, "sources": {"gamma": {"rows": 1}}}

    monkeypatch.setattr(public_data, "discover", discover)
    monkeypatch.setattr(cli.service, "replace_fixture", Mock(return_value={"id": "public-fixture"}))
    assert cli.main([]) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["fixtures"] == 1
    assert result["model_state"] == "blocked"
    assert result["sources"]["gamma"] == {"rows": 1}
    assert result["sources"]["pitchapi_archive"] == {
        "state": "error", "reason": "pitchapi_archive_database_unavailable",
    }
    assert "private configuration detail" not in str(result)
    assert database.save_scan_state.call_args.args[-1] == result


@pytest.mark.parametrize("arguments", [
    ["--preview"], ["--check-database"], ["--calendar-status"],
    ["--resume-calendar", "a" * 64, "--basis", "explicit decision"],
])
def test_preview_and_maintenance_do_not_open_the_archive(arguments, monkeypatch, queue, capsys):
    connect_archive = Mock(side_effect=AssertionError("unexpected archive access"))
    monkeypatch.setattr(cli, "connect_managed", connect_archive)
    monkeypatch.setattr(cli, "calendar_command", Mock(return_value={"state": "ready"}))
    monkeypatch.setattr(cli, "preflight", Mock(return_value={"state": "ready"}))
    discovery = Mock(return_value=([], {"partial": False}))
    monkeypatch.setattr(public_data, "discover", discovery)

    assert cli.main(arguments) == 0
    output = json.loads(capsys.readouterr().out)
    connect_archive.assert_not_called()
    database.save_scan_state.assert_not_called()
    if arguments == ["--preview"]:
        assert discovery.call_args.kwargs["pitchapi_connection"] is None
        assert output["state"] == "complete"
    else:
        discovery.assert_not_called()


def test_scan_discovery_error_releases_archive_connection(monkeypatch, queue, capsys):
    archive = MagicMock()
    monkeypatch.setattr(cli, "connect_managed", Mock(return_value=archive))
    monkeypatch.setattr(public_data, "discover", Mock(side_effect=ValueError("broken input")))
    assert cli.main([]) == 1
    assert json.loads(capsys.readouterr().out) == {"state": "error", "reason": "public_discovery_unavailable"}
    archive.__exit__.assert_called_once()


@pytest.mark.parametrize("status", [200, 429])
def test_archive_error_is_classified_separately_and_retains_source_status(monkeypatch, status):
    archive = MagicMock()
    archive.execute.return_value.fetchone.return_value = None
    archive._papersim_managed_root = Path("/managed")
    client = pitchapi.PitchAPIClient(archive, transport=lambda url, headers: (status, url, b"{}"))
    monkeypatch.setattr(pitchapi, "_read_api_key", lambda: "test-credential")
    monkeypatch.setattr(snapshots, "register_snapshot", Mock(side_effect=PapersimStoreError("internal detail")))

    with pytest.raises(pitchapi.PitchAPIError) as failed:
        client.fetch_league_catalog()
    assert str(failed.value) == "pitchapi_archive_write_failed"
    assert failed.value.http_status == status


@pytest.mark.parametrize(("method", "reason"), [
    ("read_archived", "pitchapi_archive_read_failed"), ("fetch_json", "pitchapi_archive_transaction_failed"),
])
def test_archive_lock_or_read_failure_reports_dependency_before_any_transport(method, reason, monkeypatch):
    archive = MagicMock()
    monkeypatch.setattr(store_psycopg, "driver_error_type", lambda: RuntimeError)
    archive.execute.side_effect = RuntimeError("private driver details")
    transport = Mock(side_effect=AssertionError("unexpected request"))
    client = pitchapi.PitchAPIClient(archive, transport=transport)
    with pytest.raises(pitchapi.PitchAPIError) as error:
        getattr(client, method)(pitchapi.league_catalog_url())
    assert str(error.value) == reason
    transport.assert_not_called()


def test_no_driver_preserves_lineup_refusal_and_unrelated_archive_errors(monkeypatch):
    monkeypatch.setitem(sys.modules, "psycopg", None)
    request = Mock()
    refusal = pitchapi.PitchAPIError("pitchapi_http_refused", 403, pause_sha256="a" * 64)
    request.cached.side_effect = refusal
    with pytest.raises(pitchapi.PitchAPIError) as failed:
        pitchapi_lineups._read(request, "m_abc123", datetime.now(UTC))
    assert failed.value is refusal
    request.fetch.assert_not_called()

    fault = RuntimeError("unexpected programming error")
    archive = MagicMock()
    archive.execute.side_effect = fault
    transport = Mock()
    client = pitchapi.PitchAPIClient(archive, transport=transport)
    with pytest.raises(RuntimeError) as failed:
        client.read_archived(pitchapi.league_catalog_url())
    assert failed.value is fault
    transport.assert_not_called()


def test_no_driver_focus_and_cli_preserve_domain_and_programming_failures(monkeypatch, capsys):
    from tests.test_sports_football_pitchapi_focus import fixture, NOW

    monkeypatch.setitem(sys.modules, "psycopg", None)
    row = fixture()
    dependency = Mock(side_effect=ModuleNotFoundError(name="psycopg"))
    monkeypatch.setattr(cli, "connect_managed", dependency)
    assert cli.main(["--pitchapi-status"]) == 1
    assert json.loads(capsys.readouterr().out)["reason"] == "pitchapi_archive_database_unavailable"
    fault = RuntimeError("unexpected programming error")
    dependency.side_effect = fault
    for action in (lambda: cli.main(["--pitchapi-status"]), lambda: pitchapi_focus.attach_calendars([row], NOW)):
        with pytest.raises(RuntimeError) as failed:
            action()
        assert failed.value is fault
    dependency.side_effect = ModuleNotFoundError(name="an_unrelated_component")
    with pytest.raises(ModuleNotFoundError) as failed:
        cli.main(["--pitchapi-status"])
    assert failed.value.name == "an_unrelated_component"


@_D1_NATIVE
@pytest.mark.parametrize("already_archived", [False, True])
def test_failed_receipt_rolls_back_both_rows_and_retry_reuses_original(monkeypatch, d1_capture_project, already_archived):
    raw = json.dumps({"data": [], "already_archived": already_archived}).encode()
    digest = sha256(raw).hexdigest()
    transport = Mock(side_effect=lambda url, headers: (200, url, raw))
    monkeypatch.setattr(pitchapi, "_read_api_key", lambda: "test-credential")
    attempted_receipts = []
    register = snapshots.register_snapshot

    def reject_receipt(connection, registration):
        if registration.kind == pitchapi.SNAPSHOT_RECEIPT_KIND:
            assert snapshots.read_snapshot(connection, digest)["content"] == raw
            attempted_receipts.append(registration.content_sha256)
            connection.execute("SELECT 1 / 0")
        return register(connection, registration)

    with store_psycopg.connect_managed(d1_capture_project.root) as archive:
        if already_archived:
            register(archive, snapshots.SnapshotRegistration(
                raw, pitchapi.SNAPSHOT_RAW_KIND, pitchapi.league_catalog_url(), datetime(2026, 12, 1, tzinfo=UTC),
            ))
        before = snapshots.read_snapshot(archive, digest)
        client = pitchapi.PitchAPIClient(archive, transport=transport)
        with monkeypatch.context() as fault:
            fault.setattr(snapshots, "register_snapshot", reject_receipt)
            with pytest.raises(pitchapi.PitchAPIError, match="^pitchapi_archive_write_failed$"):
                client.fetch_league_catalog()
        assert transport.call_count == 1
        assert len(attempted_receipts) == 1
        assert snapshots.read_snapshot(archive, attempted_receipts[0]) is None
        assert snapshots.read_snapshot(archive, digest) == before

        result = client.fetch_league_catalog()
        assert transport.call_count == 2
        assert result.body_sha256 == digest
        assert snapshots.read_snapshot(archive, digest)["content"] == raw
        if already_archived:
            assert snapshots.read_snapshot(archive, digest) == before
        receipt = json.loads(snapshots.read_snapshot(archive, result.receipt_sha256)["content"])
        assert receipt["body_sha256"] == digest
        assert receipt["http_status"] == 200


@_D1_NATIVE
def test_exact_owner_recovery_survives_restart_retries_same_route_and_cannot_release_next_refusal(
    monkeypatch, d1_capture_project, capsys
):
    root = d1_capture_project.root
    monkeypatch.setattr(cli, "_pitchapi_archive", lambda: store_psycopg.connect_managed(root))
    monkeypatch.setattr(cli, "connect", Mock(side_effect=AssertionError("PitchAPI touched the football queue")))
    monkeypatch.setattr(pitchapi, "_read_api_key", lambda: "test-credential")
    at = datetime.now(UTC) - timedelta(minutes=2)
    clock = lambda: at
    url = pitchapi.match_url("m_abcd99")
    other = pitchapi.shots_url("m_abcd99")
    transport = Mock(side_effect=[(401, url, b'{"error":"denied"}'), (200, url, b"<html>refused</html>"),
                                  (200, url, b'{"data":{}}')])

    def command(*args, code=0):
        assert cli.main(args) == code
        return json.loads(capsys.readouterr().out)

    def recover(digest, basis):
        with store_psycopg.connect_managed(root) as archive:
            return pitchapi.PitchAPIClient(archive).recover_source(digest, basis)

    with store_psycopg.connect_managed(root) as archive:
        snapshots.register_snapshot(archive, snapshots.SnapshotRegistration(
            b'{"source_pause":"pitchapi_http_refused","http_status":429}', "another_source", "foreign/refusal", at))
        assert command("--pitchapi-status") == {"scope": "pitchapi", "status": "active", "last_recovery": None}
        client = pitchapi.PitchAPIClient(archive, clock=clock, transport=transport)
        with pytest.raises(pitchapi.PitchAPIError, match="pitchapi_http_refused") as denied:
            client.fetch_json(url)
        first = command("--pitchapi-status")
        first_id = first["pause_sha256"]
        assert first["status"] == "paused" and first["http_status"] == 401
        assert first_id == denied.value.pause_sha256
        original = snapshots.read_snapshot(archive, first_id)
        assert sha256(original["content"]).hexdigest() == first_id
        with pytest.raises(pitchapi.PitchAPIError, match="pitchapi_http_refused"):
            pitchapi.PitchAPIClient(archive, transport=transport).fetch_json(other)
        assert transport.call_count == 1
        assert command("--resume-pitchapi", "0" * 64, "--basis", "old request", code=1)["reason"] == "pitchapi_pause_reference_mismatch"
        assert command("--resume-pitchapi", first_id, "--basis", "  ", code=1)["reason"] == "pitchapi_recovery_basis_required"
        with ThreadPoolExecutor(max_workers=2) as pool:
            replies = list(pool.map(lambda _: recover(first_id, "owner approved first receipt"), range(2)))
        assert replies[0] == replies[1] and replies[0]["status"] == "active"
        released = replies[0]["last_recovery"]
        assert released["pause_sha256"] == first_id and released["basis"] == "owner approved first receipt"
        assert datetime.fromisoformat(released["recovered_utc"]).tzinfo is not None
        assert command("--resume-pitchapi", first_id, "--basis", released["basis"])["last_recovery"] == released
        assert command("--resume-pitchapi", first_id, "--basis", "different basis", code=1)["reason"] == "pitchapi_not_paused"
        with pytest.raises(pitchapi.PitchAPIError, match="pitchapi_http_refused"):
            client.read_archived(url)
        current = pitchapi.PitchAPIClient(archive, transport=transport)
        assert current.read_archived(url) is None
        with pytest.raises(pitchapi.PitchAPIError, match="pitchapi_html_refused"):
            client.fetch_json(url)
        second = command("--pitchapi-status")
        assert second["status"] == "paused" and second["http_status"] == 200
        assert second["pause_sha256"] != first_id and second["category"] == "pitchapi_html_refused"
        assert command("--resume-pitchapi", first_id, "--basis", released["basis"], code=1)["reason"] == "pitchapi_pause_reference_mismatch"
        with pytest.raises(pitchapi.PitchAPIError, match="pitchapi_html_refused"):
            current.fetch_json(other)
        assert transport.call_count == 2
        assert command("--resume-pitchapi", second["pause_sha256"], "--basis", "owner approved new receipt")["status"] == "active"
        assert current.read_archived(url) is None
        assert current.fetch_json(url).payload == {"data": {}}
        assert snapshots.read_snapshot(archive, first_id) == original
        assert transport.call_count == 3
