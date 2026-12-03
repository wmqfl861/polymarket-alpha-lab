"""Exercise the installed study tick's real child-process lifecycle with offline scan substitutes."""

import json
import os
from pathlib import Path
from selectors import DefaultSelector, EVENT_READ
import signal
import subprocess
import sys

import pytest
from tools.sports_market_windows import run_scans as runner
from tools.sports_market_windows import check_research_db as readiness


ROOT = Path(__file__).resolve().parents[1]
RUNNER = ROOT / "tools/sports_market_windows/run_scans.py"
SERVICE = ROOT / "deploy/systemd/user/pal-euro-soccer-study.service"


def test_start_checks_registered_database_and_reports_only_an_unavailability_code(tmp_path, monkeypatch, capsys):
    config = (SERVICE.parent / (SERVICE.name + ".d") / "database-readiness.conf").read_text()
    assert "ExecStartPre=" in config and "tools/sports_market_windows/check_research_db.py" in config
    monkeypatch.chdir(tmp_path)
    class Healthy:
        closed = False

        def close(self):
            self.closed = True

    ok = Healthy()
    monkeypatch.setattr(readiness, "connect_managed", lambda root: ok)
    assert readiness.probe() == 0 and ok.closed
    assert capsys.readouterr().out == ""

    def unavailable(root):
        assert root == tmp_path
        raise OSError("private topology")

    monkeypatch.setattr(readiness, "connect_managed", unavailable)
    assert readiness.probe() == 69
    def timeout(args, **kw):
        assert args[-1] == "--probe" and kw["timeout"] == 10
        raise subprocess.TimeoutExpired(args, 10)
    monkeypatch.setattr(readiness.subprocess, "run", timeout)
    assert readiness.main() == 69
    assert capsys.readouterr().out == "research_database=unavailable\n"


@pytest.mark.parametrize("owner,enabled,expected", [(True, True, True), (False, True, False), (True, False, False)])
def test_failed_unit_uses_only_its_configured_news_hook(monkeypatch, owner, enabled, expected):
    pid = str(os.getpid())
    monkeypatch.setenv("SYSTEMD_EXEC_PID", pid)
    calls = []
    def run(argv, **kwargs):
        calls.append(argv)
        props = f"MainPID={pid if owner else '0'}\nExecStartPost="
        if enabled:
            props += f"{{ argv[]={sys.executable} -B {runner.NEWS_HOOK} ; ignore_errors=yes }}"
        return subprocess.CompletedProcess(argv, 0, stdout=props)
    monkeypatch.setattr(runner.subprocess, "run", run)
    runner.dispatch_after_failure()
    assert (calls[1:] == [[sys.executable, "-B", runner.NEWS_HOOK]]) == expected
    assert len(calls) == (2 if expected else 1)

# Each substitute records its own invocation and waits for its sibling. A sequential
# or short-circuiting wrapper cannot pass even if both commands would normally succeed.
STUB = """
import json
import os
from pathlib import Path
import sys
import time

name = "european_research" if __name__ == "__main__" and "euro-soccer" in sys.argv else "operating_market_windows"
peer = "operating_market_windows" if name == "european_research" else "european_research"
with Path(name + ".started").open("x") as marker:
    marker.write(json.dumps(sys.argv[1:]))
deadline = time.monotonic() + 5
while not Path(peer + ".started").exists():
    if time.monotonic() >= deadline:
        raise SystemExit(120)
    time.sleep(0.01)
if os.environ.get("WAIT_FOR_STOP") == name:
    time.sleep(60)
raise SystemExit(int(os.environ[name]))
"""


def prepare(tmp_path):
    module = tmp_path / "polymarket_alpha_lab/papersim"
    module.mkdir(parents=True)
    (module.parent / "__init__.py").touch()
    (module / "__init__.py").touch()
    (module / "cli.py").write_text(STUB)
    operating = tmp_path / "tools/sports_market_windows/operating.py"
    operating.parent.mkdir(parents=True)
    operating.write_text(STUB)


def run(tmp_path, european, operating, **options):
    env = os.environ | {
        "PYTHONPATH": str(tmp_path),
        "european_research": str(european),
        "operating_market_windows": str(operating),
    } | options
    return subprocess.Popen([sys.executable, "-B", str(RUNNER)], cwd=tmp_path, env=env,
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)


def results(text):
    rows = [json.loads(line) for line in text.splitlines()]
    assert len(rows) == 2
    return {row["scan"]: row["returncode"] for row in rows}


@pytest.mark.parametrize(("european", "operating", "overall"), [(0, 0, 0), (1, 0, 1), (0, 3, 3), (1, 3, 1)])
def test_both_existing_commands_run_once_and_report_each_status(tmp_path, european, operating, overall):
    prepare(tmp_path)
    unit = SERVICE.read_text().splitlines()
    assert [line for line in unit if line.startswith("ExecStart")] == [
        "ExecStart=%h/.local/share/polymarket-alpha-lab/euro-soccer/.venv/bin/python -B tools/sports_market_windows/run_scans.py"
    ]
    with run(tmp_path, european, operating) as process:
        output, errors = process.communicate(timeout=10)
    assert errors == ""
    assert results(output) == {"european_research": european, "operating_market_windows": operating}
    assert process.returncode == overall
    assert json.loads((tmp_path / "european_research.started").read_text()) == ["euro-soccer", "scan", "--repo-root", "."]
    assert json.loads((tmp_path / "operating_market_windows.started").read_text()) == ["scan", "--repo-root", "."]


def test_completed_market_scan_is_reported_while_primary_is_running_and_stop_reaps_it(tmp_path):
    prepare(tmp_path)
    with run(tmp_path, 0, 0, WAIT_FOR_STOP="european_research") as process:
        try:
            with DefaultSelector() as selector:
                selector.register(process.stdout, EVENT_READ)
                assert selector.select(timeout=10), "completed market scan should be reported immediately"
            market = process.stdout.readline()
            assert json.loads(market) == {"scan": "operating_market_windows", "returncode": 0}
            assert process.poll() is None
            process.terminate()
            final, errors = process.communicate(timeout=10)
        finally:
            if process.poll() is None:
                process.kill()
    assert errors == ""
    assert results(market + final) == {"european_research": -signal.SIGTERM, "operating_market_windows": 0}
    assert process.returncode == 128 + signal.SIGTERM
