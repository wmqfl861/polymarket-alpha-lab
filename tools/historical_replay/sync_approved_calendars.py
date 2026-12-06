"""Refresh the private football calendar receipts from the ordinary shared-history reader."""

from collections import Counter
from contextlib import closing
from datetime import UTC, datetime, timedelta
from hashlib import sha256
import json
from pathlib import Path
import sys

from polymarket_alpha_lab.papersim.fixture_predictions import _digest, _iso, _time
from polymarket_alpha_lab.papersim import approved_domestic_model
from polymarket_alpha_lab.papersim.sports_paper_portfolio_store import jsonb
from polymarket_alpha_lab.papersim.store_psycopg import connect_sports_paper_peer
from tools.historical_replay import approved_calendar_evidence as evidence
from tools.historical_replay import calendar_ready, calendar_snapshot as snapshots, openfootball_calendar_check, openligadb_followups
from tools.historical_replay import openligadb_model_inputs
from tools.historical_replay.shared_history_reader import HistoryReader


PREFIX = snapshots.PREFIX
SYNC_KEY = PREFIX + "sync"
REBIND = ("id", "revision", "league", "home", "away", "kickoff")


def fixtures_at(connection, now):
    rows = connection.execute("""
        SELECT id, revision, kickoff, info->>'league' AS league, info->>'home' AS home, info->>'away' AS away
          FROM football_notify.fixture
         WHERE fixture_state='scheduled' AND first_seen<=%s AND last_seen<=%s AND kickoff>%s AND kickoff<=%s
           AND coalesce(info->>'sport','football')='football' AND info->>'league'=ANY(%s)
         ORDER BY id
        """, (now, now, now, now + timedelta(hours=72), sorted(snapshots.CALENDAR_LEAGUES))).fetchall()
    return [{**r, "kickoff": _iso(r["kickoff"])} for r in rows if r["home"] and r["away"] and r["home"] != r["away"]]


class ListedReader(HistoryReader):
    def __init__(self, as_of):
        super().__init__()
        self.as_of = as_of
        self.catalog = super().request("list", as_of=as_of)

    def request(self, operation, **fields):
        if operation == "list" and fields == {"as_of": self.as_of}:
            return self.catalog
        return super().request(operation, **fields)


def _lookup(connection, key):
    row = connection.execute("SELECT payload FROM football_notify.source_cache WHERE cache_key=%s", (key,)).fetchone()
    return row["payload"] if row else None


def _pointer(connection, key, document):
    connection.execute("""
        INSERT INTO football_notify.source_cache(cache_key,payload) VALUES(%s,%s)
        ON CONFLICT(cache_key) DO UPDATE SET payload=excluded.payload
        WHERE football_notify.source_cache.payload IS DISTINCT FROM excluded.payload
        """, (key, jsonb(document)))


def publish(connection, fixture, document, *, prefix=PREFIX, validate=snapshots.bound_snapshot):
    """Run under the sync lock in the operator's transaction; keep every superseded receipt."""
    if validate(document, fixture, document["evaluated_at"]) is None:
        raise ValueError("approved_calendar_fixture_binding_invalid")
    current = connection.execute("""
        SELECT revision, kickoff, fixture_state, info->>'league' AS league, info->>'home' AS home,
               info->>'away' AS away FROM football_notify.fixture WHERE id=%s FOR SHARE
        """, (fixture["id"],)).fetchone()
    if (not current or current["fixture_state"] != "scheduled" or _time(fixture["kickoff"]) != current["kickoff"]
            or any(fixture[k] != current[k] for k in ("revision", "league", "home", "away"))):
        return "fixture_changed"
    tip = f"{prefix}fixture/{fixture['id']}/{fixture['revision']}"
    previous = _lookup(connection, tip)
    if previous:
        if _time(previous["evaluated_at"]) > _time(document["evaluated_at"]):
            return "newer_already_stored"
        if all(previous.get(k) == v for k, v in document.items() if k not in ("evaluated_at", "sha256")):
            if (_digest({k: v for k, v in previous.items() if k != "sha256"}) != previous.get("sha256")
                    or _lookup(connection, prefix + "receipt/" + previous["sha256"]) != previous):
                raise ValueError("approved_calendar_existing_receipt_mismatch")
            return "same_receipt"
    immutable = prefix + "receipt/" + document["sha256"]
    connection.execute("""INSERT INTO football_notify.source_cache(cache_key,payload) VALUES(%s,%s)
                          ON CONFLICT(cache_key) DO NOTHING""", (immutable, jsonb(document)))
    if _lookup(connection, immutable) != document:
        raise ValueError("approved_calendar_immutable_receipt_mismatch")
    _pointer(connection, tip, document)
    return "stored"


def document_for(fixture, observation, now):
    if (observation["registered_fixture"] != fixture["id"] or
            any(fixture[k] != observation[k] for k in ("league", "home", "away")) or
            _time(fixture["kickoff"]) != _time(observation["kickoff_beijing"])):
        raise ValueError("approved_calendar_evaluator_returned_different_fixture")
    expected = set(snapshots.calendar_sources(fixture["league"]))
    if (fixture["league"] not in snapshots.CALENDAR_LEAGUES or set(observation["sources"]) != expected
            or not expected and observation.get("reason") != snapshots.NO_SOURCE):
        raise ValueError("approved_calendar_evaluator_returned_different_sources")
    sources = {}
    for name, row in observation["sources"].items():
        checked = snapshots._at_read(name, row, now, now, _time(fixture["kickoff"]), league=fixture["league"])
        sources[name] = {k: v for k, v in checked.items() if k != "age_seconds"}
    item = {k: fixture[k] for k in REBIND if k != "id"}
    item.update(fixture_id=fixture["id"], evaluated_at=_iso(now), source_policy=snapshots.SOURCE_POLICY, sources=sources)
    if not expected:
        item["reason"] = snapshots.NO_SOURCE
    return {**item, "sha256": _digest(item)}


def synchronize(connection, now, *, reader_factory=ListedReader):
    with connection.transaction():
        locked = connection.execute("SELECT pg_try_advisory_xact_lock(hashtext(%s)) AS acquired",
                                    (SYNC_KEY,)).fetchone()["acquired"]
        if not locked:
            return {"state": "already_running"}
        fixtures = fixtures_at(connection, now)
        if not fixtures:
            return {"state": "no_scheduled_fixtures", "scheduled": 0}
        as_of = _iso(now)
        reader = reader_factory(as_of)
        catalog = sorted((r["dataset_id"], r["version"], r["manifest_sha256"], r["batch_id"], r["published_at"])
                         for r in reader.catalog["entries"])
        version = [sha256(Path(m.__file__).read_bytes()).hexdigest()
                   for m in (snapshots, evidence, openfootball_calendar_check, openligadb_followups, calendar_ready,
                             openligadb_model_inputs, approved_domestic_model)]
        key = _digest([catalog, fixtures, version])
        last = _lookup(connection, SYNC_KEY) or {}
        recheck = _time(last.get("model_input_recheck_until"))
        if key == last.get("input_sha256") and last.get("complete") and not (recheck and now <= recheck):
            return {"state": "same_publications_and_fixtures", "scheduled": len(fixtures), "input_sha256": key}
        request = [{"registered_fixture": f["id"], "league": f["league"], "home": f["home"], "away": f["away"],
                    "kickoff_beijing": f["kickoff"]} for f in fixtures]
        reply = evidence.calendar_evidence(request, as_of, reader=reader)
        observations = {f["registered_fixture"]: f for f in reply["fixtures"]}
        if (_time(reply["as_of_utc"]) != now or len(reply["fixtures"]) != len(fixtures)
                or set(observations) != {f["id"] for f in fixtures}):
            raise ValueError("approved_calendar_incomplete_fixture_response")
        writes, states = Counter(), Counter()
        saved_calendars = {}
        retry = False
        for fixture in fixtures:
            doc = document_for(fixture, observations[fixture["id"]], now)
            action = publish(connection, fixture, doc)
            writes[action] += 1
            if fixture["league"] in openligadb_model_inputs.LEAGUES and action in {"stored", "same_receipt"}:
                saved_calendars[fixture["id"]] = (doc if action == "stored" else
                    _lookup(connection, f"{PREFIX}fixture/{fixture['id']}/{fixture['revision']}"))
            if not doc["sources"]:
                states[doc["reason"]] += 1
            for name, value in doc["sources"].items():
                states[f"{name}/{value['state']}"] += 1
                retry |= bool({"invalid_pinned_calendar", "invalid_source_assessment", "no_pinned_publication_at_cutoff"}
                              .intersection(value["reasons"]))
        model_fixtures = [f for f in fixtures if f["id"] in saved_calendars]
        decisions, until = openligadb_model_inputs.evaluate(connection, model_fixtures, saved_calendars, reader, now)
        model_states = Counter()
        for fixture in model_fixtures:
            if fixture["id"] not in decisions:
                continue
            result, reason = decisions[fixture["id"]]
            if result is not None:
                status = publish(connection, fixture, result, prefix=approved_domestic_model.PREFIX,
                                 validate=approved_domestic_model.bound_model)
            else:
                status = reason
                tip = f"{approved_domestic_model.PREFIX}fixture/{fixture['id']}/{fixture['revision']}"
                previous = _lookup(connection, tip)
                if previous and previous.get("input_sha256") and _time(previous["evaluated_at"]) <= now:
                    _pointer(connection, tip, {"fixture_id":fixture["id"], "revision":fixture["revision"], "reason":reason,
                                              "evaluated_at":as_of, "supersedes":previous["sha256"]})
            model_states[status] += 1
        summary = {"state": "evaluated", "evaluated_at": as_of, "scheduled": len(fixtures), "input_sha256": key,
                   "writes": dict(writes), "source_states": dict(states),
                   "model_inputs": dict(model_states), "model_input_recheck_until": _iso(until) if until else None,
                   "complete": not retry and not writes["fixture_changed"]}
        _pointer(connection, SYNC_KEY, summary)
        return summary


def main():
    try:
        with closing(connect_sports_paper_peer()) as database:
            result = synchronize(database, datetime.now(UTC))
    except Exception as exc:
        print(json.dumps({"approved_calendar_sync": {"state": "unavailable", "error_type": type(exc).__name__}}))
        return 1
    print(json.dumps({"approved_calendar_sync": result}, sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())
