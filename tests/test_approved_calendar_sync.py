from datetime import UTC, datetime, timedelta

import pytest

from polymarket_alpha_lab.papersim.sports_paper_portfolio_store import jsonb
from tests.test_sports_paper_runtime_adoption import db as db, native as native
from tools.historical_replay import sync_approved_calendars as sync
from tools.historical_replay.calendar_snapshot import bound_snapshot


NOW = datetime(2026, 12, 5, 12, tzinfo=UTC)
TIP = NOW + timedelta(hours=2)
FIXTURE = {"id": "market-1", "league": "epl", "home": "Home", "away": "Away",
           "revision": 1, "kickoff": TIP.isoformat()}


def source(at):
    def receipt(observed):
        return dict(dataset="test-calendar", version="v1", manifest_sha256="a"*64, path="source.json",
                    batch_id=1, bytes=12, sha256="b"*64, http_receipt_sha256="c"*64, http_status=200,
                    http_requested_at=(observed-timedelta(seconds=1)).isoformat(), http_received_at=observed.isoformat(),
                    publisher_received_at=observed.isoformat(), center_published_at=observed.isoformat())
    return {"state": "fresh", "identity": "same_home_away", "clock": "exact", "kickoff_utc": TIP.isoformat(),
            "reasons": [], "unplayed": True, "reschedule": "unchanged", "receipt": receipt(at),
            "previous_receipt": receipt(at-timedelta(hours=1))}


def observation(at):
    return {"registered_fixture": FIXTURE["id"], "league": "epl", "home": "Home", "away": "Away",
            "kickoff_beijing": TIP.isoformat(), "sources": {
                "openfootball": {"state": "historical", "reasons": ["missing_time"]}, "openligadb": source(at)}}


def test_expiry_uses_original_http_clock_and_leaves_the_immutable_receipt_intact():
    body = sync.document_for(FIXTURE, observation(NOW-timedelta(minutes=22)), NOW)
    for minutes, state in [(0, "fresh"), (3, "fresh"), (4, "historical")]:
        view = bound_snapshot(body, FIXTURE, NOW + timedelta(minutes=minutes))
        assert view["sources"]["openligadb"]["state"] == state
    assert body["sources"]["openligadb"]["state"] == "fresh"
    assert bound_snapshot(body, dict(FIXTURE, revision=2), NOW) is None
    assert bound_snapshot(body, dict(FIXTURE, away="Other"), NOW) is None
    assert bound_snapshot(body, FIXTURE, NOW-timedelta(seconds=1)) is None
    assert bound_snapshot(dict(body, home="Other"), FIXTURE, NOW) is None


def test_openfootball_snapshot_expires_when_its_branch_observation_expires_first():
    obs = observation(NOW)
    item = obs["sources"]["openfootball"] = source(NOW)
    for receipt in (item["receipt"], item["previous_receipt"]):
        head = datetime.fromisoformat(receipt["http_received_at"]) - timedelta(minutes=24)
        receipt.update(upstream_revision_verified_at=head.isoformat(), upstream_revision="a" * 40,
                       upstream_head_path="observations/branch.json", upstream_head_sha256="b" * 64)
    body = sync.document_for(FIXTURE, obs, NOW)
    expiry = NOW + timedelta(minutes=1)
    assert bound_snapshot(body, FIXTURE, expiry)["sources"]["openfootball"]["valid_until"] == expiry.isoformat()
    expired = bound_snapshot(body, FIXTURE, expiry + timedelta(seconds=1))["sources"]["openfootball"]
    assert expired["state"] == "historical" and expired["age_seconds"] == 61
    assert expired["freshness"] == "fresh"
    assert expired["reasons"] == ["current_revision_evidence_expired"] and "valid_until" not in expired
    assert body["sources"]["openfootball"]["state"] == "fresh"
    item["previous_receipt"].pop("upstream_head_sha256")
    assert sync.document_for(FIXTURE, obs, NOW)["sources"]["openfootball"]["state"] == "unchecked"
    item["receipt"]["upstream_revision_verified_at"] = (NOW + timedelta(minutes=2)).isoformat()
    assert sync.document_for(FIXTURE, obs, NOW)["sources"]["openfootball"]["state"] == "unchecked"


def test_historical_calendar_preserves_its_reason_and_updates_http_age():
    obs = observation(NOW)
    item = obs["sources"]["openfootball"] = source(NOW)
    item.update(state="historical", freshness="fresh", reasons=["missing_current_revision_evidence"])
    body = sync.document_for(FIXTURE, obs, NOW)
    later = bound_snapshot(body, FIXTURE, NOW + timedelta(minutes=30))["sources"]["openfootball"]
    assert (later["state"], later["freshness"], later["age_seconds"]) == ("historical", "expired", 1800)
    assert later["reasons"] == ["missing_current_revision_evidence", "expired_source_http_receipt"]
    assert body["sources"]["openfootball"]["reasons"] == ["missing_current_revision_evidence"]
    assert body["sources"]["openfootball"]["freshness"] == "fresh"


@pytest.mark.parametrize("failure", ["duplicate_observation", "different_kickoff", "postponed", "future_receipt"])
def test_unverifiable_fresh_claim_cannot_qualify(failure):
    obs = observation(NOW)
    item = obs["sources"]["openligadb"]
    if failure == "duplicate_observation":
        item["previous_receipt"] = item["receipt"]
    elif failure == "different_kickoff":
        item["kickoff_utc"] = (TIP+timedelta(hours=1)).isoformat()
    elif failure == "postponed":
        item["unplayed"] = False
    else:
        item["receipt"]["http_received_at"] = (NOW+timedelta(seconds=1)).isoformat()
    body = sync.document_for(FIXTURE, obs, NOW)
    assert body["sources"]["openligadb"]["state"] == "unchecked"
    assert bound_snapshot(body, FIXTURE, NOW)["sources"]["openligadb"]["state"] == "unchecked"


def test_private_postgres_tips_do_not_regress_and_raw_receipts_survive_retries(db):
    connect, _ = db
    first = sync.document_for(FIXTURE, observation(NOW), NOW)
    later = NOW+timedelta(minutes=1)
    second = sync.document_for(FIXTURE, observation(later), later)
    with connect() as connection:
        connection.execute("""INSERT INTO football_notify.fixture
            (id,revision,kickoff,fixture_state,info,watch,highlight,first_seen,last_seen)
            VALUES (%s,1,%s,'scheduled',%s,true,false,%s,%s)""",
            (FIXTURE["id"], TIP, jsonb(dict(FIXTURE, sport="football")), NOW, NOW))
        assert sync.fixtures_at(connection, NOW) == [FIXTURE]
        connection.execute("UPDATE football_notify.fixture SET last_seen=%s WHERE id=%s", (later, FIXTURE["id"]))
        assert sync.fixtures_at(connection, NOW) == []
        with connection.transaction():
            assert sync.publish(connection, FIXTURE, first) == "stored"
            assert sync.publish(connection, FIXTURE, sync.document_for(FIXTURE, observation(NOW), later)) == "same_receipt"
            assert sync.publish(connection, FIXTURE, second) == "stored"
            assert sync.publish(connection, FIXTURE, first) == "newer_already_stored"
        tip = sync.PREFIX+"fixture/market-1/1"
        assert sync._lookup(connection, tip) == second
        assert sync._lookup(connection, sync.PREFIX+"receipt/"+first["sha256"]) == first
        connection.execute("UPDATE football_notify.fixture SET revision=2 WHERE id=%s", (FIXTURE["id"],))
        assert sync.publish(connection, FIXTURE, second) == "fixture_changed"
        assert sync._lookup(connection, tip) == second
