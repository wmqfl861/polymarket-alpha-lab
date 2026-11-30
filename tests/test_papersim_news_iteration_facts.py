from contextlib import nullcontext
from datetime import UTC, datetime, timedelta
from hashlib import sha256
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from polymarket_alpha_lab.papersim import news_iteration as iteration
from polymarket_alpha_lab.papersim import news_iteration_facts as facts
from polymarket_alpha_lab.papersim import news_iteration_sources as feeds
from tests.test_papersim_news_iteration_cycle import MemoryStore
from tests.test_papersim_news_iteration_codex import stream
from tests.test_papersim_news_iteration_sources import archived, rss, rss_item


T = datetime(2026, 12, 7, 1, tzinfo=UTC)
CLUB = "dundee-fc"
HASH = "a" * 64
ID = "club/dundee-fc/" + HASH


def article(received, suffix="a", text="John Smith is out of the Hibernian fixture."):
    return {"id": "club/dundee-fc/" + suffix * 64, "source": CLUB, "title": "Team report",
            "quote": text, "version_received_utc": received.isoformat(), "raw_sha256": "b" * 64,
            "receipt_sha256": "e" * 64}


def projection():
    return {"article_id": ID, "club_id": CLUB, "excerpt": "John Smith is out of the Hibernian fixture.",
            "fixtures": {"123": "hibernian"}, "raw_sha256": HASH, "received_utc": T.isoformat()}


def response(identifier=ID, player="John Smith", status="absent", fixture="123"):
    return {"articles": [{"article_id": identifier, "facts": [
        {"player": player, "status": status, "fixture_id": fixture}]}]}


def test_extract_sends_only_registered_fields_and_never_opens_an_article(monkeypatch):
    def invoke(prompt, ids, timeout, *, schema, instructions_text):
        assert prompt.startswith(facts.PROMPT.encode()) and instructions_text == facts.PROMPT
        public = json.loads(prompt.removeprefix(facts.PROMPT.encode()))
        assert set(public[0]) == {"article_id", "club_id", "excerpt", "fixtures"}
        assert "private-metadata" not in prompt.decode() and timeout == 240
        assert schema["additionalProperties"] is False
        return stream(response())
    monkeypatch.setattr(facts.client, "_invoke", invoke)
    actual = facts.extract([{**projection(), "metadata": "private-metadata"}])
    assert actual[ID] == [{"article_id": ID, "club_id": CLUB, "player": "John Smith", "status": "absent",
                           "fixture_id": "123"}]


@pytest.mark.parametrize("wrong", [
    response(player="Invented Player"), response(fixture="555"), response(status="scored"),
    response(identifier="not-supplied"), {"articles": []},
    {"articles": [{"article_id": ID, "facts": [], "email": "x"}]},
])
def test_malformed_or_unbound_facts_are_rejected(wrong):
    with pytest.raises(facts.client.CodexReviewError, match="codex_response_invalid"):
        facts._validate(wrong, [projection()])


def test_duplicate_facts_count_once_and_zero_facts_is_a_complete_answer():
    repeated = response()
    repeated["articles"][0]["facts"] *= 2
    assert len(facts._validate(repeated, [projection()])[ID]) == 1
    assert facts._validate({"articles": [{"article_id": ID, "facts": []}]}, [projection()]) == {ID: []}


def test_complete_inventory_keeps_nonkeyword_articles_and_more_than_three_versions():
    raw = rss(*(rss_item(title=f"Club column {n}", body="<p>News from the club.</p>") for n in range(7)))
    out = feeds.articles(CLUB, archived(raw), all_versions=True)
    assert len(out) == 7 and all(row["raw_sha256"] == sha256(raw).hexdigest() for row in out)
    assert feeds.articles(CLUB, archived(raw)) == []


def test_room_for_a_fixture_only_when_opponent_and_club_match_at_receipt():
    row = projection()
    base = dict(league="scop", fixture_id="123", home_name="Dundee FC", away_name="Hibernian",
                observed_at=T - timedelta(hours=1), kickoff=T + timedelta(days=2))
    make = lambda **changes: SimpleNamespace(**{**base, **changes})
    assert facts._opponents(row, [make()]) == {"123": "hibernian"}
    assert facts._opponents(row, [make(), make(fixture_id="456")]) == {}
    assert facts._opponents(row, [make(home_name="Dundee United")]) == {}
    assert facts._opponents(row, [make(observed_at=T + timedelta(seconds=1))]) == {}
    assert facts._opponents({**row, "excerpt": "John Smith is out."}, [make()]) == {}


def test_retained_receipt_must_bind_to_the_correct_registered_official_feed(monkeypatch):
    raw = rss(rss_item())
    original = archived(raw, T)
    request = feeds.ClubFeedStore.validate_request(feeds.FEEDS[CLUB][0], None)
    receipt = json.dumps({"request": request, "received_at": T.isoformat(), "body_sha256": original.sha256}).encode()
    receipt_hash = sha256(receipt).hexdigest()
    stored = {original.sha256: raw, receipt_hash: receipt}
    monkeypatch.setattr(feeds, "read_snapshot", lambda conn, digest: {"content": stored[digest]})
    store = object.__new__(feeds.ClubFeedStore)
    store.conn = SimpleNamespace(transaction=nullcontext)
    doc = {"source": CLUB, "status": "archived", "receipt_sha256": receipt_hash, "raw_sha256": original.sha256,
           "received_utc": T.isoformat()}
    assert store.article_inventory(doc)[0]["receipt_sha256"] == receipt_hash
    with pytest.raises(ValueError, match="original_mismatch"):
        store.article_inventory({**doc, "source": "hearts-fc"})


class Store(MemoryStore):
    def article_inventory(self, feed):
        return feed["full_feed_inventory"]

    def scottish_fixtures(self, at):
        return []


def feed_day(store, at, items):
    row = {"status": "archived", "source": CLUB, "received_utc": at.isoformat(), "full_feed_inventory": items}
    return [store.save(iteration.PREFIX + "feeds/" + CLUB + "/" + str(at.date()), row)]


def check(store, at, current, extract=None):
    return facts.measure(store, current, at, clock=lambda: at, blocked=iteration._attempt_block, extractor=extract)


def forbidden(*_):
    pytest.fail("Should not send any packet")


def setup():
    store = Store()
    previous = T - timedelta(days=2)
    feed_day(store, previous, [article(previous, "d")])
    start = T - timedelta(days=1)
    assert check(store, start, feed_day(store, start, [article(start, "f")]), forbidden)["model_calls"] == 0
    return store


def test_measurement_skips_preexisting_versions_and_resumes_partial_persistence():
    store = setup()
    rows = [article(T, "d"), article(T, "a"), article(T, "f"), article(T, "c", "Membership news.")]
    daily = feed_day(store, T, rows)
    calls = []
    def extract(items):
        calls.append(items)
        return {row["article_id"]: [] for row in items}
    out = check(store, T, daily, extract)
    assert (out["articles"], out["period"], out["status"]) == (2, "four_complete_weeks", "extracted")
    assert len(calls) == 1 and set(r["article_id"][-1] for r in calls[0]) == {"a", "c"}
    article_key = facts.ROOT + "articles/" + HASH
    state = store.latest(article_key)
    assert set(state) == {"article_id", "club_id", "received_utc", "receipt_sha256", "raw_sha256",
                          "extracted_at_utc", "facts"}
    assert "excerpt" not in str(state) and state["received_utc"] == T.isoformat()
    del store.docs[article_key]
    assert check(store, T + timedelta(hours=1), daily, forbidden)["status"] == "already_extracted"
    assert store.latest(article_key) == state and len(calls) == 1
    assert check(store, facts.WEEK_END, daily, forbidden)["status"] == "measurement_closed"


def test_shared_legacy_quota_and_refusal_blocks_every_subsequent_fact_call_that_day():
    store = setup()
    daily = feed_day(store, T, [article(T)])
    store.save(iteration.PREFIX + "reviews/" + str(T.date()), {"status": "selected"})
    assert check(store, T, daily, forbidden)["status"] == "codex_daily_success_limit"
    store = setup()
    daily = feed_day(store, T, [article(T)])
    def limited(_):
        raise facts.client.CodexReviewError("codex_rate_limited")
    assert check(store, T, daily, limited)["status"] == "codex_rate_limited"
    assert check(store, T + timedelta(hours=7), daily, forbidden)["status"] == "codex_rate_limited"
    assert len(store.keys(iteration.PREFIX + "call-starts/")) == 1


def test_before_midnight_limits_the_client_budget_and_will_not_start_at_the_boundary(monkeypatch):
    store = setup()
    at = T.replace(hour=23, minute=59, second=45)
    daily = feed_day(store, at, [article(at)])
    timeouts = []
    def extractor(items, *, timeout_seconds):
        timeouts.append(timeout_seconds)
        return {r["article_id"]: [] for r in items}
    monkeypatch.setattr(facts, "extract", extractor)
    assert check(store, at, daily)["status"] == "extracted"
    assert timeouts == [14]

    store = setup()
    at = facts.WEEK_END - timedelta(seconds=1)
    daily = feed_day(store, at, [article(at)])
    assert check(store, at, daily, forbidden)["status"] == "insufficient_time_before_cutoff"
    assert check(store, facts.WEEK_END, daily, forbidden)["status"] == "measurement_closed"
    assert not store.keys(iteration.PREFIX + "call-starts/")


@pytest.mark.parametrize("failure", [False, True])
def test_unexpected_midnight_completion_counts_against_the_actual_day(failure):
    store = setup()
    at = T.replace(hour=23, minute=59)
    after = at + timedelta(seconds=61)
    daily = feed_day(store, at, [article(at)])
    def extractor(items):
        if failure:
            raise facts.client.CodexReviewError("codex_rate_limited")
        return {r["article_id"]: [] for r in items}
    reads = iter([at, at, after])
    got = facts.measure(store, daily, at, clock=lambda: next(reads),
                        blocked=iteration._attempt_block, extractor=extractor)
    assert got["status"] == ("codex_rate_limited" if failure else "extracted")
    next_day = feed_day(store, after, [article(after, "b")])
    stopped = check(store, after + timedelta(minutes=1), next_day, forbidden)
    assert stopped["status"] == ("codex_rate_limited" if failure else "codex_daily_success_limit")
    assert len(store.keys(iteration.PREFIX + "call-starts/")) == 1


def test_late_final_response_is_retained_only_as_a_diagnostic():
    store = setup()
    at = facts.WEEK_END - timedelta(seconds=90)
    daily = feed_day(store, at, [article(at)])
    reads = iter([at, at, facts.WEEK_END])
    result = facts.measure(store, daily, at, clock=lambda: next(reads), blocked=iteration._attempt_block,
                           extractor=lambda items: {r["article_id"]: [] for r in items})
    assert result["status"] == "measurement_closed" and result["gap_count"] == 1
    assert not store.keys(facts.ROOT + "articles/") and not store.keys(facts.ROOT + "success/")
    assert len(store.keys(facts.ROOT + "late-completions/")) == 1


def test_article_receipt_must_precede_an_extraction():
    store = setup()
    ahead = T + timedelta(minutes=1)
    daily = feed_day(store, ahead, [article(ahead)])
    assert check(store, T, daily, forbidden)["status"] == "awaiting_evidence_receipt"
    assert not store.keys(iteration.PREFIX + "call-starts/")
