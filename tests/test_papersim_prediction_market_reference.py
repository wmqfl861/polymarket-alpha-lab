from copy import deepcopy
from datetime import UTC, datetime, timedelta
from email.message import Message
from hashlib import sha256
from io import BytesIO
import json
from urllib.error import HTTPError

import pytest

from polymarket_alpha_lab.papersim import prediction_market_reference as market
from tests.test_sports_paper_runtime_adoption import db as db, native as native


NOW = datetime(2026, 12, 2, 10, tzinfo=UTC)


def sample(sport="football", now=NOW):
    hoops = sport == "basketball"
    kickoff = now + timedelta(hours=1)
    base = "cbb-red-blue-2026-12-02" if hoops else "bra-blu-red-2026-12-02"
    info = {"id": "fixture", "root_event_id": "81", "game_id": "41", "base_slug": base, "sport": sport,
            "league": "cbb" if hoops else "bra", "home_id": "11", "away_id": "12",
            "home": "Blue Tigers", "away": "Red Bears", "kickoff": kickoff.isoformat()}
    row = {"id": info["id"], "revision": 2, "info": info, "kickoff": kickoff, "fixture_state": "scheduled"}
    event = {"id": "81", "slug": base, "gameId": 41, "active": True, "closed": False, "archived": False,
             "startTime": kickoff.isoformat(), "teams": [
                 {"ordering": side, "id": info[side + "_id"], "name": info[side]} for side in ("away", "home")
             ], "markets": []}
    mapping = [("away", .28, .32)] if hoops else [("home", .44, .46), ("draw", .2, .22), ("away", .28, .3)]
    for i, (side, bid, ask) in enumerate(mapping, 1):
        title = "Draw (Blue Tigers vs. Red Bears)" if side == "draw" else info[side]
        game_id = str(100 + i)
        if hoops:
            description = ('If the Red Bears win, the market will resolve to "Red Bears".\n'
                           'If the Blue Tigers win, the market will resolve to "Blue Tigers".\n'
                           'The result is based on the final score including any overtime periods.')
        else:
            subject = "the game ends in a draw" if side == "draw" else title + " wins"
            description = (f'If {subject}, this market will resolve to "Yes".\n'
                           "Only the first 90 minutes of regular play plus stoppage time count.")
        event["markets"].append({
            "id": game_id, "conditionId": "0x" + str(i) * 64, "groupItemTitle": title, "question": "Blue vs. Red?",
            "description": description, "resolutionSource": "https://www.ncaa.com/", "sportsMarketType": "moneyline",
            "slug": base if hoops else base + "-" + side, "active": True, "closed": False, "archived": False,
            "acceptingOrders": True, "enableOrderBook": True, "gameStartTime": kickoff.isoformat(),
            "updatedAt": (now - timedelta(minutes=1)).isoformat(), "bestBid": bid, "bestAsk": ask,
            "outcomes": '["Red Bears","Blue Tigers"]' if hoops else '["Yes","No"]',
            "clobTokenIds": json.dumps([str(i * 10 + 1), str(i * 10 + 2)]),
        })
    return row, event


@pytest.mark.parametrize("sport", ["football", "basketball"])
def test_same_event_full_game_midpoints_recompute_and_identify_the_source(sport):
    row, ev = sample(sport)
    raw = json.dumps([ev]).encode()
    digest = sha256(raw).hexdigest()
    p = market.parse_fixture_reference(row, ev, NOW, digest)
    row["market_wire_sha256"] = digest
    assert market.valid_reference(p, row, NOW)
    expected = {"home": .7, "away": .3} if sport == "basketball" else {
        "home": .45 / .95, "draw": .21 / .95, "away": .29 / .95,
    }
    assert p["probabilities"] == pytest.approx(expected)
    assert p["models"] == [] and p["basis"] == "market_reference"
    assert not market.valid_reference(p, row, NOW + timedelta(minutes=4))
    p["quotes"][0]["sha256"] = "0" * 64
    assert not market.valid_reference(p, row, NOW)


def test_market_packet_cannot_claim_another_direction_match_revision_or_quote_time():
    row, ev = sample()
    digest = "4" * 64
    packet = market.parse_fixture_reference(row, ev, NOW, digest)
    row["market_wire_sha256"] = digest
    for mutate in (
        lambda p: p["probabilities"].update(home=.99),
        lambda p: p["quotes"].pop(),
        lambda p: p["quotes"][0].update(event_id="999"),
        lambda p: p["quotes"][0].update(condition_id=p["quotes"][1]["condition_id"]),
        lambda p: p.update(revision=3),
        lambda p: p.update(valid_until=(NOW + timedelta(minutes=20)).isoformat()),
        lambda p: p.update(quoted_at=NOW.isoformat()),
    ):
        bad = deepcopy(packet)
        mutate(bad)
        assert not market.valid_reference(bad, row, NOW)
    assert not market.valid_reference(packet, dict(row, market_wire_sha256=None), NOW)


@pytest.mark.parametrize("change", ["home_away", "kickoff", "closed", "stale", "missing", "crossed", "wrong_period"])
def test_missing_or_mismatched_information_never_generates_a_market_probability(change):
    row, ev = sample()
    if change == "home_away":
        ev["teams"][0]["ordering"], ev["teams"][1]["ordering"] = "home", "away"
    elif change == "kickoff":
        ev["startTime"] = (row["kickoff"] + timedelta(minutes=1)).isoformat()
    elif change == "closed":
        ev["closed"] = True
    elif change == "stale":
        ev["markets"][1]["updatedAt"] = (NOW - timedelta(minutes=6)).isoformat()
    elif change == "missing":
        ev["markets"].pop()
    elif change == "crossed":
        ev["markets"][0].update(bestBid=.95, bestAsk=.25)
    else:
        ev["markets"][0]["description"] = 'If Blue Tigers wins, this market will resolve to "Yes". First half only.'
    with pytest.raises(ValueError):
        market.parse_fixture_reference(row, ev, NOW, "a" * 64)


def test_basketball_requires_explicit_full_game_overtime_and_respects_listed_outcome_order():
    row, ev = sample("basketball")
    ev["markets"][0]["description"] = ev["markets"][0]["description"].replace(
        "final score including any overtime periods", "regulation time only")
    with pytest.raises(ValueError, match="complete_overtime_moneyline_unavailable"):
        market.parse_fixture_reference(row, ev, NOW, "f" * 64)


@pytest.mark.parametrize("code", [401, 403, 429])
def test_original_public_transport_refusal_is_reported_without_retry(code):
    class Denied:
        calls = 0

        def open(self, url, *, timeout_seconds):
            self.calls += 1
            assert url.endswith("id=81&id=82&limit=2")
            raise HTTPError(url, code, "denied", Message(), BytesIO())

    opener = Denied()
    with pytest.raises(market.SourceRefused) as error:
        market.fetch_events(["81", "82"], opener=opener)
    assert error.value.status == code and opener.calls == 1


def test_html_or_multiple_unverified_events_cannot_become_source_prices():
    class Page(BytesIO):
        status = 200

        def open(self, url, *, timeout_seconds):
            self.url = url
            self.headers = Message()
            self.headers["Content-Type"] = "text/html"
            return self

        def geturl(self):
            return self.url

    with pytest.raises(market.SourceRefused, match="gamma_html_response"):
        market.fetch_events(["81"], opener=Page(b"<html>"))
    for contents in ([{"id": "81"}, {"id": "81"}], [{"id": "82"}]):
        with pytest.raises(ValueError):
            market._events(json.dumps(contents).encode(), ["81"])


def _seed(conn, row):
    conn.execute(
        """INSERT INTO football_notify.fixture(id,revision,kickoff,fixture_state,info,watch,highlight,first_seen,last_seen)
             VALUES(%s,%s,%s,'scheduled',%s,true,false,clock_timestamp(),clock_timestamp())""",
        (row["id"], row["revision"], row["kickoff"], market.jsonb(row["info"])),
    )
    market._save(conn, market.PREFIX + "current/fixture/2", {"scope": "reference", "forecast": {"basis": "unavailable"}})


def test_private_postgres_wire_retention_quota_and_permanent_refusal_latch(db, monkeypatch):
    connect, _ = db
    with connect() as conn:
        now = conn.execute("SELECT clock_timestamp() AS t").fetchone()["t"]
        row, event = sample(now=now)
        _seed(conn, row)
        calls = []

        def injected(ids):
            calls.append(ids)
            return json.dumps([event]).encode(), now

        with connect() as other:
            conn.execute("SELECT pg_advisory_lock(hashtext(%s))", (market.CONTROL,))
            assert market.collect(other, now, fetch=injected) == {"state": "already_running"}
            conn.execute("SELECT pg_advisory_unlock(hashtext(%s))", (market.CONTROL,))
            assert calls == []

        first = market.collect(conn, now, fetch=injected)
        assert first["counts"] == {"recorded": 1} and calls == [["81"]]
        packet = market._cache(conn, market.PREFIX + "market/fixture/2")
        wire = market._cache(conn, market.PREFIX + "market-wire/" + first["sha256"])
        assert market.valid_reference(packet, dict(row, market_wire_sha256=first["sha256"], market_wire=wire), now)
        assert market.collect(conn, now, fetch=injected)["requested_events"] == 0 and len(calls) == 1
        future = now + timedelta(minutes=6)

        def refused(ids):
            calls.append(ids)
            raise market.SourceRefused("gamma_http_refusal", 429)

        assert market.collect(conn, future, fetch=refused)["state"] == "paused"
        assert market.collect(conn, future + timedelta(minutes=30), fetch=injected)["state"] == "paused"
        assert len(calls) == 2 and market._cache(conn, market.PAUSE)["status"] == 429
        from polymarket_alpha_lab.papersim import euro_soccer_store as archive, source_pauses

        events = source_pauses.CacheEvents(conn)
        digest = archive.source_status(events, market.PAUSE)["pause_sha256"]
        first_pause = events.latest(market.PAUSE)
        monkeypatch.setattr(source_pauses, "connect_sports_paper_peer", lambda **kwargs: connect())
        assert source_pauses.main(["gamma-reference", "--resume", digest, "--basis", "isolated owner decision"]) == 0
        assert market.collect(conn, future + timedelta(seconds=15), fetch=refused)["state"] == "request_quota"
        assert market.collect(conn, future + timedelta(seconds=90), fetch=refused)["state"] == "paused"
        assert len(calls) == 3 and events.latest(market.PAUSE) == first_pause
        assert archive.source_status(events, market.PAUSE)["pause_sha256"] != digest


def test_provider_game_id_added_after_first_scan_keeps_registered_market_and_handicap_identity(db, monkeypatch):
    import sys
    from contextlib import nullcontext
    from types import SimpleNamespace

    from polymarket_alpha_lab.papersim import fixture_predictions
    from polymarket_alpha_lab.papersim.football_scan import public_data, service
    from tools.analysis import handicap_capture

    connect, _ = db
    with connect() as conn:
        conn.execute("SET search_path=football_notify,pg_catalog")
        now = conn.execute("SELECT clock_timestamp() AS t").fetchone()["t"]
        row, event = sample(now=now)
        for observed_event in (event | {"gameId": None}, event):
            fixtures, rejected = public_data._event_fixtures(
                {event["id"]: observed_event}, {event["id"]}, now, now + timedelta(hours=2), {}
            )
            assert not rejected
            registered = service.replace_fixture(conn, fixtures[0], row["kickoff"], now)
        key = registered["id"]
        source = registered["info"]["id"]
        assert key != source and registered["revision"] == 1
        market._save(conn, market.PREFIX + f"current/{key}/1", {"scope": "reference", "forecast": {"basis": "unavailable"}})
        def read(ids):
            assert ids == [event["id"]]
            return json.dumps([event]).encode(), now

        assert market.collect(conn, now, fetch=read)["counts"] == {"recorded": 1}
        packet = market._cache(conn, market.PREFIX + f"market/{key}/1")
        proof, = fixture_predictions._rows(conn, now, 2, 0)
        assert proof["registered_source_id"] == source and packet["fixture_id"] == key
        assert len(packet["probabilities"]) == 3 and market.valid_reference(packet, proof, now)
        assert not market.valid_reference(packet, dict(proof, registered_source_id=None), now)
        with pytest.raises(ValueError, match="identity_or_time"):
            market.parse_fixture_reference(proof, dict(event, gameId=999), now, packet["sha256"])

        monkeypatch.setitem(sys.modules, "football_store", SimpleNamespace(
            connect=lambda *, read_only: nullcontext(conn), db_now=lambda _: now))
        exported = handicap_capture.read_fixtures({key})[key]
        assert exported["registered_fixture_id"] == key and exported["fixture"] == registered["info"]
        conn.execute("UPDATE fixture SET info=info || %s WHERE id=%s", (market.jsonb({"id": "unregistered"}), key))
        with pytest.raises(ValueError, match="fixture revision disagree"):
            handicap_capture.read_fixtures({key})
