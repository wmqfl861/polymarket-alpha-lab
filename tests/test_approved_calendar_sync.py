from copy import deepcopy
from datetime import UTC, datetime, timedelta

import pytest

from polymarket_alpha_lab.papersim.sports_paper_portfolio_store import jsonb
from tests.test_sports_paper_runtime_adoption import db as db, native as native
from tools.historical_replay import sync_approved_calendars as sync
from tools.historical_replay.calendar_snapshot import (
    NO_SOURCE, OPENLIGADB_ELEVEN_PIN, OPENLIGADB_ELEVEN_PUBLISHED_AT, SOURCE_POLICY, bound_snapshot, calendar_summary,
)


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


def german_observation():
    fixture = dict(FIXTURE, id="market-bun", league="bun", home="Bayern", away="Mainz")
    obs = {**observation(NOW), "registered_fixture": fixture["id"], "league": "bun", "home": "Bayern", "away": "Mainz"}
    for key in ("receipt", "previous_receipt"):
        item = obs["sources"]["openligadb"][key]
        item.update(dataset=OPENLIGADB_ELEVEN_PIN[0], path=f"versions/{item['sha256']}/getmatchdata/bl1/2026.json",
            source_competition={"league": "bun", "league_id": 4937, "shortcut": "bl1", "season": 2026},
            source_url="https://api.openligadb.de/getmatchdata/bl1/2026")
    return fixture, obs


def rehash(document):
    return {**document, "sha256": sync._digest({k: v for k, v in document.items() if k != "sha256"})}


def test_calendar_policy_binds_the_provider_set_and_preserves_legacy_receipts():
    fixture, observation = german_observation()
    doc = sync.document_for(fixture, observation, NOW)
    assert doc["source_policy"] == SOURCE_POLICY
    assert calendar_summary(doc, fixture, NOW)["state"] == "fresh"
    assert calendar_summary(doc, fixture, NOW + timedelta(minutes=26))["state"] == "historical"
    old = deepcopy(doc)
    del old["source_policy"]
    assert bound_snapshot(rehash(old), fixture, NOW) is None
    del old["sources"]["openligadb"]
    assert bound_snapshot(rehash(old), fixture, NOW)["sources"] == old["sources"]
    assert bound_snapshot(rehash({**old, "source_policy": SOURCE_POLICY}), fixture, NOW) is None
    for marker in (None, 2, "unknown"):
        assert bound_snapshot(rehash({**doc, "source_policy": marker}), fixture, NOW) is None
    spain = dict(fixture, league="lal")
    assert bound_snapshot(rehash(dict(doc, league="lal")), spain, NOW) is None
    invalid = deepcopy(doc)
    invalid["sources"]["unknown"] = invalid["sources"].pop("openligadb")
    assert bound_snapshot(rehash(invalid), fixture, NOW) is None


def test_dutch_calendar_needs_two_original_observations_and_matches_the_native_competition_case():
    fx, obs = german_observation()
    fx["league"] = obs["league"] = "ere"
    original = obs["sources"]["openligadb"]
    for key in ("receipt", "previous_receipt"):
        item = original[key]
        item.update(path=f"versions/{item['sha256']}/getmatchdata/ere/2026/34.json",
                    source_competition={"league": "ere", "league_id": 6027, "shortcut": "ERE", "season": 2026},
                             source_url="https://api.openligadb.de/getmatchdata/ere/2026/34")
    def read():
        return calendar_summary(sync.document_for(fx, obs, NOW), fx, NOW)["sources"]["openligadb"]
    assert read()["state"] == "fresh"
    original["previous_receipt"]["source_competition"]["shortcut"] = "ere"
    assert read()["state"] == "unchecked"
    del original["previous_receipt"]
    original.update(reschedule="unverified", state="historical", reasons=["reschedule_not_verified"])
    assert read()["state"] == "historical" and read()["reasons"] == ["reschedule_not_verified"]


@pytest.mark.parametrize("key", ["receipt", "previous_receipt"])
@pytest.mark.parametrize("defect", ["scope", "missing_scope", "url", "foreign_host", "round", "native_prior",
                                     "dataset", "path", "batch", "manifest"])
def test_wrong_competition_or_legacy_only_native_observation_cannot_verify_bundesliga(key, defect):
    fixture, observation = german_observation()
    doc = sync.document_for(fixture, observation, NOW)
    receipt = doc["sources"]["openligadb"][key]
    if defect == "scope":
        receipt["source_competition"]["league_id"] = 5996
    elif defect == "missing_scope":
        del receipt["source_competition"]
    elif defect == "dataset":
        receipt["dataset"] = "peer-openligadb-epl"
    elif defect == "path":
        receipt["path"] = f"versions/{receipt['sha256']}/getmatchdata/pl/2026.json"
    elif defect == "batch":
        receipt["batch_id"] = 76
    elif defect == "manifest":
        receipt["manifest_sha256"] = OPENLIGADB_ELEVEN_PIN[2]
    elif defect == "native_prior":
        receipt.update(http_status=None, http_evidence_batch_id=57,
                       http_evidence_dataset="peer-football-source-receipts-s2",
                       http_evidence_version="source-778449c9b1e1b7159e00",
                       http_evidence_manifest_sha256="bc77ac2b9f08229691e2ad535a2f3558ef6be03a22564054ca527e34354cc1c6",
                       http_receipt_sha256="cb0ec29a402159f247d9af9b89dee0e1c564761b3df8bece26588e53cbc7c911",
                       http_event_receipt_id="pm861-openligadb-native-v1:" + "c"*64)
    else:
        receipt["source_url"] = {
            "url": "https://api.openligadb.de/getmatchdata/pl/2026",
            "round": "https://api.openligadb.de/getmatchdata/bl1/2026/35",
            "foreign_host": "https://example.org/getmatchdata/bl1/2026",
        }[defect]
    item = bound_snapshot(rehash(doc), fixture, NOW)["sources"]["openligadb"]
    assert item["state"] == "unchecked" and "valid_until" not in item


def test_the_first_multi_league_release_binds_its_publication_time_and_keeps_later_releases_extensible():
    fx, obs = german_observation()
    published = sync._time(OPENLIGADB_ELEVEN_PUBLISHED_AT)
    fx["kickoff"] = obs["kickoff_beijing"] = (published+timedelta(hours=3)).isoformat()
    original = obs["sources"]["openligadb"]
    original["kickoff_utc"] = fx["kickoff"]
    for key, at in (("receipt", published - timedelta(minutes=4)), ("previous_receipt", published-timedelta(days=1))):
        item = original[key]
        item.update(version=OPENLIGADB_ELEVEN_PIN[1], manifest_sha256=OPENLIGADB_ELEVEN_PIN[2], batch_id=76,
                    center_published_at=OPENLIGADB_ELEVEN_PUBLISHED_AT,
                    http_requested_at=(at-timedelta(seconds=1)).isoformat(), http_received_at=at.isoformat())
    def state():
        return calendar_summary(sync.document_for(fx, obs, published), fx, published)["sources"]["openligadb"]["state"]
    assert state() == "fresh"
    original["receipt"]["center_published_at"] = (published-timedelta(seconds=1)).isoformat()
    assert state() == "unchecked"
    original["receipt"].update(version="later-original", manifest_sha256="f"*64, batch_id=77,
                               center_published_at=published.isoformat())
    assert state() == "fresh"


@pytest.mark.parametrize("league", ["por", "scop", "bel1", "nor", "tur"])
def test_independent_research_documents_have_an_explicit_missing_provider_and_cannot_claim_a_foreign_one(league):
    fx = dict(FIXTURE, league=league)
    obs = {**observation(NOW), "league": league, "sources": {}, "reason": NO_SOURCE}
    doc = sync.document_for(fx, obs, NOW)
    summary = calendar_summary(doc, fx, NOW)
    assert summary["state"] == "unchecked" and summary["sources"] == {} and summary["reason"] == NO_SOURCE
    assert summary["snapshot_sha256"] == doc["sha256"] and doc["source_policy"] == SOURCE_POLICY
    missing = {k: v for k, v in doc.items() if k != "reason"}
    assert bound_snapshot(rehash(missing), fx, NOW) is None
    with pytest.raises(ValueError, match="different_sources"):
        sync.document_for(fx, {k: v for k, v in obs.items() if k != "reason"}, NOW)
    foreign = dict(doc, sources={"openligadb": source(NOW)})
    assert bound_snapshot(rehash(foreign), fx, NOW) is None
    assert calendar_summary(None, fx, NOW)["reason"] == NO_SOURCE
    assert calendar_summary(None, fx, NOW)["snapshot_state"] == "not_received"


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


def test_scheduled_calendar_sync_counts_independent_fixtures_without_inventing_an_alternate_source(db):
    connect, _ = db
    class Reader:
        catalog = {"entries": []}
        def __init__(self, as_of):
            assert sync._time(as_of) == NOW

    with connect() as conn:
        for key, league in (("r-portugal", "por"), ("r-belgium", "bel1"), ("other", "unknown")):
            fx = dict(FIXTURE, id=key, league=league, sport="football")
            conn.execute("""INSERT INTO football_notify.fixture
                (id,revision,kickoff,fixture_state,info,watch,highlight,first_seen,last_seen)
                VALUES (%s,1,%s,'scheduled',%s,true,false,%s,%s)""", (key, TIP, jsonb(fx), NOW, NOW))
        with conn.transaction():
            output = sync.synchronize(conn, NOW, reader_factory=Reader)
            assert output["source_states"] == {NO_SOURCE: 2} and output["scheduled"] == 2 and output["complete"]
            repeated = sync.synchronize(conn, NOW, reader_factory=Reader)
            assert repeated["state"] == "same_publications_and_fixtures"
        for key in ("r-portugal", "r-belgium"):
            doc = sync._lookup(conn, sync.PREFIX + f"fixture/{key}/1")
            assert doc["reason"] == NO_SOURCE and doc["sources"] == {} and doc["source_policy"] == SOURCE_POLICY
            assert sync._lookup(conn, sync.PREFIX + "receipt/" + doc["sha256"]) == doc
        assert sync._lookup(conn, sync.PREFIX + "fixture/other/1") is None
