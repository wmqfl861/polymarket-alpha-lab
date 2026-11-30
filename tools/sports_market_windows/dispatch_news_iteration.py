"""Queue the finite news research worker after the existing minute collector has finished."""

import fcntl
import os
from pathlib import Path
import stat
import subprocess
import time

UNIT = "pal-sports-news-iteration.service"
SYSTEMD_RUN = "/usr/bin/systemd-run"
SYSTEMCTL = "/usr/bin/systemctl"
INTERVAL_NS = 5 * 60 * 1_000_000_000
STAMP = "pal-sports-news-iteration.tick"
BINDINGS = ("PAL_PG_DATABASE", "PAL_PG_ROLE", "PAL_SPORTS_CODEX_BASE_URL")


def _launch_args(checkout, home, environ):
    # Only systemd resolves the optional worker-specific settings. The dispatcher
    # never opens an environment file or places a binding value in the command.
    binding_file = home / ".config" / "polymarket-alpha-lab" / "news-iteration.env"
    return [
        SYSTEMD_RUN, "--user", "--no-ask-password", "--no-block", "--quiet", "--collect",
        "--unit=" + UNIT, "--service-type=exec", "--working-directory=" + str(checkout),
        "--property=UMask=0077", "--property=RuntimeMaxSec=7min", "--property=TimeoutStopSec=10s",
        "--property=StandardOutput=null", "--property=StandardError=null",
        "--property=EnvironmentFile=-" + str(binding_file),
        *("--setenv=" + name for name in BINDINGS if name in environ),
        "--", str(checkout / ".venv" / "bin" / "python"), "-B", "-m",
        "polymarket_alpha_lab.papersim.news_iteration", "cycle", "--repo-root", ".",
    ]


def _manager(args):
    # This waits only for a bounded local manager request. The worker has its own cgroup.
    result = subprocess.run(args, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL, timeout=2, check=False)
    return result.returncode


def dispatch(checkout, runtime_dir, home, *, environ=None, now_ns=None, manager=_manager):
    """Attempt one launch when due. The timestamp contains no fixtures, scores or decisions."""
    environ = os.environ if environ is None else environ
    now = time.clock_gettime_ns(time.CLOCK_BOOTTIME) if now_ns is None else now_ns
    flags = os.O_RDWR | os.O_CREAT | os.O_CLOEXEC | os.O_NOFOLLOW | os.O_NONBLOCK
    try:
        fd = os.open(runtime_dir / STAMP, flags, 0o600)
        with os.fdopen(fd, "r+b", buffering=0) as state:
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid() or info.st_nlink != 1:
                return "schedule_unavailable"
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                return "dispatch_busy"
            raw = state.read(32).strip()
            if raw.isdigit() and 0 <= now - int(raw) < INTERVAL_NS:
                return "not_due"
            if manager(_launch_args(checkout, home, environ)) != 0:
                # The fixed unit name also prevents overlap if a long cycle spans
                # two slots, or if the caller disappeared after its D-Bus request.
                active = manager([SYSTEMCTL, "--user", "--no-ask-password", "is-active", "--quiet", UNIT])
                return "worker_busy" if active == 0 else "manager_unavailable"
            state.seek(0)
            state.write(str(now).encode("ascii") + b"\n")
            state.truncate()
            return "queued"
    except (OSError, subprocess.SubprocessError):
        return "dispatch_unavailable"


def main():
    user_runtime = Path(os.environ.get("XDG_RUNTIME_DIR", f"/run/user/{os.geteuid()}"))
    status = dispatch(Path.cwd(), user_runtime, Path.home())
    if status not in {"not_due", "dispatch_busy", "worker_busy"}:
        print("news_iteration_dispatch=" + status, flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
