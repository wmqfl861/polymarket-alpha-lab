"""Use the staged candidate and a disposable queue; never invoke real transport."""
from datetime import timedelta

import pytest

from tools.sports_paper_handoff.focus_quote_expiry.tests import test_focus_quote_expiry as prior
from tests.test_sports_paper_runtime_adoption import db as db, native as native


@pytest.fixture
def staged(db, monkeypatch):
    now = prior.NOW
    state = {"now": now, "claim": now, "transport": [], "preflights": []}

    def forbidden(*args, **kwargs):
        pytest.fail("unexpected external operation")

    def transport(body, *, starts_at, deadline, target_digest, stage_key, on_submit, minimum_handoff=timedelta()):
        state["preflights"].append((body, deadline, minimum_handoff))
        state["now"] = state["claim"]
        attempt = f'{len(state["preflights"]):032x}'
        if on_submit(attempt_key=attempt, body_variant="primary", body_digest=prior.daily.store.digest(body)):
            state["transport"].append(body)
            return {"state": "unknown", "attempt_key": attempt, "reason": "synthetic_unconfirmed"}
        return {"state": "claimed"}

    monkeypatch.setattr(prior.daily.store, "connect", forbidden)
    monkeypatch.setattr(prior.daily, "start_workers", forbidden)
    monkeypatch.setattr(prior.delivery, "_call", forbidden)
    monkeypatch.setattr(prior.delivery, "deliver", transport)
    monkeypatch.setattr(prior.daily.store, "db_now", lambda conn: state["now"])
    with db[0]() as conn:
        conn.execute("SET search_path=football_notify,pg_catalog")
        conn.execute("INSERT INTO binding(target_digest, marker_digest, legacy_receipt_prefix) VALUES (%s,%s,%s)",
                     (prior.TARGET, "b" * 64, "c" * 16))
        yield conn, state


@pytest.mark.parametrize(("remaining", "accepted"), [(25, True), (24.999999, False), (1, False)])
def test_locked_quote_claim_enforces_margin_and_attempt_cutoff(staged, remaining, accepted):
    conn, state = staged
    items = [prior.observation(0, 60), prior.observation(1, 100)]
    prior.enqueue(conn, items)
    state["claim"] = prior.NOW + timedelta(seconds=60 - remaining)
    prior.daily.worker(conn, "urgent-1")
    selected = items if accepted else items[1:]
    assert state["transport"] == [prior.render(selected)]
    assert state["preflights"][-1][1:] == (
        prior.NOW + timedelta(seconds=60 if accepted else 100), timedelta(seconds=25))
    assert conn.execute("SELECT deadline FROM attempt").fetchall() == [{"deadline": state["preflights"][-1][1]}]
    assert all(row["deadline"] == prior.DEADLINE for row in conn.execute("SELECT deadline FROM job"))


def test_registration_crossing_margin_rolls_back_without_creating_attempt(staged, monkeypatch):
    conn, state = staged
    items = [prior.observation(0, 45)]
    prior.enqueue(conn, items)
    state["claim"] = prior.NOW + timedelta(seconds=20)
    submit = prior.daily.store.submit

    def advance(*args, **kwargs):
        assert submit(*args, **kwargs)
        assert prior.attempt_count(conn) == 1
        state["now"] += timedelta(microseconds=1)
        return True

    monkeypatch.setattr(prior.daily.store, "submit", advance)
    assert prior.daily.worker(conn, "urgent-1")["state"] == "suppressed"
    assert not state["transport"]
    assert prior.attempt_count(conn) == 0


def test_preflight_leaves_too_little_time_rebuilds_only_ready_directions(staged, monkeypatch):
    conn, state = staged
    items = [prior.observation(0, 40), prior.observation(1, 100)]
    prior.enqueue(conn, items)
    send = prior.delivery.deliver

    def expire(body, **options):
        if body == prior.render(items):
            state["now"] = state["claim"] = prior.NOW + timedelta(seconds=39)
            return {"state": "expired", "reason": "window_closed"}
        return send(body, **options)

    monkeypatch.setattr(prior.delivery, "deliver", expire)
    prior.daily.worker(conn, "urgent-1")
    assert state["transport"] == [prior.render(items[1:])]
    assert prior.attempt_count(conn) == 1


def test_manual_text_keeps_registered_job_deadline(staged):
    conn, state = staged
    items = [prior.observation(0, 1)]
    prior.enqueue(conn, items, manual=True)
    prior.daily.worker(conn, "urgent-1")
    assert state["preflights"] == [(prior.render(items), prior.DEADLINE, timedelta())]
    assert prior.attempt_count(conn) == 1


def test_sender_rechecks_transport_margin_after_committed_claim(monkeypatch):
    now = [prior.NOW]
    calls = []

    def preflight(args, **kwargs):
        calls.append(args[0])
        assert args[0] == "check"
        return {"status": "READY"}

    def slow_claim(**kwargs):
        now[0] += timedelta(seconds=2)
        return True

    monkeypatch.setattr(prior.delivery, "utcnow", lambda: now[0])
    monkeypatch.setattr(prior.delivery, "_call", preflight)
    result = prior.delivery.deliver("synthetic notice", stage_key="fixture-stage", starts_at=prior.NOW,
                                   deadline=prior.NOW + timedelta(seconds=26), target_digest=prior.TARGET,
                                   on_submit=slow_claim, minimum_handoff=timedelta(seconds=25))
    assert calls == ["check"]
    assert result["state"] == "unknown"
    assert result["reason"] == "window_changed_after_claim"
