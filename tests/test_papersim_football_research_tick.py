import json
import subprocess
from types import SimpleNamespace

from polymarket_alpha_lab.papersim.football_scan import research_final_tick as tick


SESSION = SimpleNamespace(info=SimpleNamespace(dbname="fixture_db", user="fixture_role"))


def test_research_finals_child_starts_only_in_remaining_notification_budget(monkeypatch):
    calls = []
    def invoke(command, **kwargs):
        assert kwargs["stdin"] is subprocess.DEVNULL and kwargs["stderr"] is subprocess.DEVNULL
        assert kwargs["env"] == {"PAL_PG_DATABASE": "fixture_db", "PAL_PG_ROLE": "fixture_role"}
        calls.append((command, kwargs["timeout"]))
        return SimpleNamespace(stdout=json.dumps({"state": "idle", "requests": 0}).encode())
    monkeypatch.setattr(subprocess, "run", invoke)
    assert tick.run_with_budget(SESSION, 6.99)["state"] == "deferred" and not calls
    assert tick.run_with_budget(SESSION, 8.9) == {"state": "idle", "requests": 0}
    assert calls[0][0][-4:] == ["-m", tick.MODULE, "--budget-seconds", "5"] and calls[0][1] == 8
    assert tick.run_with_budget(SESSION, 40)["state"] == "idle" and calls[1][1] == tick.MAX_WORK_SECONDS + 3


def test_collector_timeout_or_invalid_output_cannot_stop_notification_workers(monkeypatch):
    def timeout(*args, **kwargs):
        raise subprocess.TimeoutExpired("synthetic-collector", 5)
    monkeypatch.setattr(subprocess, "run", timeout)
    assert tick.run_with_budget(SESSION, 9) == {"state": "deferred", "reason": "collector_time_limit"}
    monkeypatch.setattr(subprocess, "run", lambda *a, **kw: SimpleNamespace(stdout=b'{"state":"bogus"}'))
    assert tick.run_with_budget(SESSION, 12) == {"state": "error", "reason": "invalid_collector_response"}
