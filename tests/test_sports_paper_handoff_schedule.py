from pathlib import Path

import pytest

from tools.sports_paper_handoff import verify_release


def test_code_preparation_and_field_activation_check_different_facts(tmp_path, monkeypatch):
    scripts = tmp_path / verify_release.SPORTS
    scripts.mkdir(parents=True)
    daily = scripts / "football_daily.py"
    daily.touch()
    timer, tick = "pal-football-notify-tick.timer", "pal-football-notify-tick.service"
    worker = "pal-football-notify-worker@urgent-1.service"
    scan_timer, scanner = "pal-sports-paper-scan.timer", "pal-sports-paper@basketball-scan.service"
    properties = {(timer, "ActiveState"): "active", (timer, "Triggers"): tick,
                  (scan_timer, "ActiveState"): "active", (scan_timer, "Triggers"): scanner,
                  (tick, "ExecStart"): f"{{ argv[]=/usr/bin/python3 -B {daily} tick ; }}",
                  (worker, "ExecStart"): f"{{ argv[]=/usr/bin/python3 -B {daily} worker urgent-1 ; }}",
                  (scanner, "ExecStart"): "isolated wrapper", (scanner, "WorkingDirectory"): "pinned checkout"}
    monkeypatch.setattr(verify_release.subprocess, "check_output",
                        lambda args, **kwargs: properties[args[3], args[5]])

    def binding(command, checkout, skills):
        assert (command, checkout, skills) == ("isolated wrapper", "pinned checkout", tmp_path)
        return {"source_matches_tested_commit": False}

    monkeypatch.setattr(verify_release, "scan_binding", binding)
    inspection = {}
    assert all(verify_release.schedule(tmp_path, scan_readback=inspection).values())
    assert inspection == {"source_matches_tested_commit": False}
    activated = verify_release.schedule(tmp_path, field=True)
    assert activated["basketball-scan_runs_verified_script"]
    assert not activated["basketball_scan_runs_tested_source"]
    assert not activated["formal_basketball_reader_installed"]


def test_scan_rejects_direct_invocation_and_unregistered_wrapper_bytes(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    interpreter = Path.home() / "polymarket-alpha-lab/.venv/bin/python"
    checkout = tmp_path / "checkout"
    checkout.mkdir()
    skills = tmp_path / ".codex/skills"
    (skills / verify_release.SPORTS).mkdir(parents=True)
    script = tmp_path / "wrapper.py"
    script.write_text("pass\n")
    direct = f"{{ path={interpreter} ; argv[]={interpreter} -B {script} basketball-scan ; }}"
    with pytest.raises(ValueError, match="exec_changed"):
        verify_release.scan_binding(direct, checkout, skills)
    approved_args = f"{{ path={interpreter} ; argv[]={interpreter} -I -B {script} ; }}"
    results = iter([b"a" * 40, str(checkout).encode()])
    monkeypatch.setattr(verify_release.subprocess, "check_output", lambda *args, **kwargs: next(results))
    with pytest.raises(ValueError, match="wrapper_pin_mismatch"):
        verify_release.scan_binding(approved_args, checkout, skills)
