"""Isolated tests for the two installed sports notification scripts."""

import base64
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from hashlib import sha256
import json
import os
from pathlib import Path
import stat
import subprocess
import sys
import tempfile
from threading import Event
from types import ModuleType, SimpleNamespace

import pytest


PATCHES = Path(__file__).resolve().parents[1]
SKILLS = Path(os.environ.get("SPORTS_HANDOFF_TEST_SKILLS", Path.home() / ".codex/skills"))
SENDER = SKILLS / "hc-hermes-weixin/scripts/send_weixin.py"
CALLER = SKILLS / "paper-football-weixin/scripts/local_weixin_delivery.py"
KEY = "1" * 32
TARGET = "a" * 64
BODY = b"synthetic notification"
BODY_DIGEST = sha256(BODY).hexdigest()
PINS = {
    SENDER: ("sender.patch", "5771e04360afb0d4b487652a7e84b3aabe3a8231626c33f9fa74ba934117642f",
             "255f4949c0ecd59e4f8cad3dcdfb5cad94e7cf8b96952a4d0673281a0d98b778"),
    CALLER: ("caller.patch", "8c73bd89d0c64b35bc75648bbc8695c42fb8ffb55d9eb794a03de734c2b40f36",
             "0bef3de3a23e72649c69e10e177bb242af5073ca8d1178f7e97a7f58f04e2786"),
}
REMOTE_PINS = {
    SENDER: ("sender-remote.patch", "b5844fd5f441aaeb232d86c6275b573524f6e6072568d05086c9456a4682f0ba"),
    CALLER: ("caller-remote.patch", "15cc8838990cb7d3324f1f64e061a239b6c37a45d6e109a1b69b567018d5e049"),
}
TRANSPORT_MARGIN_CALLER_SHA256 = "f61e1a5b343a71c10c9be17fa611c7409887849acc3f6c7867a82db1bc2b30cb"


def patched_bytes(source, patch_name):
    with tempfile.NamedTemporaryFile() as original:
        original.write(source)
        original.flush()
        result = subprocess.run(["patch", "--batch", "--forward", "--fuzz=0", "-s", "-o", "-", original.name],
                                input=(PATCHES / patch_name).read_bytes(), stdout=subprocess.PIPE, check=True)
    return result.stdout


def load_script(path, monkeypatch, *, with_remote=False):
    patch, before, after = PINS[path]
    remote_patch, remote_digest = REMOTE_PINS[path]
    source = path.read_bytes()
    if sha256(source).hexdigest() == before:
        source = patched_bytes(source, patch)
        assert sha256(source).hexdigest() == after
    if with_remote and sha256(source).hexdigest() == after:
        source = patched_bytes(source, remote_patch)
    expected = {remote_digest} if with_remote else {after, remote_digest}
    if path == CALLER:
        expected.add(TRANSPORT_MARGIN_CALLER_SHA256)
    assert sha256(source).hexdigest() in expected, "the script has an unrecognized digest"
    monkeypatch.syspath_prepend(str(path.parent))
    module = ModuleType(path.stem)
    module.__file__ = str(path)
    exec(compile(source, str(path), "exec"), module.__dict__)
    return module


def forbidden(*args, **kwargs):
    pytest.fail("unexpected transport or binding access")


@pytest.fixture
def sender(tmp_path, monkeypatch, request):
    module = load_script(SENDER, monkeypatch, with_remote=getattr(request, "param", False))
    state = tmp_path / "state"
    state.mkdir(mode=0o700)
    script = tmp_path / "synthetic-script"
    script.write_text("synthetic command", encoding="ascii")
    module.STATE_DIR = state
    module.REMOTE_SCRIPT = script
    module.resolve_binding = lambda: ("synthetic-machine", TARGET, None)
    module.subprocess = SimpleNamespace(run=forbidden, TimeoutExpired=subprocess.TimeoutExpired,
                                        CalledProcessError=subprocess.CalledProcessError,
                                        SubprocessError=subprocess.SubprocessError)
    return module


@pytest.fixture
def caller(monkeypatch, request):
    module = load_script(CALLER, monkeypatch, with_remote=getattr(request, "param", False))
    module._call = forbidden
    return module


def send(sender, body=BODY, **overrides):
    args = dict(expected_target=TARGET, attempt_key=KEY, body_variant="primary",
                expires_at=int(datetime.now(UTC).timestamp()) + 60, timeout_seconds=10)
    return sender.run_delivery("send", body, **(args | overrides))


def wire(report=None, **overrides):
    content = base64.b64encode(json.dumps(report).encode()).decode("ascii")
    envelope = dict(code=0, stdout=content, signal=None, timed_out=False, truncated=False)
    return SimpleNamespace(stdout=json.dumps(envelope | overrides).encode())


def valid_receipt(request):
    now = datetime.now(UTC).isoformat()
    return dict(attempt_key=request["attempt_key"], body_variant=request["body_variant"],
                target_digest=request["owner_digest"], body_digest=request["body_digest"],
                message_id_sha256=sha256(b"synthetic message ID").hexdigest(),
                send_started_at=now, confirmed_at=now)


def entry(sender):
    return sender.STATE_DIR / "receipts" / KEY


def diagnostic(sender, code):
    path = entry(sender)
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    stored = json.loads(path.read_bytes())
    assert set(stored) == {"diagnostic_code", "diagnostic_at_utc"}
    at = datetime.fromisoformat(stored["diagnostic_at_utc"])
    assert at.utcoffset() == timedelta(0)
    assert stored["diagnostic_code"] == code
    assert sender.run_delivery("receipt", b"", attempt_key=KEY) == {"status": "UNKNOWN", **stored}


def test_claim_reserves_once_while_in_progress_and_verified_replay_is_read_only(sender):
    entered, release = Event(), Event()
    calls = []

    def transport(argv, *, input, **kwargs):
        request = json.loads(input)
        calls.append(request)
        entered.set()
        assert release.wait(5)
        return wire({"status": "ACCEPTED", "receipt": valid_receipt(request)})

    sender.subprocess.run = transport
    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(send, sender)
        try:
            assert entered.wait(5)
            diagnostic(sender, "claimed_processing")
            assert pool.submit(send, sender).result(timeout=5) == "UNKNOWN"
        finally:
            release.set()
        accepted = first.result(timeout=5)
    assert len(calls) == 1
    assert accepted["status"] == "ACCEPTED"
    sender.subprocess.run = forbidden
    assert send(sender) == accepted
    assert send(sender, b"different content") == "UNKNOWN"
    assert send(sender, body_variant="fallback") == "UNKNOWN"
    assert send(sender, expected_target="b" * 64) == "RECIPIENT_UNVERIFIED"
    assert send(sender, expires_at=1) == "REQUEST_EXPIRED"
    sender.resolve_binding = forbidden
    assert sender.run_delivery("receipt", b"", attempt_key=KEY) == accepted


def test_interruption_after_claim_cannot_retransmit(sender):
    def interrupted(*args, **kwargs):
        raise KeyboardInterrupt

    sender.subprocess.run = interrupted
    with pytest.raises(KeyboardInterrupt):
        send(sender)
    diagnostic(sender, "claimed_processing")
    sender.subprocess.run = forbidden
    assert send(sender) == "UNKNOWN"


@pytest.mark.parametrize("response, code, initial_status", [
    (subprocess.TimeoutExpired("synthetic", 2), "transport_timeout", "UNKNOWN"),
    (subprocess.CalledProcessError(2, "synthetic"), "transport_process_failed", "UNKNOWN"),
    (OSError("private exception details"), "transport_error", "UNKNOWN"),
    (SimpleNamespace(stdout=b"malformed envelope"), "invalid_transport_envelope", "UNKNOWN"),
    (SimpleNamespace(stdout=b"[]"), "invalid_transport_envelope", "UNKNOWN"),
    (wire(code=False), "invalid_transport_envelope", "UNKNOWN"),
    (wire(code=5), "transport_process_failed", "UNKNOWN"),
    (wire(timed_out=True), "transport_timeout", "UNKNOWN"),
    (wire(signal=15), "transport_interrupted", "UNKNOWN"),
    (wire(truncated=True), "transport_output_truncated", "UNKNOWN"),
    (wire(stdout="$"), "invalid_remote_report", "UNKNOWN"),
    (wire({"status": "arbitrary report text"}), "invalid_remote_report", "UNKNOWN"),
    (wire({"status": "UNKNOWN"}), "remote_unconfirmed", "UNKNOWN"),
    (wire({"status": "REPORTED_FAILURE"}), "remote_reported_failure", "REPORTED_FAILURE"),
    (wire({"status": "OWNER_REPLY_REQUIRED"}), "remote_owner_reply_required", "OWNER_REPLY_REQUIRED"),
    (wire({"status": "PREFLIGHT_FAILED"}), "remote_preflight_refused", "PREFLIGHT_FAILED"),
    (wire({"status": "ACCEPTED"}), "receipt_validation_failed", "UNKNOWN"),
])
def test_error_persists_only_code_and_time(sender, response, code, initial_status):
    def transport(*args, **kwargs):
        if isinstance(response, Exception):
            raise response
        return response

    sender.subprocess.run = transport
    immediate = send(sender)
    assert immediate["status"] == initial_status
    assert immediate["diagnostic_code"] == code
    sender.subprocess.run = forbidden
    diagnostic(sender, code)
    assert send(sender) == "UNKNOWN"


@pytest.mark.parametrize("bad", [
    {"attempt_key": "2" * 32}, {"body_variant": "fallback"}, {"body_digest": "f" * 64},
    {"target_digest": "b" * 64}, {"message_id_sha256": "invalid"}, {"confirmed_at": "2099-01-01T00:00:00+00:00"},
    {"send_started_at": "2000-01-01T00:00:00+00:00"},
])
def test_invalid_platform_receipt_never_upgrades(sender, bad):
    def transport(*args, input, **kwargs):
        return wire({"status": "ACCEPTED", "receipt": valid_receipt(json.loads(input)) | bad})

    sender.subprocess.run = transport
    assert send(sender)["status"] == "UNKNOWN"
    diagnostic(sender, "receipt_validation_failed")


def test_saved_verified_receipt_survives_exception_after_rename(sender):
    actual_save = sender.save_receipt

    def sync_failure(key, saved, **kwargs):
        actual_save(key, saved, **kwargs)
        if "receipt" in saved:
            raise OSError("directory sync failed after replace")
        return True

    sender.save_receipt = sync_failure
    sender.subprocess.run = lambda *args, input, **kwargs: wire(
        {"status": "ACCEPTED", "receipt": valid_receipt(json.loads(input))}
    )
    immediate = send(sender)
    assert immediate["status"] == "UNKNOWN"
    assert immediate["diagnostic_code"] == "receipt_journal_failed"
    assert sender.run_delivery("receipt", b"", attempt_key=KEY)["status"] == "ACCEPTED"


def test_empty_legacy_key_remains_byte_for_byte_and_cannot_send_again(sender):
    path = entry(sender)
    path.parent.mkdir(mode=0o700)
    path.touch(mode=0o600)
    meta = path.stat()
    assert sender.run_delivery("receipt", b"", attempt_key=KEY) == "UNKNOWN"
    assert send(sender) == "UNKNOWN"
    after = path.stat()
    assert (after.st_ino, after.st_mode, after.st_mtime_ns) == (meta.st_ino, meta.st_mode, meta.st_mtime_ns)
    assert path.read_bytes() == b""


def test_read_only_recovery_checks_receipt_and_allowlists_reasons(caller):
    now = datetime.now(UTC)
    args = dict(stage_key="fixture-stage", attempt_key=KEY, body_variant="primary", body_digest=BODY_DIGEST,
                target_digest=TARGET, deadline=now + timedelta(minutes=2), submitted_at=now)
    identity = dict(attempt_key=KEY, body_variant="primary", body_digest=BODY_DIGEST, owner_digest=TARGET)
    good = valid_receipt(identity) | {"status": "ACCEPTED"}
    cases = [
        ({"status": "UNKNOWN", "diagnostic_code": "transport_timeout"}, "unknown", "hc_transport_timeout"),
        ({"status": "UNKNOWN", "diagnostic_code": "arbitrary text"}, "unknown", "receipt_unconfirmed"),
        ({"status": "REPORTED_FAILURE", "diagnostic_code": "transport_timeout"}, "unknown", "hermes_reported_failure"),
        (good | {"target_digest": "b" * 64}, "unknown", "receipt_unconfirmed"),
        (good, "accepted", None),
    ]
    for response, state, reason in cases:
        calls = []

        def read_only(arguments, *, timeout, body=b""):
            calls.append((arguments, body))
            return response

        caller._call = read_only
        result = caller.recover(**args)
        assert calls == [(["receipt", "--attempt-key", KEY], b"")]
        assert result["state"] == state
        assert result.get("reason") == reason


def test_caller_send_propagates_new_code_without_retry(caller):
    now = datetime.now(UTC)
    calls = []

    def transport(arguments, *, timeout, body=b""):
        calls.append(arguments[0])
        if arguments[0] == "check":
            return {"status": "READY"}
        return {"status": "UNKNOWN", "diagnostic_code": "invalid_remote_report"}

    caller._call = transport
    result = caller.deliver(BODY.decode(), stage_key="fixture-stage", starts_at=now - timedelta(seconds=10),
                            deadline=now + timedelta(minutes=2), target_digest=TARGET, on_submit=lambda **kwargs: True)
    assert calls == ["check", "send"]
    assert (result["state"], result["reason"]) == ("unknown", "hc_invalid_remote_report")


@pytest.mark.parametrize("sender,caller", [(True, True)], indirect=True)
@pytest.mark.parametrize("remote_code, expected", [
    *[(code, code) for code in (
        "remote_start_unconfirmed", "remote_after_start_io", "remote_receipt_unreadable",
        "remote_receipt_fields_invalid", "remote_receipt_identity_invalid", "remote_native_exit_nonzero",
        "remote_confirmation_unavailable", "remote_receipt_late",
    )],
    (None, "remote_unconfirmed"), ("arbitrary text", "remote_unconfirmed"),
    ({"unexpected": "object"}, "remote_unconfirmed"), ("transport_timeout", "remote_unconfirmed"),
])
def test_remote_unknown_only_records_allowlisted_reason(sender, caller, remote_code, expected):
    report = {"status": "UNKNOWN", "diagnostic_code": remote_code, "detail": "synthetic discarded text"}
    sender.subprocess.run = lambda *args, **kwargs: wire(report)
    result = send(sender)
    assert result["status"] == "UNKNOWN"
    assert caller.diagnostic_reason(result, "receipt_unconfirmed") == "hc_" + expected
    sender.subprocess.run = forbidden
    diagnostic(sender, expected)
    assert send(sender) == "UNKNOWN"


@pytest.mark.parametrize("sender", [True], indirect=True)
@pytest.mark.parametrize("status, expected, code", [
    ("ACCEPTED", "UNKNOWN", "receipt_validation_failed"),
    ("REPORTED_FAILURE", "REPORTED_FAILURE", "remote_reported_failure"),
    ("OWNER_REPLY_REQUIRED", "OWNER_REPLY_REQUIRED", "remote_owner_reply_required"),
])
def test_remote_reason_cannot_override_status_or_receipt(sender, status, expected, code):
    sender.subprocess.run = lambda *args, **kwargs: wire({"status": status, "diagnostic_code": "remote_receipt_late"})
    result = send(sender)
    assert result["status"] == expected
    diagnostic(sender, code)
