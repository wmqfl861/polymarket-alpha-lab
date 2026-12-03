"""Run against the restored or installed notification scripts using PYTHONPATH."""

from contextlib import contextmanager
from datetime import UTC, datetime
from types import SimpleNamespace
import json
import socket
import sys

import pytest

import football_daily as daily
import sports_runtime
from polymarket_alpha_lab import papersim
from polymarket_alpha_lab.papersim.football_scan import research_final_tick


NOW = datetime(2026, 12, 2, 10, tzinfo=UTC)


class MemoryConnection:
    def __init__(self):
        self.statements = []
        self.transactions = 0
        self.rollbacks = 0

    @contextmanager
    def transaction(self):
        self.transactions += 1
        try:
            yield
        except BaseException:
            self.rollbacks += 1
            raise
        finally:
            self.transactions -= 1

    def execute(self, sql, parameters=()):
        self.statements.append((sql, parameters))
        return self

    def fetchone(self):
        return {"at": None}

    def fetchall(self):
        return []


@pytest.fixture
def runtime(monkeypatch):
    def no_external_call(*args, **kwargs):
        pytest.fail("the coverage hook must not access a source, dispatch a message, or open a live database")

    for obj, name in ((socket, "getaddrinfo"), (socket.socket, "connect"), (daily.subprocess, "Popen"),
                      (daily.store, "connect"), (daily, "enqueue_focus")):
        monkeypatch.setattr(obj, name, no_external_call)
    db = MemoryConnection()
    calls = []
    stats = {"in_scope": 2, "predicted": 2}

    def reconcile(connection, now):
        assert connection is db and db.transactions > 0 and now == NOW
        calls.append("reconcile")
        return {"state": "complete", **stats}

    def report(connection, now, *, hours, past_hours):
        assert connection is db and now == NOW
        calls.append(("report", hours, past_hours))
        return {"stats": stats, "fixtures": [{"fixture": "home-away", "direction": "home"}]}

    model = SimpleNamespace(reconcile=reconcile, report=report)
    monkeypatch.setattr(papersim, "fixture_predictions", model, raising=False)
    def market_reference(conn, now):
        assert conn is db and now == NOW and conn.transactions == 0
        calls.append("market_reference")
        return {"state": "complete", "requested_events": 0}

    monkeypatch.setattr(papersim, "prediction_market_reference", SimpleNamespace(collect=market_reference), raising=False)
    def research_finals(conn, seconds_left):
        assert conn is db
        if seconds_left < 7:
            return {"state": "deferred"}
        assert db.transactions == 0
        calls.append("research_finals")
        return {"state": "idle"}
    monkeypatch.setattr(research_final_tick, "run_with_budget", research_finals)
    monkeypatch.setattr(daily.store, "db_now", lambda conn: NOW)
    monkeypatch.setattr(daily.store, "binding", lambda conn: {"target_digest": "test", "activated_at": NOW})
    for name in ("lock_queue", "sweep"):
        monkeypatch.setattr(daily.store, name, lambda *args: None)
    monkeypatch.setattr(daily.store, "due_classes", lambda conn, now: {"routine": 1})
    monkeypatch.setattr(daily.store, "recoverable", lambda conn, now: False)
    for name in ("historical_confirmations", "ensure_legacy_jobs"):
        monkeypatch.setattr(daily, name, lambda *args: None)
    monkeypatch.setattr(daily, "start_workers", lambda classes: calls.append("workers") or ["routine"])
    monkeypatch.setattr(daily, "capture_scheduled_lineups", lambda conn: calls.append("lineups") or {"captured": 0})
    return db, model, calls


def test_tick_reconciles_after_worker_dispatch_and_lineups_in_a_bounded_transaction(runtime):
    db, _, calls = runtime
    result = daily.plan_tick(db)
    assert calls == ["workers", "lineups", "reconcile", "market_reference", "research_finals"]
    assert result["state"] == "planned" and result["workers"] == ["routine"]
    assert result["prediction_coverage"]["predicted"] == 2
    assert db.transactions == db.rollbacks == 0
    statement, (statement_bound, transaction_bound) = db.statements[0]
    assert "transaction_timeout" in statement
    assert 0 < int(statement_bound[:-2]) < int(transaction_bound[:-2]) <= 5_000


def test_tick_marks_failed_coverage_without_undoing_notifications(runtime, monkeypatch):
    db, model, calls = runtime

    def fail(*args):
        raise ValueError("nonpublic exception text")

    monkeypatch.setattr(model, "reconcile", fail)
    summary = daily.plan_tick(db)
    assert calls == ["workers", "lineups", "research_finals"] and summary["workers"] == ["routine"]
    assert summary["state"] == "partial" and db.rollbacks == 1
    assert summary["prediction_coverage"] == {
        "state": "error", "reason": "prediction_refresh_failed", "error_type": "ValueError"
    }


def test_busy_tick_leaves_coverage_queued_for_the_next_minute(runtime, monkeypatch):
    db, _, calls = runtime
    clock = iter((100.0, 146.0, 146.0))
    monkeypatch.setattr(daily, "monotonic", lambda: next(clock))
    result = daily.plan_tick(db)
    assert result["state"] == "partial"
    assert result["prediction_coverage"]["state"] == "deferred"
    assert result["research_finals"]["state"] == "deferred"
    assert calls == ["workers", "lineups"] and db.statements == []


def test_pending_coverage_is_exposed_as_partial(runtime, monkeypatch):
    db, model, _ = runtime
    monkeypatch.setattr(model, "reconcile", lambda *args: {"state": "retry", "pending_persistence": 1})
    result = daily.plan_tick(db)
    assert result["state"] == "partial" and result["prediction_coverage"]["pending_persistence"] == 1


def test_sports_workers_and_market_review_continue_while_research_finals_are_paused(runtime, monkeypatch):
    db, _, calls = runtime
    monkeypatch.setattr(research_final_tick, "run_with_budget", lambda conn, left: {"state": "paused"})
    result = daily.plan_tick(db)
    assert calls == ["workers", "lineups", "reconcile", "market_reference"]
    assert result["state"] == "partial" and result["workers"] == ["routine"]
    assert result["research_finals"]["state"] == "paused" and result["market_reference"]["state"] == "complete"


def setup_cli(monkeypatch, db, *arguments):
    read_modes = []

    @contextmanager
    def connect(*, read_only):
        read_modes.append(read_only)
        yield db

    monkeypatch.setattr(daily.store, "connect", connect)
    monkeypatch.setattr(sys, "argv", ["football_daily.py", *arguments])
    return read_modes


@pytest.mark.parametrize("refresh", (False, True))
def test_predictions_cli_and_manual_refresh_never_dispatch_notifications(runtime, monkeypatch, capsys, refresh):
    db, _, calls = runtime
    modes = setup_cli(monkeypatch, db, "predictions", "--hours", "36", *(["--refresh"] if refresh else []))
    assert daily.main() == 0
    result = json.loads(capsys.readouterr().out)
    assert modes == [not refresh] and calls == (["reconcile"] if refresh else []) + [("report", 36, 0)]
    assert result["stats"]["predicted"] == 2 and result["fixtures"][0]["direction"] == "home"
    assert ("refresh" in result) == refresh


def test_predictions_cli_reads_recent_kickoffs_without_reprocessing_them(runtime, monkeypatch, capsys):
    db, _, calls = runtime
    modes = setup_cli(monkeypatch, db, "predictions", "--hours", "0", "--past-hours", "48")
    assert daily.main() == 0 and modes == [True] and calls == [("report", 0, 48)]
    assert json.loads(capsys.readouterr().out)["stats"]["predicted"] == 2


def test_market_refresh_is_explicit_in_the_cli_and_never_enters_the_notification_queue(runtime, monkeypatch, capsys):
    db, _, calls = runtime
    modes = setup_cli(monkeypatch, db, "predictions", "--refresh-market")
    assert daily.main() == 0 and modes == [False] and calls == ["market_reference", ("report", 24, 0)]
    assert json.loads(capsys.readouterr().out)["market_reference"]["state"] == "complete"


def test_failed_manual_refresh_exits_nonzero_without_reporting_old_forecasts_as_fresh(runtime, monkeypatch, capsys):
    db, model, calls = runtime

    def fail(*args):
        raise RuntimeError("private error")

    monkeypatch.setattr(model, "reconcile", fail)
    modes = setup_cli(monkeypatch, db, "predictions", "--refresh")
    assert daily.main() == 1 and modes == [False] and calls == []
    output = json.loads(capsys.readouterr().out)
    assert output == {"state": "error", "reason": "prediction_refresh_failed", "error_type": "RuntimeError"}


def test_status_reads_the_same_coverage_without_a_write_or_scan(runtime, monkeypatch):
    db, _, calls = runtime
    monkeypatch.setattr(daily.store, "scan_state", lambda conn: {"state": "complete"})
    monkeypatch.setattr(daily, "login_lingering", lambda: True)
    monkeypatch.setattr(daily.portfolio, "status", lambda conn: {})
    monkeypatch.setattr(sports_runtime, "basketball_scan_state", lambda conn: {})
    status = daily.status(db)
    assert status["state"] == "ready" and status["prediction_coverage"] == {"in_scope": 2, "predicted": 2}
    assert status["scan"] == {"state": "complete"} and calls == [("report", 24, 0)]
