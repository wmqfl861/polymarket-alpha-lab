"""Run both research scans once per activation of the existing systemd timer."""

import asyncio
import json
import os
import signal
import subprocess
import sys


SCANS = {
    "european_research": ("-m", "polymarket_alpha_lab.papersim.cli", "euro-soccer", "scan", "--repo-root", "."),
    "operating_market_windows": ("tools/sports_market_windows/operating.py", "scan", "--repo-root", "."),
}
NEWS_HOOK = "tools/sports_market_windows/dispatch_news_iteration.py"


def dispatch_after_failure():
    """systemd skips ExecStartPost on failure. Honor the installed opt-in hook in that case."""
    pid = str(os.getpid())
    if os.environ.get("SYSTEMD_EXEC_PID") != pid:
        return
    try:
        properties = subprocess.run(
            ["/usr/bin/systemctl", "--user", "show", "pal-euro-soccer-study.service",
             "--property=MainPID,ExecStartPost"], check=True, capture_output=True, text=True, timeout=2,
        ).stdout.splitlines()
        expected = f"argv[]={sys.executable} -B {NEWS_HOOK} ;"
        if f"MainPID={pid}" in properties and any(expected in row for row in properties if row.startswith("ExecStartPost=")):
            subprocess.run([sys.executable, "-B", NEWS_HOOK], check=True, timeout=8)
    except (OSError, subprocess.SubprocessError):
        print("news_iteration_dispatch=hook_unavailable", flush=True)


async def run_scans():
    processes = {}
    stop_signal = None

    def forward_stop(process):
        try:
            process.send_signal(stop_signal)
        except ProcessLookupError:
            pass

    def stop(signum):
        nonlocal stop_signal
        stop_signal = signum
        for process in processes.values():
            forward_stop(process)

    async def run_one(name, args):
        try:
            process = await asyncio.create_subprocess_exec(sys.executable, "-B", *args)
        except OSError as exc:
            print(json.dumps({"scan": name, "launch_error": type(exc).__name__, "returncode": 127}), flush=True)
            return 127
        processes[name] = process
        if stop_signal is not None:
            forward_stop(process)
        status = await process.wait()
        del processes[name]
        print(json.dumps({"scan": name, "returncode": status}), flush=True)
        return 128 - status if status < 0 else status

    loop = asyncio.get_running_loop()
    for signum in (signal.SIGINT, signal.SIGTERM):
        loop.add_signal_handler(signum, stop, signum)
    try:
        european, operating = await asyncio.gather(*(run_one(name, args) for name, args in SCANS.items()))
        if stop_signal is not None:
            return 128 + stop_signal
        if european or operating:
            dispatch_after_failure()
        return european or operating
    finally:
        for signum in (signal.SIGINT, signal.SIGTERM):
            loop.remove_signal_handler(signum)


if __name__ == "__main__":
    raise SystemExit(asyncio.run(run_scans()))
