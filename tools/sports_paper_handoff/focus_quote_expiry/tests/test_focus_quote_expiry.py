"""Exercise the staged notification script on a disposable native PostgreSQL cluster."""

from datetime import UTC, datetime, timedelta

import pytest
from psycopg.types.json import Jsonb

import football_daily as daily
import local_weixin_delivery as delivery
import sports_focus
from tests.test_sports_paper_runtime_adoption import db as db, native as native


NOW = datetime(2026, 12, 3, 1, 38, tzinfo=UTC)
DEADLINE = NOW + timedelta(minutes=9)
TIP = NOW + timedelta(hours=1)
TARGET = "a" * 64


def observation(index, seconds, *, at=NOW):
    return {
        "sport": "basketball",
        "league": "NCAA 男篮",
        "fixture_key": f"game-{index}",
        "revision": 1,
        "home": f"Home {index}",
        "away": f"Away {index}",
        "direction": f"Home {index} 胜",
        "market_kind": "胜负",
        "market_id": str(100 + index),
        "probability": 0.70,
        "conservative_probability": 0.67,
        "price": 0.50,
        "fee_rate": 0.05,
        "kickoff": TIP.isoformat(),
        "quoted_at": (at - timedelta(seconds=5)).isoformat(),
        "valid_until": (at + timedelta(seconds=seconds)).isoformat(),
    }


def render(evidence):
    return sports_focus.render([
        dict(
            item,
            kickoff=daily.store.timestamp(item["kickoff"]),
            quoted_at=daily.store.timestamp(item["quoted_at"]),
        )
        for item in evidence
    ])


@pytest.fixture
def queue(db, monkeypatch):
    connect, _ = db
    state = {"now": NOW, "after_preflight": NOW, "expected_deadline": DEADLINE, "claimed": [], "preflights": 0}

    def block_external(*args, **kwargs):
        pytest.fail("external operation during isolated quote-expiry regression")

    def transport(body, *, stage_key, starts_at, deadline, target_digest, on_submit):
        assert deadline == state["expected_deadline"]
        assert target_digest == TARGET
        state["preflights"] += 1
        state["now"] = state["after_preflight"]
        key = f'{state["preflights"]:032x}'
        accepted = on_submit(
            attempt_key=key,
            body_variant="primary",
            body_digest=daily.store.digest(body),
        )
        if accepted:
            state["claimed"].append(body)
            return {"state": "unconfirmed", "reason": "test_no_transport", "attempt_key": key}
        return {"state": "claimed"}

    monkeypatch.setattr(daily.store, "connect", block_external)
    monkeypatch.setattr(daily, "start_workers", block_external)
    monkeypatch.setattr(delivery, "_call", block_external)
    monkeypatch.setattr(delivery, "deliver", transport)
    monkeypatch.setattr(daily.store, "db_now", lambda conn: state["now"])
    with connect() as conn:
        conn.execute("SET search_path=football_notify,pg_catalog")
        conn.execute(
            "INSERT INTO binding (target_digest, marker_digest, legacy_receipt_prefix) VALUES (%s, %s, %s)",
            (TARGET, "b" * 64, "c" * 16),
        )
        yield conn, state


def enqueue(conn, items, *, key="ordinary-note", deadline=DEADLINE, manual=False, correction_key=None):
    seen_at = daily.store.db_now(conn)
    for item in items:
        conn.execute(
            """INSERT INTO fixture (id, revision, kickoff, fixture_state, info, watch, highlight, first_seen, last_seen)
               VALUES (%s, 1, %s, 'scheduled', '{}'::jsonb, true, true, %s, %s)
               ON CONFLICT (id) DO UPDATE SET last_seen=excluded.last_seen""",
            (item["fixture_key"], TIP, seen_at, seen_at),
        )
    job = daily.enqueue_focus(
        conn, key, deadline.isoformat(), [item["fixture_key"] for item in items], render(items),
        evidence=None if manual else items, correction_key=correction_key, start_worker=False,
    )
    return job["job_key"]


def attempt_count(conn):
    return conn.execute("SELECT count(*) AS count FROM attempt").fetchone()["count"]


def test_fresh_quotes_claim_with_the_original_reference_deadline(queue):
    conn, state = queue
    items = [observation(0, 30), observation(1, 100)]
    enqueue(conn, items)
    state["after_preflight"] = NOW + timedelta(seconds=29)

    assert daily.worker(conn, "urgent-1")["state"] == "unknown"
    assert state["claimed"] == [render(items)]
    assert conn.execute("SELECT submitted_at, deadline FROM attempt").fetchone() == {
        "submitted_at": state["after_preflight"],
        "deadline": DEADLINE,
    }


@pytest.mark.parametrize("elapsed", [30, 31])
def test_quotes_expiring_at_or_before_claim_create_no_attempt(queue, elapsed):
    conn, state = queue
    enqueue(conn, [observation(0, 20), observation(1, 30)])
    state["after_preflight"] = NOW + timedelta(seconds=elapsed)

    assert daily.worker(conn, "urgent-1")["state"] == "suppressed"
    assert conn.execute("SELECT state, attempt_key FROM job").fetchone() == {
        "state": "suppressed", "attempt_key": None,
    }
    assert attempt_count(conn) == 0
    assert state["claimed"] == []


def test_same_worker_preserves_the_bundle_and_submits_only_fresh_quotes_in_order(queue):
    conn, state = queue
    items = [observation(2, 90), observation(0, 5), observation(1, 100)]
    key = enqueue(conn, items)
    state["after_preflight"] = NOW + timedelta(seconds=6)

    assert daily.worker(conn, "urgent-1")["state"] == "unknown"
    original = conn.execute("SELECT * FROM job WHERE key=%s", (key,)).fetchone()
    child = conn.execute("SELECT * FROM job WHERE key<>%s", (key,)).fetchone()
    remaining = [items[0], items[2]]
    assert original["state"] == "suppressed"
    assert original["attempt_key"] is None
    assert original["detail"]["evidence"] == items
    assert original["detail"]["body"] == render(items)
    assert child["state"] == "unknown"
    assert child["detail"]["evidence"] == remaining
    assert child["deadline"] == original["deadline"] == DEADLINE
    assert state["preflights"] == 2
    assert state["claimed"] == [render(remaining)]
    assert attempt_count(conn) == 1
    assert daily.worker(conn, "urgent-1")["state"] == "idle"
    assert attempt_count(conn) == 1


def test_registration_that_crosses_the_price_deadline_rolls_back_before_transport(queue, monkeypatch):
    conn, state = queue
    key = enqueue(conn, [observation(0, 15)])
    state["after_preflight"] = NOW + timedelta(seconds=14)
    submit = daily.store.submit

    def complete_at_boundary(*args, **kwargs):
        registered = submit(*args, **kwargs)
        assert registered
        assert attempt_count(conn) == 1
        state["now"] = NOW + timedelta(seconds=15)
        return registered

    monkeypatch.setattr(daily.store, "submit", complete_at_boundary)
    assert daily.worker(conn, "urgent-1")["state"] == "suppressed"
    assert attempt_count(conn) == 0
    assert conn.execute("SELECT attempt_key FROM job WHERE key=%s", (key,)).fetchone()["attempt_key"] is None
    assert state["claimed"] == []


def test_slow_registration_keeps_and_immediately_claims_the_remaining_fresh_quote(queue, monkeypatch):
    conn, state = queue
    items = [observation(0, 15), observation(1, 100)]
    key = enqueue(conn, items)
    state["after_preflight"] = NOW + timedelta(seconds=14)
    submit = daily.store.submit

    def cross_first_boundary(*args, **kwargs):
        registered = submit(*args, **kwargs)
        assert registered
        if state["preflights"] == 1:
            state["now"] = NOW + timedelta(seconds=15)
            state["after_preflight"] = state["now"]
        return registered

    monkeypatch.setattr(daily.store, "submit", cross_first_boundary)
    assert daily.worker(conn, "urgent-1")["state"] == "unknown"
    assert attempt_count(conn) == 1
    assert state["preflights"] == 2
    assert state["claimed"] == [render(items[1:])]
    original = conn.execute("SELECT state, attempt_key, detail FROM job WHERE key=%s", (key,)).fetchone()
    assert original["state"] == "suppressed"
    assert original["attempt_key"] is None
    assert original["detail"]["evidence"] == items


def test_text_only_manual_note_uses_its_explicit_deadline(queue):
    conn, state = queue
    items = [observation(0, 20)]
    enqueue(conn, items, manual=True)
    state["after_preflight"] = NOW + timedelta(seconds=25)

    assert daily.worker(conn, "urgent-1")["state"] == "unknown"
    assert state["claimed"] == [render(items)]
    assert daily.focus_quote_expiries({"fixture_keys": ["manual"]}) == {}


def test_missing_or_mismatched_evidence_never_authorizes_a_timestamp():
    assert daily.focus_quote_expiries({"fixture_keys": ["a"], "evidence": [{"fixture_key": "a"}]}) is None
    assert daily.focus_quote_expiries({"fixture_keys": ["a"], "correction_key": "manual"}) is None
    assert daily.focus_quote_expiries({"fixture_keys": ["a", "b"], "evidence": [observation(0, 5)] * 2}) is None


def test_partial_expiry_does_not_split_a_correction(queue):
    conn, state = queue
    items = [observation(0, 5), observation(1, 100)]
    enqueue(conn, items, correction_key="explicit-single-correction")
    state["after_preflight"] = NOW + timedelta(seconds=6)

    assert daily.worker(conn, "urgent-1")["state"] == "suppressed"
    assert conn.execute("SELECT state FROM job").fetchall() == [{"state": "suppressed"}]
    assert state["claimed"] == []
    assert attempt_count(conn) == 0


@pytest.mark.parametrize("bad_price", ["not-a-decimal", "1e-9999999"])
def test_corrupt_historical_price_preserves_the_original_without_sending(queue, bad_price):
    conn, state = queue
    items = [observation(0, 5), observation(1, 100)]
    key = enqueue(conn, items)
    conn.execute(
        "UPDATE job SET detail=jsonb_set(detail,'{evidence,0,price}',%s) WHERE key=%s",
        (Jsonb(bad_price), key),
    )
    state["after_preflight"] = NOW + timedelta(seconds=6)

    assert daily.worker(conn, "urgent-1")["state"] == "suppressed"
    rows = conn.execute("SELECT state, attempt_key, detail FROM job").fetchall()
    assert len(rows) == 1
    assert rows[0]["state"] == "suppressed"
    assert rows[0]["attempt_key"] is None
    assert rows[0]["detail"]["body"] == render(items)
    assert rows[0]["detail"]["evidence"][0]["price"] == bad_price
    assert state["claimed"] == []
    assert attempt_count(conn) == 0


def test_replacement_drops_revised_fixture_and_previous_unknown_notice(queue):
    conn, state = queue
    prior_at = NOW - timedelta(minutes=15)
    prior_deadline = DEADLINE - timedelta(minutes=15)
    state["now"] = prior_at
    state["after_preflight"] = prior_at
    state["expected_deadline"] = prior_deadline
    past = [observation(2, 100, at=prior_at)]
    previous_key = enqueue(conn, past, key="earlier-note", deadline=prior_deadline)
    assert daily.worker(conn, "urgent-1")["state"] == "unknown"
    previous = conn.execute("SELECT * FROM job WHERE key=%s", (previous_key,)).fetchone()
    old_attempt = conn.execute("SELECT * FROM attempt WHERE key=%s", (previous["attempt_key"],)).fetchone()

    # The original lease expires naturally and the ambiguous submission still occupies the 24-hour dedup window.
    state["now"] = NOW
    state["expected_deadline"] = DEADLINE
    items = [observation(0, 5), observation(1, 100), observation(2, 100), observation(3, 100)]
    current_key = enqueue(conn, items)
    conn.execute("UPDATE fixture SET revision=2 WHERE id='game-1'")
    state["now"] = NOW + timedelta(seconds=6)
    state["after_preflight"] = state["now"]

    assert daily.worker(conn, "urgent-1")["state"] == "unknown"
    retained = conn.execute(
        "SELECT detail->'evidence' AS evidence FROM job WHERE key NOT IN (%s,%s)",
        (previous_key, current_key),
    ).fetchone()
    assert retained["evidence"] == [items[3]]
    assert conn.execute("SELECT * FROM job WHERE key=%s", (previous_key,)).fetchone() == previous
    assert conn.execute("SELECT * FROM attempt WHERE key=%s", (old_attempt["key"],)).fetchone() == old_attempt
    assert state["claimed"] == [render(past), render([items[3]])]
    assert attempt_count(conn) == 2
