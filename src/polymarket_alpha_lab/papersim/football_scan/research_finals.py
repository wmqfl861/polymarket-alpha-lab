"""Collect ESPN research bindings and regulation finals for the two approved football leagues."""

from __future__ import annotations

import json
import re
from collections import Counter
from dataclasses import dataclass
from datetime import datetime, timedelta
from http.client import HTTPException
from time import monotonic
from urllib.error import HTTPError
from urllib.request import Request, build_opener

from ...public_http import PublicBodyError, read_public_body
from ...team_research_agent_types import strict_json
from ..adapters.polymarket import _NoRedirect
from ..euro_soccer_store import source_state
from ..source_pauses import CacheEvents
from ..sports_paper_portfolio_store import db_now, jsonb
from ..store_psycopg import lock_not_available_type
from . import espn_research_evidence as ev

PREFIX = "sports/research-fixture-result/ongoing-v1/"
LEGACY_FINAL = "sports/research-fixture-result/v1/verified/"
SOURCE_PAUSE = PREFIX + "source-pause"
SCOPE = "epl_lal_espn_research_finals"
MAX_BYTES = 4 * 1024**2
MAX_REQUESTS = 6
MAX_CANDIDATES = 24


class SourceRefused(Exception):
    def __init__(self, reason, status):
        super().__init__(reason)
        self.reason, self.status = reason, status


class BadSource(Exception):
    """The source did not provide a usable JSON observation."""


class OutOfBudget(Exception):
    """No further remote operations may start this tick."""


@dataclass
class Observation:
    payload: dict
    raw_sha: str
    receipt_sha: str
    requested: datetime
    received: datetime

    def fields(self, route):
        return {
            route + "_sha256": self.raw_sha,
            route + "_receipt_sha256": self.receipt_sha,
            route + "_observed_at": ev.iso(self.received),
        }


def _url(fixture, event=None):
    slug = ev.LEAGUES[fixture["info"]["league"]][0]
    if event is None:
        return (
            ev.ESPN
            + slug
            + "/scoreboard?dates="
            + ev.moment(fixture["kickoff"]).strftime("%Y%m%d")
            + "&limit=100"
        )
    ev.require(ev.official_id(event), "invalid_event_id")
    return ev.ESPN + slug + "/summary?event=" + event


def fetch_public(url, timeout):
    if not re.fullmatch(
        re.escape(ev.ESPN) + r"(?:eng\.1|esp\.1)/(?:scoreboard\?dates=[0-9]{8}&limit=100|"
        r"summary\?event=[1-9][0-9]{0,15})",
        url,
    ):
        raise ValueError("unregistered_espn_research_request")
    request = Request(
        url,
        headers={
            "Accept": "application/json",
            "Accept-Encoding": "identity",
            "User-Agent": "paper-research-public-reader/1.0",
        },
    )
    try:
        response = build_opener(_NoRedirect()).open(request, timeout=timeout)
    except HTTPError as error:
        with error:
            if error.code in (401, 403, 429):
                raise SourceRefused("http_refused", error.code) from None
            if error.headers.get_content_type() in {"text/html", "application/xhtml+xml"}:
                raise SourceRefused("html_response", error.code) from None
            raise BadSource("http_error") from None
    with response:
        if response.headers.get_content_type() in {"text/html", "application/xhtml+xml"}:
            raise SourceRefused("html_response", response.status)
        if response.geturl() != url or response.status != 200:
            raise BadSource("unexpected_response")
        try:
            raw = read_public_body(response, MAX_BYTES)
        except PublicBodyError as error:
            raise BadSource(str(error)) from None
        if raw.lstrip(b"\xef\xbb\xbf \r\n\t").startswith(b"<"):
            raise SourceRefused("html_response", response.status)
        if response.headers.get_content_type() != "application/json":
            raise BadSource("unexpected_media_type")
        return raw


class Batch:
    """Share date boards and their errors within one tick while charging every actual GET."""

    def __init__(self, conn, fetch, clock, deadline, limit):
        self.conn, self.fetch, self.clock = conn, fetch, clock
        self.deadline, self.limit = deadline, limit
        self.requests = 0
        self.cache = {}

    def observe(self, url):
        if url not in self.cache:
            remaining = self.deadline - monotonic() - 1
            if self.requests >= self.limit or remaining < 0.3:
                raise OutOfBudget
            self.requests += 1
            requested = self.clock()
            try:
                raw = self.fetch(url, min(5, remaining))
                received = self.clock()
                if type(raw) is not bytes or not 0 < len(raw) <= MAX_BYTES or received < requested:
                    raise BadSource("invalid_response_bytes_or_clock")
                if raw.lstrip(b"\xef\xbb\xbf \r\n\t").startswith(b"<"):
                    raise SourceRefused("html_response", 200)
                # Retain a complete response even when its JSON cannot support a score.
                with self.conn.transaction():
                    raw_sha = ev.store_blob(self.conn, raw)
                    receipt = {
                        "url": url,
                        "requested_at": ev.iso(requested),
                        "received_at": ev.iso(received),
                        "bytes": len(raw),
                        "sha256": raw_sha,
                    }
                    receipt_sha = ev.store_blob(self.conn, ev.document_bytes(receipt))
                try:
                    payload = strict_json(raw.decode("utf-8"))
                except (ValueError, RecursionError):
                    raise BadSource("invalid_json") from None
                if not isinstance(payload, dict):
                    raise BadSource("invalid_json")
                self.cache[url] = Observation(payload, raw_sha, receipt_sha, requested, received)
            except (OSError, HTTPException, BadSource) as error:
                self.cache[url] = BadSource(str(error) if isinstance(error, BadSource) else "transport_error")
        result = self.cache[url]
        if isinstance(result, BadSource):
            raise result
        return result


def _id(row):
    return {
        "fixture_id": row["id"],
        "revision": row["revision"],
        "kickoff": ev.iso(row["kickoff"]),
        **{s: row["info"].get(s) for s in ("league", "home", "away")},
    }


def _key(kind, row):
    return PREFIX + kind + "/" + row["id"] + "/" + str(row["revision"])


def _due(conn, now):
    return conn.execute(
        """SELECT f.id, f.revision, f.kickoff, f.fixture_state, f.info, f.first_seen, b.payload AS binding,
                  s.payload AS previous
           FROM football_notify.fixture f
           LEFT JOIN football_notify.source_cache b
             ON b.cache_key=%(p)s || 'binding/' || f.id || '/' || f.revision::text
           LEFT JOIN football_notify.source_cache s
             ON s.cache_key=%(p)s || 'status/' || f.id || '/' || f.revision::text
           WHERE f.info->>'league' IN ('epl','lal') AND coalesce(f.info->>'sport','football')='football'
             AND f.first_seen<=%(now)s AND f.kickoff<%(end)s
             AND (f.kickoff>=%(start)s OR b.cache_key IS NOT NULL)
             AND NOT EXISTS (SELECT 1 FROM football_notify.source_cache z WHERE z.cache_key IN
                  (%(p)s || 'verified/' || f.id || '/' || f.revision::text,
                   %(legacy)s || f.id || '/' || f.revision::text))
             AND (b.payload IS NULL OR f.kickoff <= %(now)s)
             AND coalesce(s.payload->>'reason','')<>'no_pregame_binding'
             AND (CASE WHEN pg_input_is_valid(s.payload->>'next_attempt_at','timestamptz')
                       THEN (s.payload->>'next_attempt_at')::timestamptz ELSE '-infinity'::timestamptz END)<=%(now)s
           ORDER BY (b.payload IS NOT NULL) DESC, (f.kickoff>%(now)s) DESC, f.kickoff, f.id
           LIMIT %(cap)s""",
        {
            "p": PREFIX,
            "legacy": LEGACY_FINAL,
            "now": now,
            "start": now - timedelta(days=3),
            "end": now + timedelta(hours=72),
            "cap": MAX_CANDIDATES,
        },
    ).fetchall()


def _status(conn, row, state, reason, clock, *, at=None, delay=None, evidence=None):
    now = clock()
    status = _id(row) | {
        "state": state,
        "reason": reason,
        "observed_at": ev.iso(at or now),
        "recorded_at": ev.iso(now),
        "research_only": True,
    }
    if evidence:
        status.update(evidence)
    if delay is not None:
        status["next_attempt_at"] = ev.iso(now + delay)
    history = (
        _key("status-history", row) + "/" + status["recorded_at"] + "/" + ev.digest(ev.document_bytes(status))
    )
    ev.save_once(conn, history, status)
    conn.execute(
        """INSERT INTO football_notify.source_cache(cache_key,payload) VALUES(%s,%s)
           ON CONFLICT(cache_key) DO UPDATE SET payload=excluded.payload""",
        (_key("status", row), jsonb(status)),
    )


def _verify_binding(conn, row, binding):
    file_at = ev.moment(binding["recorded_at"])
    ev.require(
        binding["basis"] == "espn_research_binding"
        and row["first_seen"] <= file_at < row["kickoff"]
        and all(binding.get(k) == v for k, v in _id(row).items()),
        "pregame_binding_identity_or_clock",
    )
    payloads, observed_at = [], []
    for route, url in (("scoreboard", _url(row)), ("summary", _url(row, binding["official_event_id"]))):
        raw_sha, receipt_sha = binding[route + "_sha256"], binding[route + "_receipt_sha256"]
        raw = ev.read_wire(ev.saved_value(conn, ev.WIRE_PREFIX + raw_sha), max_bytes=MAX_BYTES)
        receipt_raw = ev.read_wire(ev.saved_value(conn, ev.WIRE_PREFIX + receipt_sha), max_bytes=4096)
        ev.require(ev.digest(receipt_raw) == receipt_sha, "pregame_receipt_digest_mismatch")
        receipt = json.loads(receipt_raw)
        requested, received = ev.moment(receipt["requested_at"]), ev.moment(receipt["received_at"])
        ev.require(
            raw_sha == ev.digest(raw) == receipt["sha256"]
            and receipt["bytes"] == len(raw)
            and receipt["url"] == url
            and row["first_seen"] <= requested <= received <= file_at
            and received == ev.moment(binding[route + "_observed_at"]),
            "pregame_wire_mismatch",
        )
        payloads.append(json.loads(raw))
        observed_at.append(received)
    identity_as_of = min(observed_at)
    inferred = ev.bind_event(row, *payloads, identity_as_of=identity_as_of)
    ev.require(
        all(binding.get(k) == v for k, v in inferred.items())
        and binding.get("registered_team_identity") == inferred.get("registered_team_identity"),
        "stored_pregame_ids_differ",
    )
    return identity_as_of


def _current(conn, row, *, pregame):
    try:
        live = conn.execute(
            """SELECT id,revision,kickoff,fixture_state,info,first_seen FROM football_notify.fixture
               WHERE id=%s FOR SHARE NOWAIT""",
            (row["id"],),
        ).fetchone()
    except lock_not_available_type():
        raise BadSource("fixture_busy") from None
    ev.require(
        live is not None
        and live["revision"] == row["revision"]
        and live["kickoff"] == row["kickoff"]
        and live["first_seen"] == row["first_seen"]
        and live["fixture_state"] in ({"scheduled"} if pregame else {"scheduled", "started"})
        and all(
            live["info"].get(k) == row["info"].get(k)
            for k in (
                "id",
                "kickoff",
                "league",
                "home",
                "away",
                "home_id",
                "away_id",
                "home_alias",
                "away_alias",
                "sport",
            )
        ),
        "fixture_changed_during_collection",
    )


def _process(conn, row, batch, clock, evidence):
    now = clock()
    kickoff, binding = row["kickoff"], row["binding"]
    if not binding and now >= kickoff:
        with conn.transaction():
            _status(conn, row, "no_binding", "no_pregame_binding", clock)
        return "no_binding"
    ev.verify_fixture(row)
    board = batch.observe(_url(row))
    evidence.update(board.fields("scoreboard"))
    identity_as_of = board.received
    if binding:
        with conn.transaction():
            identity_as_of = _verify_binding(conn, row, binding)
    event, comp, _ = ev.board_event(row, board.payload, binding, identity_as_of=identity_as_of)
    state = ev.game_state(event["status"])
    ev.require(state == ev.game_state(comp["status"]), "scoreboard_state_conflict")
    if state not in ({"final"} if binding else {"scheduled"}):
        if state == "final":
            raise ValueError("prematch_already_final")
        with conn.transaction():
            _status(
                conn,
                row,
                state,
                "scoreboard_" + state,
                clock,
                at=board.received,
                delay=timedelta(minutes=30 if state in {"scheduled", "in_progress"} else 360),
                evidence=evidence,
            )
        return state
    summary = batch.observe(_url(row, event["id"]))
    evidence.update(summary.fields("summary"))
    observed = max(board.received, summary.received)
    with conn.transaction():
        _current(conn, row, pregame=binding is None)
        recorded = clock()
        ev.require(observed <= recorded, "observation_clock_in_future")
        if binding is None:
            if not (row["first_seen"] <= min(board.requested, summary.requested) and recorded < kickoff):
                _status(conn, row, "no_binding", "no_pregame_binding", clock)
                return "no_binding"
            identity_as_of = min(board.received, summary.received)
            identity = ev.bind_event(row, board.payload, summary.payload, identity_as_of=identity_as_of)
            # Require one operating event for this provider fixture in this competition/time slot.
            peers = conn.execute(
                """SELECT id,revision,kickoff,info FROM football_notify.fixture
                   WHERE kickoff=%s AND info->>'league'=%s AND coalesce(info->>'sport','football')='football'
                     AND first_seen<=%s AND fixture_state='scheduled'""",
                (kickoff, row["info"]["league"], recorded),
            )
            matching = [
                p["id"] for p in peers if ev.matches_teams(p["info"], comp, identity_as_of=identity_as_of)
            ]
            ev.require(matching == [row["id"]], "ambiguous_operating_fixture")
            value = (
                _id(row)
                | identity
                | evidence
                | {"basis": "espn_research_binding", "recorded_at": ev.iso(recorded)}
            )
            key = _key("binding", row)
            if not ev.save_once(conn, key, value):
                ev.require(ev.saved_value(conn, key) == value, "immutable_binding_conflict")
            _status(
                conn,
                row,
                "scheduled",
                "pregame_bound",
                clock,
                at=observed,
                delay=max(timedelta(), kickoff + timedelta(minutes=100) - recorded),
            )
            return "bound"
        ev.require(kickoff < min(board.requested, summary.requested), "final_requested_before_kickoff")
        verified = ev.verify_observations(
            row, binding, board.payload, summary.payload, identity_as_of=identity_as_of
        )
        result = _id(row) | {
            k: binding[k] for k in ("official_event_id", "home_id", "away_id", "espn_league", "espn_league_id")
        }
        result |= evidence | {
            "basis": "espn_research_final",
            "research_only": True,
            "result_scope": "regulation_90_plus_stoppage",
            "observed_at": ev.iso(observed),
            "recorded_at": ev.iso(recorded),
            "binding_sha256": ev.digest(ev.document_bytes(binding)),
            "home_score": verified["home"],
            "away_score": verified["away"],
        }
        if not ev.save_once(conn, _key("verified", row), result):
            raise ValueError("immutable_final_conflict")
        _status(conn, row, "final", "verified_regulation_full_time", clock, at=observed)
        return "final"


def collect(connection, *, budget_seconds=12, max_requests=MAX_REQUESTS, fetch=fetch_public, clock=None):
    """Run one bounded tick using a dedicated idle notification connection. The caller owns its lifetime."""
    if (
        type(budget_seconds) not in (int, float)
        or not 0 < budget_seconds <= 30
        or type(max_requests) is not int
        or not 2 <= max_requests <= MAX_REQUESTS
        or connection.info.transaction_status.name != "IDLE"
    ):
        raise ValueError("invalid_research_finals_tick")
    if clock is None:

        def clock():
            # Outside an explicit transaction avoid leaving an implicit transaction open.
            with connection.transaction():
                return db_now(connection)

    batch = Batch(connection, fetch, clock, monotonic() + budget_seconds, max_requests)
    report = {
        "state": "idle",
        "requests": 0,
        "considered": 0,
        "bound": 0,
        "finals": 0,
        "outcomes": {},
        "pause": None,
    }
    with connection.transaction():
        lock = connection.execute("SELECT pg_try_advisory_lock(hashtext(%s)) AS acquired", (PREFIX,)).fetchone()
    if not lock["acquired"]:
        return report | {"state": "busy"}
    outcomes = Counter()
    try:
        with connection.transaction():
            events = CacheEvents(connection)
            pause_key, pause, _, _ = source_state(events, SOURCE_PAUSE)
            if pause is not None:
                return report | {"state": "paused", "pause": pause}
            rows = _due(connection, clock())
        for row in rows:
            if monotonic() >= batch.deadline - 0.4:
                outcomes["deferred"] += 1
                break
            report["considered"] += 1
            try:
                evidence = {}
                state = _process(connection, row, batch, clock, evidence)
            except SourceRefused as error:
                with connection.transaction():
                    now = clock()
                    pause = {
                        "scope": SCOPE,
                        "state": "paused",
                        "reason": error.reason,
                        "http_status": error.status,
                        "league": row["info"]["league"],
                        "observed_at": ev.iso(now),
                        "recorded_at": ev.iso(now),
                    }
                    report.update(state="paused", pause=events.save(pause_key, pause))
                with connection.transaction():
                    _status(connection, row, "source_failure", error.reason, clock)
                outcomes["source_failure"] += 1
                break
            except OutOfBudget:
                outcomes["deferred"] += 1
                break
            except KeyError:
                state, reason = "source_failure", "missing_source_fields"
            except BadSource as error:
                state, reason = "source_failure", str(error)
            except LookupError:
                state, reason = (
                    ("conflict", "bound_event_missing")
                    if row["binding"]
                    else ("no_binding", "no_matching_event")
                )
            except (ValueError, TypeError, AttributeError, OverflowError, OSError, EOFError) as error:
                reason = str(error)
                if reason not in {
                    "final_scores_conflict",
                    "final_team_identity_conflict",
                    "pregame_team_id_or_name_mismatch",
                    "fixture_identity_invalid",
                    "ambiguous_operating_fixture",
                    "ambiguous_scoreboard_event",
                    "bound_team_id_mismatch",
                    "scoreboard_state_conflict",
                    "scoreboard_league_mismatch",
                    "summary_league_or_time_mismatch",
                    "fixture_changed_during_collection",
                    "invalid_regulation_format",
                    "pregame_binding_identity_or_clock",
                    "pregame_wire_mismatch",
                    "pregame_receipt_digest_mismatch",
                    "immutable_binding_conflict",
                    "immutable_final_conflict",
                    "team_identity_mismatch",
                    "unrecognized_event_state",
                    "event_or_kickoff_mismatch",
                }:
                    reason = "fixture_or_source_evidence_disagrees"
                state = "conflict"
            else:
                outcomes[state] += 1
                continue
            age = clock() - row["kickoff"]
            delay = timedelta(days=1) if age > timedelta(days=3) else timedelta(minutes=30)
            with connection.transaction():
                _status(connection, row, state, reason, clock, delay=delay, evidence=evidence)
            outcomes[state] += 1
        if report["state"] != "paused" and rows:
            report["state"] = (
                "partial"
                if any(s in outcomes for s in ("deferred", "source_failure", "conflict", "no_binding"))
                else "complete"
            )
        report.update(
            requests=batch.requests, bound=outcomes["bound"], finals=outcomes["final"], outcomes=dict(outcomes)
        )
        return report
    finally:
        with connection.transaction():
            connection.execute("SELECT pg_advisory_unlock(hashtext(%s))", (PREFIX,))
