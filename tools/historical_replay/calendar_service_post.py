"""Run the shared calendar read after the existing football scan, within its remaining time."""

from hashlib import sha256
import json
import os
from pathlib import Path
import re
import signal
import subprocess
import sys
import time


UNIT = "pal-football-notify-scan.service"
ROOT = Path(__file__).resolve().parents[2]


def _report(state, **fields):
    print(json.dumps({"approved_calendar_sync": {"state": state, **fields}}, sort_keys=True), flush=True)


def _remaining(start_us, now, total_seconds=540):
    if start_us <= 0 or start_us / 1_000_000 > now:
        return 0
    return max(0, min(110, total_seconds - (now - start_us/1_000_000) - 12))


def _pinned(revision):
    if not re.fullmatch(r"[a-f0-9]{40}", revision):
        raise ValueError("invalid_calendar_service_revision")
    def git(*args):
        return subprocess.check_output(["/usr/bin/git", "--no-replace-objects", "-C", str(ROOT), *args],
                                       stdin=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=6).strip()
    if (git("rev-parse", "HEAD").decode() != revision or os.fsdecode(git("rev-parse", "--show-toplevel")) != str(ROOT)
            or git("diff", "--name-only", "HEAD", "--", "src", "tools/historical_replay")
            or git("ls-files", "--others", "--exclude-standard", "--", "src", "tools/historical_replay")):
        raise ValueError("calendar_service_checkout_changed")


def main(argv):
    if len(argv) != 2 or argv[0] not in ("post", "sync"):
        return 2
    command, revision = argv
    _pinned(revision)
    if command == "sync":
        sys.path[:0] = [str(ROOT / "src"), str(ROOT)]
        from tools.historical_replay.sync_approved_calendars import main as synchronize
        return synchronize()
    start = subprocess.check_output(["systemctl", "--user", "show", UNIT, "-p",
                                     "ExecMainStartTimestampMonotonic", "--value"], timeout=3)
    budget = _remaining(int(start), time.monotonic())
    if budget < 5:
        _report("insufficient_time_after_scan")
        return 0
    child = subprocess.Popen([sys.executable, "-I", "-B", __file__, "sync", revision], start_new_session=True,
                             stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    try:
        output, _ = child.communicate(timeout=budget)
    except subprocess.TimeoutExpired:
        try:
            os.killpg(child.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        child.communicate()
        _report("shared_read_timed_out")
        return 0
    if child.returncode:
        _report("shared_read_failed", exit_code=child.returncode)
        return 0
    result = json.loads(output)["approved_calendar_sync"]
    _report(result.pop("state"), **result, release=revision,
            script_sha256=sha256(Path(__file__).read_bytes()).hexdigest())
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main(sys.argv[1:]))
    except (OSError, ValueError, KeyError, subprocess.SubprocessError) as error:
        _report("service_binding_unverified", error_type=type(error).__name__)
        sys.exit(1)
