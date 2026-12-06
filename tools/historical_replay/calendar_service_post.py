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
CONNECTOR_DIRECTORY = Path.home() / ".codex/skills/paper-football-weixin/scripts"
CONNECTOR = CONNECTOR_DIRECTORY / "football_store.py"
CONNECTOR_SHA = "334a55b6129ade18725a9f5c2a0e2956caa76fd936c0e23a3bdf7a623ec5465e"


def _report(state, *, task="approved_calendar_sync", **fields):
    print(json.dumps({task: {"state": state, **fields}}, sort_keys=True), flush=True)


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


def _football_store():
    raw = CONNECTOR.read_bytes()
    if sha256(raw).hexdigest() != CONNECTOR_SHA:
        raise ValueError("calendar_database_connector_changed")
    sys.path.insert(0, str(CONNECTOR_DIRECTORY))
    from football_store import connect
    return connect


def main(argv):
    if len(argv) != 2 or argv[0] not in ("post", "sync", "score-post", "score-sync"):
        return 2
    command, revision = argv
    score = command in ("score-post", "score-sync")
    task = "epl_score_research_sync" if score else "approved_calendar_sync"
    _pinned(revision)
    if command in ("sync", "score-sync"):
        sys.path[:0] = [str(ROOT / "src"), str(ROOT)]
        from contextlib import closing
        with closing(_football_store()()) as connection:
            from datetime import UTC, datetime
            if score:
                from tools.historical_replay.epl_score_reference_sync import synchronize as sync
            else:
                from tools.historical_replay.sync_approved_calendars import synchronize as sync
            result = sync(connection, datetime.now(UTC))
        print(json.dumps({task: result}, sort_keys=True))
        return 0
    start = subprocess.check_output(["systemctl", "--user", "show", UNIT, "-p",
                                     "ExecMainStartTimestampMonotonic", "--value"], timeout=3)
    budget = _remaining(int(start), time.monotonic())
    if budget < 5:
        _report("insufficient_time_after_scan", task=task)
        return 0
    child = subprocess.Popen([sys.executable, "-I", "-B", __file__, "score-sync" if score else "sync", revision],
                             env={"PATH": "/home/ubuntu/.local/bin:/usr/local/bin:/usr/bin:/bin",
                                  "LC_ALL": "C.UTF-8", "TZ": "UTC", "HOME": str(Path.home()),
                                  "XDG_RUNTIME_DIR": f"/run/user/{os.geteuid()}",
                                  "PYTHONDONTWRITEBYTECODE": "1"},
                             start_new_session=True, stdin=subprocess.DEVNULL,
                             stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    try:
        output, _ = child.communicate(timeout=budget)
    except subprocess.TimeoutExpired:
        try:
            os.killpg(child.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        child.communicate()
        _report("shared_read_timed_out", task=task)
        return 0
    if child.returncode:
        _report("shared_read_failed", task=task, exit_code=child.returncode)
        return 0
    result = json.loads(output)[task]
    _report(result.pop("state"), task=task, **result, release=revision,
            script_sha256=sha256(Path(__file__).read_bytes()).hexdigest())
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main(sys.argv[1:]))
    except (OSError, ValueError, KeyError, subprocess.SubprocessError) as error:
        _report("service_binding_unverified", error_type=type(error).__name__,
                task="epl_score_research_sync" if sys.argv[1:2] in (["score-post"], ["score-sync"]) else "approved_calendar_sync")
        sys.exit(1)
