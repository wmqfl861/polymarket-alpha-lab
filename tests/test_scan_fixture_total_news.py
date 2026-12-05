"""B1 named totals consume only the retained domestic review for this schedule revision."""

from copy import deepcopy
from contextlib import nullcontext
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
import gzip
import json

import pytest

from tools import scan_fixture_total as runner


FX74 = Path(__file__).resolve().parents[1] / "docs/paper-sim/research/full-review-20261201/fx74"
TIP = datetime(2026, 12, 1, 20, tzinfo=UTC)
OPEN = TIP - timedelta(minutes=30)
NOW = OPEN + timedelta(seconds=4)


@pytest.fixture
def source():
    receipt = json.loads((FX74 / "receipt.json").read_bytes())
    info = {"id": receipt["fixture_key"], "sport": "football", "league": "epl", "kickoff": TIP.isoformat(),
            "home": receipt["home"], "away": receipt["away"], "fixture_id": receipt["fixture_id"],
            "fotmob_home_id": "100", "fotmob_away_id": "200", "fotmob_league_id": "47"}
    url = runner.clubs.details_url(info["fixture_id"])
    def evidence(at, kind):
        teams = [{"starters": [str(n) for n in range(start, start + 11)], "formation": "4-4-2",
                  "absences": {}} for start in (1000, 2000)]
        doc = {"fixture_id": info["fixture_id"], "team_ids": ["100", "200"], "kickoff": info["kickoff"],
               "source": url, "observed_at": at.isoformat(), "lineup_type": kind, "lineups": teams}
        return dict(doc, sha256=runner.feed.document_digest(doc))

    before = OPEN - timedelta(minutes=1)
    initial = evidence(OPEN - timedelta(minutes=12), "confirmed")
    baseline = evidence(before, "confirmed")
    info.update(review_context=evidence(TIP - timedelta(hours=2), "predicted"),
                first_confirmed_lineup=initial, confirmed_review_context=baseline)
    attempt = {"status": "captured", "reason": "lineups_confirmed", "evidence": baseline,
               "attempted_at": before.isoformat(), "recorded_at": (before + timedelta(seconds=2)).isoformat(),
               "fixture_id": info["fixture_id"], "league_id": "47", "team_ids": ["100", "200"], "kickoff": info["kickoff"]}
    current = evidence(OPEN + timedelta(seconds=1), "confirmed")
    audit = {}
    check, reason = runner.feed._news(info, current, OPEN, lambda: NOW, audit=audit)
    assert check.concordant and reason == "verified"
    capture = {"fixture_key": info["id"], "revision": 4, "minute": before.isoformat(), "attempt": attempt}
    forward = {"fixture_key": info["id"], "revision": 4, "league": "epl", "fixture_id": info["fixture_id"],
               "kickoff": info["kickoff"], "source": url, "sources": [url], "fetched_at": current["observed_at"],
               "observed_at": (NOW - timedelta(seconds=1)).isoformat(), "review": audit}
    return {"fixture": info, "fixture_revision": 4, "lineup_capture": capture, "forward_lineup": forward,
            "read_at": NOW.isoformat()}


def test_original_early_and_forward_reviews_use_their_own_opening_and_clock(source):
    news, audit = runner.lineup_news(source, NOW)
    assert news.concordant and audit == source["forward_lineup"]["review"]
    before = OPEN - timedelta(seconds=55)
    source["read_at"] = before.isoformat()
    del source["forward_lineup"]
    early, proof = runner.lineup_news(source, before)
    assert early.concordant and proof["baseline_digest"] == source["fixture"]["review_context"]["sha256"]


@pytest.mark.parametrize("path,value", [
    (("lineup_capture", "revision"), 3),
    (("lineup_capture", "attempt", "status"), "rejected"),
    (("lineup_capture", "attempt", "team_ids"), ["200", "100"]),
    (("lineup_capture", "attempt", "recorded_at"), (NOW + timedelta(minutes=1)).isoformat()),
    (("lineup_capture", "attempt", "evidence", "sha256"), "0" * 64),
    (("fixture", "league"), "scop"),
    (("forward_lineup", "revision"), 5),
    (("forward_lineup", "fixture_key"), "different"),
    (("forward_lineup", "source"), "other-provider"),
    (("forward_lineup", "kickoff"), (TIP + timedelta(minutes=1)).isoformat()),
    (("forward_lineup", "observed_at"), (NOW + timedelta(seconds=1)).isoformat()),
    (("forward_lineup", "review", "current_digest"), "0" * 64),
    (("forward_lineup", "review", "basis"), "news_changed"),
])
def test_unverified_or_conflicting_evidence_cannot_clear_news(source, path, value):
    current = source
    for field in path[:-1]:
        current = current[field]
    current[path[-1]] = value
    check, _ = runner.lineup_news(source, NOW)
    assert check is None or not check.concordant


def test_evidence_expiry_and_legacy_source_remain_rejections(source):
    expired, audit = runner.lineup_news(source, NOW + runner.feed.BOOK_AGE)
    assert expired is None and audit["basis"] == "lineup_expired"
    old = {"fixture": source["fixture"], "read_at": source["read_at"], "cached_history": {}}
    assert runner.lineup_news(old, NOW)[0] is None


@pytest.mark.parametrize("change", [None, "rescheduled", "next_capture_failed", "expired"])
def test_real_entry_rechecks_revision_latest_attempt_and_expiry(source, monkeypatch, change):
    _, audit = runner.lineup_news(source, NOW)
    inputs = {"lineup_review": audit, "fixture_revision": 4, "fixture_key": source["fixture"]["id"],
              "kickoff": source["fixture"]["kickoff"]}
    def execute(sql, args=None):
        if "clock_timestamp()" in sql:
            data = {"observed": NOW + (runner.feed.BOOK_AGE if change == "expired" else timedelta(0))}
        elif "FROM fixture" in sql:
            assert args == (inputs["fixture_key"], 4, inputs["kickoff"])
            data = None if change == "rescheduled" else {"info": source["fixture"]}
        else:
            assert "READ ONLY" in sql
            data = None
        return SimpleNamespace(fetchone=lambda: data)
    def connect(*, read_only):
        assert read_only
        return nullcontext(SimpleNamespace(transaction=nullcontext, execute=execute))
    monkeypatch.setattr(runner.pg, "connect_sports_paper_peer", connect)
    capture = source["lineup_capture"]
    if change == "next_capture_failed":
        capture["attempt"]["status"] = "rejected"
    monkeypatch.setattr(runner, "latest_lineup_capture", lambda *_: capture)
    monkeypatch.setattr(runner, "latest_forward_lineup", lambda *_: source["forward_lineup"])
    if change:
        with pytest.raises(ValueError, match="use_new_operation"):
            runner.recheck_positive_lineup(inputs)
    else:
        runner.recheck_positive_lineup(inputs)


def test_scan_rejects_news_that_expires_between_lineup_read_and_recorded_entry_clock(source, monkeypatch):
    expiry = runner.feed.stamp(source["forward_lineup"]["review"]["current_at"]) + runner.feed.BOOK_AGE
    before, after = expiry - timedelta(milliseconds=10), expiry + timedelta(milliseconds=10)
    news, audit = runner.lineup_news(source, before)
    assert news.concordant
    inputs = {"lineup_review": audit, "cutoff": before.isoformat(), "kickoff": TIP.isoformat(),
              "originals": {"clob_batch": {"received_at": (expiry - timedelta(seconds=1)).isoformat()}},
              "book_age_policy": {"max_receipt_age_seconds": 60}}
    runner.require_current_quote(inputs, after)
    assert runner.lineup_news(source, after)[0] is None
    checked = []

    def read_latest(row):
        current, evidence = runner.lineup_news(source, before)
        assert current.concordant and evidence == row["lineup_review"]
        checked.append(True)

    monkeypatch.setattr(runner, "recheck_positive_lineup", read_latest)
    monkeypatch.setattr(runner.pg, "d1_database_time", lambda _: after)
    monkeypatch.setattr(runner.scan, "require_clean_worktree", lambda *args, **kwargs: "f" * 40)
    monkeypatch.setattr(runner.pg, "record_command_run_event", lambda *args: pytest.fail("Stale attempt reached storage"))
    with pytest.raises(ValueError, match="lineup_evidence_expired_at_entry"):
        runner.scan.run_scan(SimpleNamespace(validate=lambda: None), (), conn=None, repo_root=Path.cwd(), provider=None,
                             now_utc=runner.directed_scan_clock(None, inputs))
    assert checked == [True]


def test_accepted_entry_clock_does_not_restrict_terminal_receipts_or_negative_replays(source, monkeypatch):
    _, audit = runner.lineup_news(source, NOW)
    inputs = {"lineup_review": audit, "cutoff": NOW.isoformat(), "kickoff": TIP.isoformat(),
              "originals": {"clob_batch": {"received_at": NOW.isoformat()}},
              "book_age_policy": {"max_receipt_age_seconds": 60}}
    reads = []
    monkeypatch.setattr(runner, "recheck_positive_lineup", lambda _: reads.append(True))
    monkeypatch.setattr(runner.pg, "d1_database_time", lambda _: NOW)
    clock = runner.directed_scan_clock(None, inputs)
    assert clock() == NOW and reads == [True]
    assert isinstance(clock(), datetime) and reads == [True]
    for legacy in ({}, {"lineup_review": {"basis": "news_changed"}}):
        assert isinstance(runner.directed_scan_clock(None, legacy)(), datetime)
    assert reads == [True]


def test_both_entry_requests_freeze_the_verified_news_and_complete_receipts_replay(source, monkeypatch):
    receipt = json.loads((FX74 / "receipt.json").read_bytes())
    event = json.loads(gzip.decompress((FX74 / "gamma-more-1336.json.gz").read_bytes()))
    raw = next(m for m in event["markets"] if m["id"] == receipt["market_id"])
    named = runner.named_soccer_total.bind(event, raw)
    options = tuple(SimpleNamespace(side=direction, token_id=token)
                    for direction, token in (("over", named.over), ("under", named.under)))
    market = SimpleNamespace(raw=raw, id=raw["id"], condition_id=raw["conditionId"], options=options)
    raw_books = json.loads(gzip.decompress((FX74 / "clob-batch-1336.json.gz").read_bytes()))
    for book in raw_books:
        book["timestamp"] = str(int(NOW.timestamp() * 1000))
    got = SimpleNamespace(payload=raw_books, sha256="a" * 64, receipt_sha256="b" * 64,
                          received_at=NOW, raw=json.dumps(raw_books).encode())
    monkeypatch.setattr(runner, "contracts_for_fixture", lambda *_: ((market, named, event["id"], got), [runner.ref(got)]))
    monkeypatch.setattr(runner.pg, "d1_database_time", lambda _: NOW)
    store = SimpleNamespace(conn=None, latest=lambda key: source if key.endswith("/model-inputs") else None,
                            fetch=lambda *_: got, save=lambda _, value: value)
    policy = {"max_source_age_seconds": 300, "max_receipt_age_seconds": 60}
    packet = runner.receipt_inputs(store, "test", source["fixture"]["id"], TIP, 2.5, policy, "f" * 64)
    assert packet["lineup_review"] == source["forward_lineup"]["review"]
    for candidate in packet["candidates"]:
        request = runner.replay.request_from_replay_bundle(candidate["request_bundle"])
        assert request.news.concordant and request.news.fixture == source["fixture"]["id"]
    assert all(m["checks"]["news_concordant"] for m in packet["market_checks"])
    legacy_packet = deepcopy(packet)
    del legacy_packet["lineup_review"], legacy_packet["fixture_revision"]
    old_store = SimpleNamespace(latest=lambda _: legacy_packet)
    assert runner.receipt_inputs(old_store, "test", source["fixture"]["id"], TIP, 2.5, policy, "f" * 64) is legacy_packet
    assert runner.recheck_positive_lineup(legacy_packet) is None
