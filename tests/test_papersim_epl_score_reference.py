from datetime import timedelta
from hashlib import sha256
import json

import pytest

from polymarket_alpha_lab.papersim import epl_score_reference as reference
from polymarket_alpha_lab.papersim.sports_paper_portfolio_store import jsonb
from tests.test_sports_paper_runtime_adoption import db as db, native as native
from tools.historical_replay import epl_score_reference_sync as sync


NOW = reference.REGISTERED_AT + timedelta(hours=4)
TIP = NOW + timedelta(hours=3)
FIXTURE = {"id": "score-1", "revision": 1, "league": "epl", "home": "South", "away": "North", "kickoff": TIP.isoformat()}


def packet(fixture, cutoff):
    clubs = sync.pair(fixture["home"], fixture["away"])
    at = cutoff - timedelta(hours=48)
    history = [{"home": clubs[0], "away": clubs[1], "season": "2627", "kickoff": at.isoformat(), "score": [2, 1]}]
    evidence = {"training_sha256": reference.digest(history), "training_by_season": {"2627": 1},
                "last_training_kickoff": at.isoformat(), "unresolved": [], "publications": []}
    return ({clubs: 4}, {4: {"id": 4, "kickoff": TIP, "finished": False, "issues": set()}}, history, evidence)


def register(conn):
    conn.execute("""INSERT INTO football_notify.fixture(id,revision,kickoff,fixture_state,info,watch,highlight,
        first_seen,last_seen) VALUES(%s,1,%s,'scheduled',%s,false,false,%s,%s)""",
                 (FIXTURE["id"], TIP, jsonb({k: FIXTURE[k] for k in ("league", "home", "away")}), NOW, NOW))


def test_reference_binds_cutoff_reuses_identical_input_and_expires_on_conflict(db, monkeypatch):
    connect, _ = db
    data = packet(FIXTURE, NOW)
    monkeypatch.setattr(sync.sources, "load", lambda reader, fixtures, at: data)
    tick = [NOW]
    monkeypatch.setattr(sync, "_db_now", lambda conn: tick[0] + timedelta(seconds=1))
    with connect() as conn:
        register(conn)
        assert sync.synchronize(conn, reference.REGISTERED_AT - timedelta(seconds=1))["state"] == "before_registration"
        assert sync.synchronize(conn, NOW)["decisions"] == {"score_only_research": 1}
        assert reference.read_forecast(conn, FIXTURE, NOW) is None
        first = reference.read_forecast(conn, FIXTURE, NOW + timedelta(seconds=1))
        assert first["as_of"] == NOW.isoformat() and first["published_at"] == (NOW + timedelta(seconds=1)).isoformat()
        assert reference.valid_probabilities(first["probabilities"]) and reference.valid_probabilities(first["baseline"])
        assert first["eligible_for_recommendation"] is False and first["amount_cny"] == 0
        assert reference.read_forecast(conn, dict(FIXTURE, home="North", away="South"), NOW + timedelta(minutes=2)) is None
        assert reference.read_forecast(conn, dict(FIXTURE, revision=2), NOW + timedelta(minutes=2)) is None
        tick[0] = TIP - timedelta(minutes=25)
        assert sync.synchronize(conn, tick[0])["decisions"] == {"reused": 1}
        assert reference.read_forecast(conn, FIXTURE, tick[0]) == first
        data[3]["unresolved"].append({"id": 33, "home": sync.pair("South", "North")[0], "away": "west",
                                      "reasons": ["conflicting_scores"]})
        assert sync.synchronize(conn, tick[0])["decisions"] == {"unavailable": 1}
        newer = reference.read_forecast(conn, FIXTURE, tick[0] + timedelta(seconds=1))
        assert newer["reason"] == "team_history_unverified" and not newer["probabilities"]
        assert reference.read_forecast(conn, FIXTURE, NOW + timedelta(seconds=1)) == first
        conn.execute("UPDATE football_notify.source_cache SET payload='{}'::jsonb WHERE cache_key=%s",
                     (reference.PREFIX + "inputs/" + first["source_sha256"],))
        assert reference.read_forecast(conn, FIXTURE, NOW + timedelta(seconds=1)) is None


def test_late_first_publication_and_current_xg_never_publish_new_score_probabilities(db, monkeypatch):
    connect, _ = db
    tick = TIP - timedelta(minutes=59)
    monkeypatch.setattr(sync, "_db_now", lambda conn: tick)
    monkeypatch.setattr(sync.sources, "load", lambda reader, fixtures, at: packet(FIXTURE, at))
    with connect() as conn:
        register(conn)
        assert sync.synchronize(conn, tick)["decisions"] == {"unavailable": 1}
        cold = reference.read_forecast(conn, FIXTURE, tick)
        assert cold["reason"] == "first_calculation_window_closed" and not cold["probabilities"]
        assert sync.synchronize(conn, tick)["decisions"] == {"reused": 1}
        monkeypatch.setattr(sync.sources, "load", lambda *args: (_ for _ in ()).throw(AssertionError("source queried")))
        tick += timedelta(seconds=5)
        sync.synchronize(conn, tick, current_model_reader=lambda *args: {"probabilities": {"home": .5}})
        assert reference.read_forecast(conn, FIXTURE, tick)["reason"] == "current_xg_model_available"


def test_late_input_change_preserves_its_first_withdrawal_time_and_source(db, monkeypatch):
    connect, _ = db
    tick = NOW
    data = packet(FIXTURE, NOW)
    monkeypatch.setattr(sync, "_db_now", lambda conn: tick)
    monkeypatch.setattr(sync.sources, "load", lambda reader, fixtures, at: data)
    with connect() as conn:
        register(conn)
        assert sync.synchronize(conn, tick)["decisions"] == {"score_only_research": 1}
        first = reference.read_forecast(conn, FIXTURE, tick)
        data[2][0]["score"] = [3, 0]
        data[3]["training_sha256"] = reference.digest(data[2])
        tick = TIP - timedelta(minutes=49)
        assert sync.synchronize(conn, tick)["decisions"] == {"unavailable": 1}
        revised = reference.read_forecast(conn, FIXTURE, tick)
        assert revised["reason"] == "inputs_changed_inside_final_hour" and not revised["probabilities"]
        assert revised["training_sha256"] == reference.digest(data[2])
        tick += timedelta(minutes=3)
        assert sync.synchronize(conn, tick)["decisions"] == {"reused": 1}
        assert reference.read_forecast(conn, FIXTURE, tick) == revised
        assert reference.read_forecast(conn, FIXTURE, NOW) == first


def test_target_requires_unique_order_exact_time_and_unfinished_source():
    data = packet(FIXTURE, NOW)
    for case in (dict(FIXTURE, home="North", away="South"), dict(FIXTURE, kickoff=(TIP + timedelta(seconds=1)).isoformat())):
        prepared, fit = sync._assessment(case, data)
        assert prepared["status"] == "unavailable" and fit is None
    data[1][4]["finished"] = True
    assert sync._assessment(FIXTURE, data)[0]["reason"] == "source_fixture_changed_or_finished"


def test_nested_fixture_status_and_clocks_must_agree_with_the_registered_revision():
    info = {**FIXTURE, "state": "scheduled", "kickoff": TIP.isoformat().replace("+00:00", "Z")}
    row = {**FIXTURE, "fixture_state": "scheduled", "info": info}
    assert reference.identity(row) == FIXTURE
    for updates in ({"state": "finished"}, {"state": None}, {"fixture_state": "postponed"},
                    {"kickoff": (TIP + timedelta(seconds=1)).isoformat()},
                    {"kickoff": None}, {"kickoff": "invalid"}, {"kickoff": TIP.replace(tzinfo=None)}):
        assert reference.identity({**row, "info": {**info, **updates}}) is None
    for updates in ({"fixture_state": "cancelled"}, {"kickoff": None}, {"kickoff": "invalid"}, {"info": None}):
        assert reference.identity({**row, **updates}) is None


def test_bad_fixture_cannot_stop_an_adjacent_forecast_or_expose_an_old_result(db, monkeypatch):
    connect, _ = db
    seen = []

    def load(reader, fixtures, cutoff):
        seen.extend(f["id"] for f in fixtures)
        return packet(FIXTURE, cutoff)

    monkeypatch.setattr(sync.sources, "load", load)
    monkeypatch.setattr(sync, "_db_now", lambda conn: NOW + timedelta(seconds=1))
    with connect() as conn:
        register(conn)
        bad = {**FIXTURE, "kickoff": "invalid", "state": "scheduled"}
        conn.execute("""INSERT INTO football_notify.fixture(id,revision,kickoff,fixture_state,info,watch,highlight,
            first_seen,last_seen) VALUES('bad-row',1,%s,'scheduled',%s,false,false,%s,%s)""",
                     (TIP, jsonb(bad), NOW, NOW))
        assert sync.synchronize(conn, NOW)["decisions"] == {"fixture_identity_unverified": 1, "score_only_research": 1}
        assert seen == [FIXTURE["id"]]
        publication = reference.read_forecast(conn, FIXTURE, NOW + timedelta(seconds=1))
        for updates in ({"state": "finished"}, {"kickoff": bad["kickoff"]}):
            assert reference.read_forecast(conn, {**FIXTURE, "info": {**FIXTURE, **updates}},
                                           NOW + timedelta(seconds=1)) is None
        assert reference.read_forecast(conn, FIXTURE, NOW + timedelta(seconds=1)) == publication


def test_private_current_csv_needs_bound_receipt_exact_kickoff_and_real_center_publication():
    sources = sync.sources
    kickoff = reference.utc("2026-12-03T20:00:00Z")
    received = "2026-12-05T23:45:00+00:00"
    clubs = sync.pair("Tottenham", "Fulham")
    pairs = {clubs: 86658}
    fixture = {"kickoff": kickoff, "scores": set(), "issues": set(), "evidence": set(), "finished": False}
    fixtures = {86658: fixture}
    raw = b"Div,Date,Time,HomeTeam,AwayTeam,FTHG,FTAG,FTR\nE0,03/12/2026,20:00,Tottenham,Fulham,1,1,D\n"
    body_sha = sha256(raw).hexdigest()
    wire = json.dumps({"url": sources.FOOTBALL_DATA_URL, "method": "GET", "status": 200, "content_type": "text/csv",
                       "requested_at": "2026-12-05T23:44:59Z", "received_at": received,
                       "http_last_modified": "Fri, 04 Dec 2026 12:33:59 GMT", "bytes": len(raw),
                       "body_sha256": body_sha}).encode()
    receipt_sha = sha256(wire).hexdigest()
    body_path = sources.FOOTBALL_DATA_PATH + "/" + receipt_sha + ".csv"
    receipt_path = "receipts/" + receipt_sha + ".json"
    body = {"path": body_path, "sha256": body_sha, "receipt_id": "research/" + receipt_sha, "bytes": len(raw),
            "publisher_received_at": received, "source_published_at": "2026-12-04T12:33:59Z"}
    envelope = {"path": receipt_path, "sha256": receipt_sha, "receipt_id": "research/receipt/" + receipt_sha,
                "bytes": len(wire), "publisher_received_at": received, "source_published_at": None}
    manifest = {"files": [body, envelope]}
    listing = {"dataset_id": sources.epl_scores.CENTER_DATASET, "version": "epl-2627-example", "manifest_sha256": "a"*64,
               "source": "Football-Data historical CSV", "publisher": "polymarket-alpha-lab", "audience": "alpha",
               "batch_id": 80, "published_at": NOW.isoformat()}

    class Reader:
        def manifest(self, *args, as_of):
            return manifest

        def read(self, release, entries, *, as_of):
            return {m["path"]: {body_path: raw, receipt_path: wire}[m["path"]] for m in entries}

    reader = Reader()
    with pytest.raises(ValueError, match="publication outside"):
        sources._football_data_scores(reader, [listing], NOW - timedelta(microseconds=1), pairs, fixtures, [])
    assert not fixture["scores"]
    sources._football_data_scores(reader, [listing], NOW, pairs, fixtures, [])
    assert fixture["scores"] == {(1, 1)} and fixture["evidence"] == {body_sha}
    fixture["scores"].add((2, 2))
    sources._football_data_scores(reader, [listing], NOW, pairs, fixtures, [])
    assert fixture["scores"] == {(1, 1), (2, 2)}
    fixture.update(kickoff=kickoff + timedelta(minutes=1), scores=set())
    sources._football_data_scores(reader, [listing], NOW, pairs, fixtures, [])
    assert not fixture["scores"] and fixture["issues"] == {"football_data_kickoff_conflict"}
    envelope["receipt_id"] = "unrelated"
    with pytest.raises(ValueError, match="unverified_football_data_receipt"):
        sources._football_data_scores(reader, [listing], NOW, pairs, fixtures, [])
    manifest["files"].remove(envelope)
    with pytest.raises(ValueError, match="missing_football_data_source_receipt"):
        sources._football_data_scores(reader, [listing], NOW, pairs, fixtures, [])


def test_ordinary_reads_are_reused_only_for_the_identical_request_and_scan(monkeypatch):
    calls = []

    def request(reader, operation, **fields):
        calls.append((operation, fields))
        return len(calls)

    monkeypatch.setattr(sync.sources.HistoryReader, "request", request)
    reader = sync.sources.ScanHistoryReader()
    args = {"dataset_id": "scores", "version": "first", "paths": ["scores.csv"], "as_of": NOW.isoformat()}
    assert reader.request("read", **args) == reader.request("read", **args) == 1
    assert reader.request("read", **{**args, "version": "second"}) == 2
    assert reader.request("read", **{**args, "paths": ["receipt.json"]}) == 3
    assert reader.request("read", **{**args, "as_of": TIP.isoformat()}) == 4
    assert reader.request("list", as_of=NOW.isoformat()) == 5
    assert reader.request("list", as_of=NOW.isoformat()) == 5
    assert sync.sources.ScanHistoryReader().request("list", as_of=NOW.isoformat()) == 6
