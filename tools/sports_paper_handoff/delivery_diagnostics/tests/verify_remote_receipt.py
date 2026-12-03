"""Exercise the PowerShell entry point against a synthetic native executable on Linux."""

import argparse
import base64
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from hashlib import sha256
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time


ORIGINAL = "1c6b02d9dfd7220c8ec09fdd4bee5a89dc14ef8ca2a7a496d3c9a04861948e11"
CANDIDATE = "d1e842fb685ebb1f56c4624886aa859102a6f2436a7a72b89c20c534679f88ba"
SYNTHETIC = "synthetic-fixture"
MESSAGE_ID = "回执-test"
CASES = {
    "valid": ("ACCEPTED", None),
    "late": ("UNKNOWN", "remote_receipt_late"),
    "no_start": ("UNKNOWN", "remote_start_unconfirmed"),
    "closed_input": ("UNKNOWN", "remote_after_start_io"),
    "non_json": ("UNKNOWN", "remote_receipt_unreadable"),
    "empty_output": ("UNKNOWN", "remote_receipt_unreadable"),
    "bad_success": ("UNKNOWN", "remote_receipt_fields_invalid"),
    "missing_id": ("UNKNOWN", "remote_receipt_fields_invalid"),
    "wrong_identity": ("UNKNOWN", "remote_receipt_identity_invalid"),
    "bad_exit": ("UNKNOWN", "remote_native_exit_nonzero"),
    "confirmation_fault": ("UNKNOWN", "remote_confirmation_unavailable"),
    "manual_missing_id": ("UNKNOWN", None),
    "refused": ("REPORTED_FAILURE", None),
    "reply_required": ("OWNER_REPLY_REQUIRED", None),
}


def native_fixture():
    case = os.environ["FIXTURE_CASE"]
    args = sys.argv[1:]
    if args == ["send", "--list", "weixin", "--json"]:
        with open("calls", "a") as calls:
            calls.write("L")
        if case == "no_start":
            Path(sys.argv[0]).unlink()
        print(json.dumps({"platforms": {"weixin": [{"id": SYNTHETIC, "type": "dm"}]}}))
        return 0
    if args != ["send", "--to", "weixin:" + SYNTHETIC, "--file", "-", "--json"]:
        return 2
    with open("calls", "a") as calls:
        calls.write("S")
    if case == "closed_input":
        os.close(0)
        return 1
    assert sha256(sys.stdin.buffer.read()).hexdigest() == os.environ["FIXTURE_BODY_DIGEST"]
    if case == "late":
        time.sleep(max(0, int(os.environ["FIXTURE_EXPIRY"]) + 0.1 - time.time()))
    if case == "non_json":
        print("synthetic non-JSON output")
        return 0
    if case == "empty_output":
        return 0
    receipt = dict(success=True, platform="weixin", chat_id=SYNTHETIC, message_id=MESSAGE_ID)
    if case in ("refused", "reply_required"):
        receipt = dict(success=False, error="OWNER_REPLY_REQUIRED" if case == "reply_required" else "synthetic refusal")
    elif case == "bad_success":
        receipt["success"] = "true"
    elif case in ("missing_id", "manual_missing_id"):
        del receipt["message_id"]
    elif case == "wrong_identity":
        receipt["chat_id"] = "other-synthetic-fixture"
    print(json.dumps(receipt, ensure_ascii=False))
    return int(case == "bad_exit")


def verify_case(case, source, pwsh, has_diagnostics):
    expected, reason = CASES[case]
    with tempfile.TemporaryDirectory(prefix="receipt-check-") as directory:
        root = Path(directory)
        fake = root / "hermes.exe"
        fake.write_bytes(("#!" + sys.executable + "\n").encode() + Path(__file__).read_bytes())
        fake.chmod(0o700)
        if case == "confirmation_fault":
            # Inject an exception only after the otherwise-valid native acknowledgement.
            anchor = "$confirmedAt = $confirmed.ToString('o')"
            assert source.count(anchor) == 1
            source = source.replace(anchor, "throw 'synthetic confirmation fault'")
        entry = root / "entry.ps1"
        entry.write_text(source, encoding="utf-8")
        body = "合成赛前观察".encode() if case != "closed_input" else b"x" * 1048576
        expires = int(time.time()) + (9 if case == "late" else 60)
        packet = dict(action="send", owner_digest=sha256(("weixin:" + SYNTHETIC).encode()).hexdigest(),
                      body64=base64.b64encode(body).decode(), body_digest=sha256(body).hexdigest(), expires_at=expires)
        if case != "manual_missing_id":
            packet.update(attempt_key="1" * 32, body_variant="primary")
        env = dict(PATH=directory, LC_ALL="C.UTF-8", TMPDIR=directory, XDG_CONFIG_HOME=directory,
                   XDG_CACHE_HOME=directory, XDG_DATA_HOME=directory, DOTNET_EnableDiagnostics="0",
                   DOTNET_CLI_TELEMETRY_OPTOUT="1", POWERSHELL_TELEMETRY_OPTOUT="1", POWERSHELL_UPDATECHECK="Off",
                   FIXTURE_CASE=case, FIXTURE_EXPIRY=str(expires), FIXTURE_BODY_DIGEST=packet["body_digest"])
        run = subprocess.run([str(pwsh), "-NoLogo", "-NoProfile", "-NonInteractive", "-File", str(entry)],
                             cwd=root, env=env, input=json.dumps(packet).encode(), capture_output=True, timeout=30)
        assert run.returncode == 0 and not run.stderr.strip(), case
        report = json.loads(run.stdout.decode("utf-8-sig"))
        assert (root / "calls").read_text() == ("L" if case == "no_start" else "LS"), case
        if expected == "ACCEPTED":
            assert set(report) == {"status", "receipt"} and report["status"] == expected, case
            receipt = report["receipt"].copy()
            begin = datetime.fromisoformat(receipt.pop("send_started_at"))
            end = datetime.fromisoformat(receipt.pop("confirmed_at"))
            assert begin <= end and end.timestamp() < expires, case
            assert receipt == dict(attempt_key=packet["attempt_key"], body_variant="primary",
                                   body_digest=packet["body_digest"], target_digest=packet["owner_digest"],
                                   message_id_sha256=sha256(MESSAGE_ID.encode()).hexdigest()), case
        else:
            expected_report = {"status": expected}
            if has_diagnostics and reason:
                expected_report["diagnostic_code"] = reason
            assert report == expected_report, case


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pwsh", required=True, type=Path)
    parser.add_argument("--entry", required=True, type=Path)
    args = parser.parse_args()
    raw = args.entry.read_bytes()
    digest = sha256(raw).hexdigest()
    assert digest in {ORIGINAL, CANDIDATE}, "unrecognized entry-point digest"
    source = raw.decode("utf-8-sig")
    with ThreadPoolExecutor(max_workers=3) as pool:
        tasks = [pool.submit(verify_case, case, source, args.pwsh.resolve(), digest == CANDIDATE) for case in CASES]
        for result in tasks:
            result.result()
    print(f"{len(CASES)} synthetic cases passed, including one injected confirmation fault")


if __name__ == "__main__":
    if Path(sys.argv[0]).name == "hermes.exe":
        raise SystemExit(native_fixture())
    main()
