"""Test the minute collector's hand-off without registering a unit or contacting a model."""

import configparser
import fcntl
import json
from pathlib import Path
import subprocess
import sys

import pytest

from tools.sports_market_windows import dispatch_news_iteration as dispatch


def fire(root, manager, moment, environ=None):
    return dispatch.dispatch(root, root, root, manager=manager, now_ns=moment,
                             environ={} if environ is None else environ)


def test_missed_tick_reboot_duplicate_and_cadence(tmp_path):
    calls = []

    def accepted(args):
        calls.append(args)
        return 0

    first = 17 * 1_000_000_000
    assert fire(tmp_path, accepted, first) == "queued"
    assert fire(tmp_path, accepted, first) == "not_due"
    assert fire(tmp_path, accepted, first + dispatch.INTERVAL_NS - 1) == "not_due"
    late = first + dispatch.INTERVAL_NS + 61 * 1_000_000_000
    assert fire(tmp_path, accepted, late) == "queued"
    assert len(calls) == 2
    # Runtime directories normally disappear on reboot. A surviving old monotonic stamp is harmless.
    assert fire(tmp_path, accepted, 2) == "queued"
    assert (tmp_path / dispatch.STAMP).read_bytes() == b"2\n"


def test_worker_running_manager_failure_and_retries(tmp_path, capsys):
    calls = []

    def busy(args):
        calls.append(args)
        return 3 if args[0] == dispatch.SYSTEMD_RUN else 0

    assert fire(tmp_path, busy, 20) == "worker_busy"
    assert calls[1] == [dispatch.SYSTEMCTL, "--user", "--no-ask-password", "is-active", "--quiet", dispatch.UNIT]
    assert not (tmp_path / dispatch.STAMP).read_bytes()
    assert fire(tmp_path, lambda args: 1, 21) == "manager_unavailable"

    def timeout(args):
        raise subprocess.TimeoutExpired("private test detail", 2)

    assert fire(tmp_path, timeout, 22) == "dispatch_unavailable"
    assert capsys.readouterr() == ("", "")
    assert fire(tmp_path, lambda args: 0, 23) == "queued"


def test_lock_contention_and_unsafe_or_truncated_stamp(tmp_path):
    state = tmp_path / dispatch.STAMP
    with state.open("wb") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        assert fire(tmp_path, lambda args: pytest.fail("lock bypassed"), 30) == "dispatch_busy"
    state.write_bytes(b"invalid\xff")
    assert fire(tmp_path, lambda args: 0, 31) == "queued"
    state.unlink()
    target = tmp_path / "unrelated"
    target.write_text("do not touch")
    state.symlink_to(target)
    assert fire(tmp_path, lambda args: pytest.fail("followed symlink"), 32) == "dispatch_unavailable"
    assert target.read_text() == "do not touch"


def test_existing_service_post_hook_preserves_both_collectors():
    user_units = Path(__file__).resolve().parents[1] / "deploy/systemd/user"
    base = configparser.ConfigParser(interpolation=None)
    base.read(user_units / "pal-euro-soccer-study.service")
    assert base["Service"]["ExecStart"].endswith(" tools/sports_market_windows/run_scans.py")
    extra = configparser.ConfigParser(interpolation=None)
    extra.read(user_units / "pal-euro-soccer-study.service.d/news-iteration.conf")
    assert list(extra["Service"]) == ["execstartpost"]
    assert extra["Service"]["ExecStartPost"] == (
        "-%h/.local/share/polymarket-alpha-lab/euro-soccer/.venv/bin/python -B "
        "tools/sports_market_windows/dispatch_news_iteration.py")


def test_unattended_exact_argv_with_manager_and_worker_substitutes(tmp_path, monkeypatch):
    # The fake manager runs only a tiny Python substitute inside a temporary checkout.
    # Neither systemd nor the production service/CLI/database is contacted.
    checkout = tmp_path / "checkout with spaces"
    workbin = checkout / ".venv" / "bin"
    workbin.mkdir(parents=True)
    (workbin / "python").symlink_to(sys.executable)
    workmod = checkout / "polymarket_alpha_lab" / "papersim"
    workmod.mkdir(parents=True)
    (workmod.parent / "__init__.py").touch()
    (workmod / "__init__.py").touch()
    (workmod / "news_iteration.py").write_text(
        "import json, sys\nfrom pathlib import Path\n"
        "Path('invocation.json').write_text(json.dumps([sys.argv[1:],sys.dont_write_bytecode]))\n"
    )
    manager = tmp_path / "fake-systemd-run"
    manager.write_text(
        f"#!{sys.executable}\nimport json, subprocess, sys\nfrom pathlib import Path\n"
        "args = sys.argv[1:]\n"
        "work = Path(next(s.split('=',1)[1] for s in args if s.startswith('--working-directory=')))\n"
        "(work/'launch.json').write_text(json.dumps(args))\n"
        "worker = args[args.index('--')+1:]\n"
        "raise SystemExit(subprocess.run(worker,cwd=work,check=False).returncode)\n"
    )
    manager.chmod(0o700)
    monkeypatch.setattr(dispatch, "SYSTEMD_RUN", str(manager))
    monkeypatch.setattr(dispatch, "SYSTEMCTL", "/usr/bin/false")
    home = tmp_path / "service home"
    env = {name: "value-must-never-be-an-argument" for name in dispatch.BINDINGS}
    env.update(PGUSER="unrelated", OPENAI_API_KEY="unrelated", PAL_OPERATING_SPORTS_SCRIPTS="unrelated")
    status = dispatch.dispatch(checkout, tmp_path, home, now_ns=1, environ=env)
    assert status == "queued"
    assert json.loads((checkout / "invocation.json").read_text()) == [["cycle", "--repo-root", "."], True]
    argv = json.loads((checkout / "launch.json").read_text())
    assert argv[argv.index("--") + 1:] == [
        str(workbin / "python"), "-B", "-m", "polymarket_alpha_lab.papersim.news_iteration",
        "cycle", "--repo-root", ".",
    ]
    assert {"--no-block", "--collect", "--user", "--service-type=exec", "--unit=" + dispatch.UNIT,
            "--property=RuntimeMaxSec=7min", "--property=TimeoutStopSec=10s"} <= set(argv)
    assert "--property=EnvironmentFile=-" + str(home / ".config/polymarket-alpha-lab/news-iteration.env") in argv
    assert {s for s in argv if s.startswith("--setenv=")} == {"--setenv=" + k for k in dispatch.BINDINGS}
    assert "value-must-never-be-an-argument" not in str(argv)
    assert all(s not in str(argv) for s in ("OPENAI_API_KEY", "PAL_OPERATING_SPORTS_SCRIPTS", "PGUSER"))


def test_main_returns_success_and_prints_only_sanitized_outcome(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path))
    monkeypatch.setattr(dispatch, "dispatch", lambda *args: "manager_unavailable")
    assert dispatch.main() == 0
    assert capsys.readouterr() == ("news_iteration_dispatch=manager_unavailable\n", "")
    monkeypatch.setattr(dispatch, "dispatch", lambda *args: "not_due")
    assert dispatch.main() == 0
    assert capsys.readouterr() == ("", "")
