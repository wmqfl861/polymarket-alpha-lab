"""Run one calendar intake before the existing football calendar sync, leaving time for that sync."""
import json
import os
from pathlib import Path
import re
import signal
import subprocess
import sys
import time


ROOT = Path(__file__).resolve().parents[2]
UNIT = "pal-football-notify-scan.service"


def check_checkout(revision):
    def git(*args):
        return subprocess.check_output(["/usr/bin/git", "--no-replace-objects", "-C", ROOT, *args],
                                       stdin=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=8).strip()
    if (not re.fullmatch("[a-f0-9]{40}", revision) or git("rev-parse", "HEAD").decode() != revision
            or os.fsdecode(git("rev-parse", "--show-toplevel")) != str(ROOT)
            or git("diff", "--name-only", "HEAD", "--", "src", "tools")
            or git("ls-files", "--others", "--exclude-standard", "--", "src", "tools")):
        raise ValueError("calendar_intake_checkout_changed")


def seconds_available(start_us, monotonic_now):
    elapsed = monotonic_now - start_us / 1_000_000
    if start_us <= 0 or elapsed < 0:
        return 0
    # The existing service has 540 s and the ordinary calendar sync needs up to 110 s.
    return max(0, min(185, 540 - 125 - elapsed))


def main(args):
    if len(args) != 2 or args[0] not in {"post", "run"}:
        return 2
    mode, revision = args
    check_checkout(revision)
    if mode == "run":
        sys.path[:0] = [str(ROOT), str(ROOT / "src")]
        from tools.shared_history.calendar_intake import receive
        result = receive()
    else:
        start = subprocess.check_output(["systemctl", "--user", "show", UNIT, "-p",
                                        "ExecMainStartTimestampMonotonic", "--value"], timeout=5)
        budget = seconds_available(int(start), time.monotonic())
        if budget < 5:
            result = {"state": "insufficient_time_after_scan"}
        else:
            child = subprocess.Popen([sys.executable, "-I", "-B", __file__, "run", revision],
                                     stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                     start_new_session=True)
            try:
                output, _ = child.communicate(timeout=budget)
            except subprocess.TimeoutExpired:
                try:
                    os.killpg(child.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                child.communicate()
                result = {"state": "intake_timeout"}
            else:
                if output:
                    result = json.loads(output)["shared_calendar_intake"]
                elif child.returncode:
                    result = {"state": "intake_process_failed"}
                else:
                    raise ValueError("missing_calendar_intake_result")
    print(json.dumps({"shared_calendar_intake": result}, sort_keys=True), flush=True)
    return int(result["state"] in {"intake_timeout", "intake_error", "intake_process_failed"})


if __name__ == "__main__":
    try:
        code = main(sys.argv[1:])
    except Exception as error:
        reason = str(error) if isinstance(error, ValueError) and re.fullmatch("[a-z_]{1,100}", str(error)) else type(error).__name__
        print(json.dumps({"shared_calendar_intake": {"state": "intake_error", "reason": reason}}, sort_keys=True), flush=True)
        code = 1
    raise SystemExit(code)
