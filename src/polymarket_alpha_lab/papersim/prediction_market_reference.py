"""Full-game research probabilities from one unmodified public Gamma event batch."""

from __future__ import annotations

import base64
import gzip
import io
import re
from collections import Counter
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from time import monotonic
from urllib.error import HTTPError
from urllib.parse import urlencode

from .adapters import polymarket as pm
from .basketball_study import research as basketball
from .basketball_study.public_data import _gamma_state, number, numeric_id, public_budget, rows, stamp, utc_iso
from .football_evidence import public_data as soccer
from .football_admission.inputs import BOOK_AGE
from .sports_paper_portfolio_store import jsonb


PREFIX = "sports/prediction-report/v1/"
CONTROL = PREFIX + "market-collector"
PAUSE = CONTROL + "/pause"
MAX_EVENTS = 8
MAX_BYTES = 4 * 1024**2
QUOTE_AGE = BOOK_AGE


class SourceRefused(Exception):
    def __init__(self, reason, status=None):
        super().__init__(reason)
        self.reason = reason
        self.status = status


class _ObservedOpener:
    """Keep the refusal reason while using the project's unchanged bounded public transport."""

    def __init__(self, opener):
        self.opener = opener
        self.refusal = None

    def open(self, url, *, timeout_seconds):
        try:
            response = self.opener.open(url, timeout_seconds=timeout_seconds)
        except HTTPError as error:
            if error.code in {401, 403, 429}:
                self.refusal = SourceRefused("gamma_http_refusal", error.code)
            raise
        if response.status in {401, 403, 429}:
            self.refusal = SourceRefused("gamma_http_refusal", response.status)
        elif response.headers.get_content_type() in {"text/html", "application/xhtml+xml"}:
            self.refusal = SourceRefused("gamma_html_response", response.status)
        return response


def fetch_events(event_ids, *, opener=None, seconds=4, clock=None):
    if not 0 < len(event_ids) <= MAX_EVENTS or len(set(event_ids)) != len(event_ids):
        raise ValueError("invalid_gamma_event_count")
    if not all(isinstance(item, str) and numeric_id(item) == item for item in event_ids):
        raise ValueError("invalid_gamma_event_id")
    url = pm.GAMMA_EVENTS_URL + "?" + urlencode([("id", item) for item in event_ids] + [("limit", len(event_ids))])
    transport = _ObservedOpener(opener or pm.BoundedPublicOpener())
    try:
        raw, fetched = pm._fetch_bytes(url, opener=transport, budget=public_budget(monotonic() + seconds, limit=MAX_BYTES),
                                       now_utc=clock or (lambda: datetime.now(UTC)))
    except pm._PublicReadError:
        if transport.refusal is not None:
            raise transport.refusal from None
        raise
    if raw.lstrip().startswith(b"<"):
        raise SourceRefused("gamma_html_response", 200)
    return raw, fetched


def _cache(connection, key):
    item = connection.execute(
        "SELECT payload FROM football_notify.source_cache WHERE cache_key=%s", (key,)
    ).fetchone()
    return item["payload"] if item else None


def _save(connection, key, value, *, immutable=False):
    conflict = "DO NOTHING" if immutable else "DO UPDATE SET payload=excluded.payload"
    connection.execute(
        "INSERT INTO football_notify.source_cache(cache_key,payload) VALUES (%s,%s) ON CONFLICT(cache_key) " + conflict,
        (key, jsonb(value)),
    )


def _archive(connection, raw, fetched, requested):
    digest = sha256(raw).hexdigest()
    _save(connection, PREFIX + "market-wire/" + digest, {
        "encoding": "gzip+base64", "byte_length": len(raw), "sha256": digest, "received_at": utc_iso(fetched),
        "requested_event_ids": list(requested), "body": base64.b64encode(gzip.compress(raw, mtime=0)).decode("ascii"),
    }, immutable=True)
    return digest


def _registered_identity(fixture):
    source = fixture["info"].get("id")
    return bool(source) and source in (fixture["id"], fixture.get("registered_source_id"))


def _event_matches(fixture, event, observed):
    info, kickoff = fixture["info"], fixture["kickoff"]
    if (not _registered_identity(fixture) or stamp(info.get("kickoff")) != kickoff or observed >= kickoff
            or numeric_id(info.get("root_event_id")) != numeric_id(event.get("id"))
            or not numeric_id(event.get("id")) or event.get("slug") != info.get("base_slug")
            or not numeric_id(event.get("gameId")) or numeric_id(event["gameId"]) != numeric_id(info.get("game_id"))
            or stamp(event.get("startTime")) != kickoff or event.get("active") is not True
            or event.get("closed") is not False or event.get("archived") is not False or _gamma_state(event) != "scheduled"):
        return False
    teams = rows(event.get("teams"))
    return len(teams) == 2 and all(
        len([t for t in teams if t.get("ordering") == side and numeric_id(t.get("id"))
             and numeric_id(t["id"]) == numeric_id(info.get(side + "_id"))]) == 1 for side in ("home", "away")
    ) and numeric_id(info["home_id"]) != numeric_id(info["away_id"])


def _quote(raw, side, observed):
    bid, ask = number(raw.get("bestBid")), number(raw.get("bestAsk"))
    updated = stamp(raw.get("updatedAt"))
    if (bid is None or ask is None or not 0 < bid <= ask < 1 or updated is None
            or not timedelta(0) <= observed - updated < QUOTE_AGE):
        raise ValueError("market_quote_missing_or_stale")
    return {
        "market_id": numeric_id(raw["id"]), "condition_id": raw["conditionId"], "first_outcome": side,
        "bid": bid, "ask": ask, "quoted_at": utc_iso(updated),
    }


def _soccer_market(fixture, market):
    if market.kind != "match_winner" or not soccer._regulation(market.raw):
        return None
    yes, = (option for option in market.options if option.outcome.casefold() == "yes")
    clauses = [s.strip().casefold().replace("“", '"').replace("”", '"')
               for s in market.raw["description"].splitlines()]
    if yes.side == "draw":
        matched = any(re.fullmatch(r'if the (?:game|match) ends in a (?:draw|tie), this market will resolve to "yes"\.',
                                   s) for s in clauses)
    else:
        subjects = [m[1] for s in clauses if (m := re.fullmatch(r'if (.+) wins, this market will resolve to "yes"\.', s))]
        matched = any(soccer.same_team(name, fixture.get(yes.side)) or soccer.same_team(name, fixture.get(yes.side + "_alias"))
                      for name in subjects)
    return yes.side if matched else None


def parse_fixture_reference(fixture, event, observed_at, raw_sha256):
    """Extract one fixture from one identified response and price only its verified full-game outcomes."""
    if (not isinstance(event, dict) or not isinstance(observed_at, datetime) or observed_at.utcoffset() is None
            or not isinstance(raw_sha256, str) or not re.fullmatch("[0-9a-f]{64}", raw_sha256)
            or not _event_matches(fixture, event, observed_at)):
        raise ValueError("gamma_fixture_identity_or_time_mismatch")
    info, kickoff = fixture["info"], fixture["kickoff"]
    prices, legs = {}, []
    if info.get("sport", "football") == "basketball":
        contracts = [basketball._contract(info, row, event["id"], event["slug"])
                     for row in rows(event.get("markets")) if row.get("sportsMarketType") == "moneyline"]
        eligible = [c for c in contracts if c and c.kind == "match_winner" and c.scope == basketball.EXPLICIT_OT]
        if len(eligible) != 1:
            raise ValueError("complete_overtime_moneyline_unavailable")
        contract = eligible[0]
        first, second = (option.side for option in contract.options)
        quote = _quote(contract.raw, first, observed_at)
        midpoint = (quote["bid"] + quote["ask"]) / 2
        prices.update({first: midpoint, second: 1 - midpoint})
        legs.append(quote)
        scope = "full_game_including_overtime"
    elif info.get("sport", "football") == "football":
        for market in soccer._event_markets(info, event, kickoff):
            side = _soccer_market(info, market)
            if side is None:
                continue
            if side in prices:
                raise ValueError("ambiguous_regulation_moneyline")
            first = market.options[0]
            quote = _quote(market.raw, first.side, observed_at)
            midpoint = (quote["bid"] + quote["ask"]) / 2
            prices[side] = midpoint if first.outcome.casefold() == "yes" else 1 - midpoint
            legs.append(quote)
        if set(prices) != {"home", "draw", "away"}:
            raise ValueError("complete_regulation_moneyline_unavailable")
        scope = "regulation_and_stoppage_time"
    else:
        raise ValueError("unsupported_fixture_sport")
    if len({q["market_id"] for q in legs}) != len(legs) or len({q["condition_id"] for q in legs}) != len(legs):
        raise ValueError("ambiguous_moneyline_contract")
    for leg in legs:
        leg.update(event_id=numeric_id(event["id"]), sha256=raw_sha256)
    oldest = min(stamp(q["quoted_at"]) for q in legs)
    denominator = sum(prices.values())
    return {
        "basis": "market_reference", "probabilities": {k: v / denominator for k, v in prices.items()}, "models": [],
        "reason": "gamma_full_game_bid_ask_midpoints", "observed_at": utc_iso(observed_at),
        "quoted_at": utc_iso(oldest), "valid_until": utc_iso(min(kickoff, oldest + QUOTE_AGE)),
        "fixture_id": fixture["id"], "revision": fixture["revision"], "kickoff": utc_iso(kickoff),
        "event_id": numeric_id(event["id"]), "scope": scope, "raw_midpoints": prices, "normalization_sum": denominator,
        "quotes": legs, "sha256": raw_sha256,
    }


def _wire_bytes(wire, digest):
    if (not isinstance(wire, dict) or wire.get("sha256") != digest or wire.get("encoding") != "gzip+base64"
            or type(wire.get("byte_length")) != int or not 0 < wire["byte_length"] <= MAX_BYTES):
        raise ValueError("invalid_market_wire")
    encoded = wire.get("body")
    if not isinstance(encoded, str) or len(encoded) > 2 * MAX_BYTES:
        raise ValueError("invalid_market_wire")
    with gzip.GzipFile(fileobj=io.BytesIO(base64.b64decode(encoded, validate=True))) as body:
        raw = body.read(MAX_BYTES + 1)
    if len(raw) != wire["byte_length"] or sha256(raw).hexdigest() != digest:
        raise ValueError("market_wire_digest_mismatch")
    return raw


def _events(raw, requested):
    data = pm._decode_json(raw)
    if not isinstance(data, list) or len(data) > len(requested):
        raise ValueError("invalid_gamma_event_batch")
    found = {}
    for event in data:
        event_id = numeric_id(event.get("id")) if isinstance(event, dict) else None
        if event_id not in requested or event_id in found:
            raise ValueError("unrequested_or_duplicate_gamma_event")
        found[event_id] = event
    return found


def valid_reference(packet, row, now):
    """Verify the retained wire identity, fixture, all quote legs, timing and the exact derived distribution."""
    try:
        if not isinstance(packet, dict) or not isinstance(row, dict) or now.utcoffset() is None:
            return False
        digest, info, kickoff = packet["sha256"], row["info"], row["kickoff"]
        if (not isinstance(digest, str) or not re.fullmatch("[0-9a-f]{64}", digest)
                or not _registered_identity(row) or packet["basis"] != "market_reference" or packet["models"] != []
                or packet["reason"] != "gamma_full_game_bid_ask_midpoints" or packet["fixture_id"] != row["id"]
                or type(packet["revision"]) != int or packet["revision"] != row["revision"]
                or stamp(packet["kickoff"]) != kickoff or now >= kickoff or row["fixture_state"] != "scheduled"
                or packet["event_id"] != numeric_id(info["root_event_id"]) or row.get("market_wire_sha256") != digest):
            return False
        observed, oldest, expiry = (stamp(packet[k]) for k in ("observed_at", "quoted_at", "valid_until"))
        if not oldest <= observed <= now < expiry <= min(oldest + BOOK_AGE, kickoff):
            return False
        if (wire := row.get("market_wire")) is not None:
            ev = _events(_wire_bytes(wire, digest), wire["requested_event_ids"])[packet["event_id"]]
            if parse_fixture_reference(row, ev, observed, digest) != packet:
                return False
        legs = packet["quotes"]
        hoops = info.get("sport", "football") == "basketball"
        sides = {"home", "away"} if hoops else {"home", "draw", "away"}
        scope = "full_game_including_overtime" if hoops else "regulation_and_stoppage_time"
        if (not isinstance(legs, list) or len(legs) != (1 if hoops else 3) or packet["scope"] != scope
                or len({q["market_id"] for q in legs}) != len(legs)
                or len({q["condition_id"] for q in legs}) != len(legs)):
            return False
        prices = {}
        for leg in legs:
            at = stamp(leg["quoted_at"])
            if (leg["sha256"] != digest or leg["event_id"] != packet["event_id"]
                    or not numeric_id(leg["market_id"]) or not soccer._CONDITION_ID.fullmatch(leg["condition_id"])
                    or not oldest <= at <= observed):
                return False
            bid, ask = number(leg["bid"]), number(leg["ask"])
            if bid is None or ask is None or not 0 < bid <= ask < 1:
                return False
            mid = (bid + ask) / 2
            first = leg["first_outcome"]
            if hoops:
                if first not in sides:
                    return False
                prices.update({first: mid, ("away" if first == "home" else "home"): 1 - mid})
            else:
                side = first.removesuffix("_no")
                if side not in sides or side in prices:
                    return False
                prices[side] = mid if first == side else 1 - mid
        denominator = sum(prices.values())
        probabilities = packet["probabilities"]
        return (oldest == min(stamp(q["quoted_at"]) for q in legs) and set(prices) == sides
                and prices == packet["raw_midpoints"] and set(probabilities) == sides
                and abs(packet["normalization_sum"] - denominator) <= 1e-12
                and all(abs(probabilities[s] - p / denominator) <= 1e-12 for s, p in prices.items()))
    except (AttributeError, KeyError, ValueError, TypeError, ArithmeticError, OSError, EOFError, pm._PublicReadError):
        return False


def _candidates(db, now, limit):
    return db.execute(
        """
        SELECT f.id,f.revision,f.kickoff,f.fixture_state,f.info,wire.payload AS wire_receipt,
               alias.source_id AS registered_source_id
          FROM football_notify.fixture f
          LEFT JOIN football_notify.fixture_alias alias ON alias.source_id=f.info->>'id' AND alias.fixture_key=f.id
          JOIN football_notify.source_cache s
            ON s.cache_key=%(prefix)s||'current/'||f.id||'/'||f.revision::text
          LEFT JOIN football_notify.source_cache r
            ON r.cache_key=%(prefix)s||'market/'||f.id||'/'||f.revision::text
          LEFT JOIN football_notify.source_cache a
            ON a.cache_key=%(prefix)s||'market-attempt/'||f.id||'/'||f.revision::text
          LEFT JOIN football_notify.source_cache wire
            ON wire.cache_key=%(prefix)s||'market-event/'||(f.info->>'root_event_id')
         WHERE f.fixture_state='scheduled' AND f.kickoff > %(now)s AND f.kickoff <= %(horizon)s
           AND s.payload->>'scope'='reference' AND s.payload#>>'{forecast,basis}' IN ('unavailable','market_reference')
           AND f.info->>'root_event_id' ~ '^[0-9]{1,78}$'
           AND coalesce((r.payload->>'valid_until')::timestamptz,'-infinity') <= %(now)s
           AND coalesce((a.payload->>'retry_at')::timestamptz,'-infinity') <= %(now)s
         ORDER BY f.kickoff > %(urgent)s, a.cache_key IS NOT NULL, (a.payload->>'observed_at')::timestamptz NULLS FIRST,
                  f.kickoff,f.id LIMIT %(limit)s
        """, {"prefix": PREFIX, "now": now, "urgent": now + timedelta(minutes=30),
              "horizon": now + timedelta(hours=72), "limit": limit},
    ).fetchall()


def _assess(db, row, event, fetched, digest, now, counts):
    suffix = row["id"] + "/" + str(row["revision"])
    reason = "missing_requested_event"
    if event is not None:
        try:
            packet = parse_fixture_reference(row, event, fetched, digest)
            proof = dict(row, market_wire_sha256=digest)
            if not valid_reference(packet, proof, now):
                raise ValueError("market_reference_expired_or_invalid")
        except (ValueError, TypeError, KeyError) as error:
            reason = str(error) if isinstance(error, ValueError) else "invalid_market_schema"
            if not re.fullmatch(r"[a-z_]{1,70}", reason):
                reason = "invalid_market_schema"
        else:
            saved = db.execute(
                """INSERT INTO football_notify.source_cache AS previous(cache_key,payload)
                     SELECT %s, %s FROM football_notify.fixture
                      WHERE id=%s AND revision=%s AND kickoff=%s AND fixture_state='scheduled'
                        AND clock_timestamp() < %s AND clock_timestamp() < kickoff
                    ON CONFLICT(cache_key) DO UPDATE SET payload=excluded.payload
                      WHERE (previous.payload->>'observed_at')::timestamptz <= (excluded.payload->>'observed_at')::timestamptz""",
                (PREFIX + "market/" + suffix, jsonb(packet), row["id"], row["revision"], row["kickoff"],
                 stamp(packet["valid_until"])),
            ).rowcount
            reason = "recorded" if saved else "fixture_or_quote_expired"
    counts[reason] += 1
    _save(db, PREFIX + "market-attempt/" + suffix, {
        "observed_at": utc_iso(now), "retry_at": utc_iso(now + timedelta(minutes=2)), "reason": reason,
        "event_id": numeric_id(row["info"].get("root_event_id")), "sha256": digest,
    })


def _collect(db, now, limit, fetch):
    from .euro_soccer_store import source_state
    from .source_pauses import CacheEvents

    events = CacheEvents(db)
    pause_key, pause, _, _ = source_state(events, PAUSE)
    if pause:
        return {"state": "paused", **pause}
    fixtures = _candidates(db, now, limit)
    if not fixtures:
        return {"state": "complete", "candidates": 0, "requested_events": 0, "counts": {}}

    cached, outstanding, counts = {}, [], Counter()
    for row in fixtures:
        receipt = row["wire_receipt"] or {}
        at = stamp(receipt.get("observed_at")) if isinstance(receipt, dict) else None
        digest = receipt.get("sha256") if isinstance(receipt, dict) else None
        if (at is not None and timedelta(0) <= now - at < BOOK_AGE and isinstance(digest, str)
                and re.fullmatch("[0-9a-f]{64}", digest)):
            if digest not in cached:
                wire = _cache(db, PREFIX + "market-wire/" + digest)
                try:
                    cached[digest] = _events(_wire_bytes(wire, digest), wire["requested_event_ids"])
                except (ValueError, TypeError, OSError, EOFError, KeyError, pm._PublicReadError):
                    cached[digest] = None
            if cached[digest] is None:
                counts["retained_market_wire_invalid"] += 1
                continue
            event_id = numeric_id(row["info"]["root_event_id"])
            with db.transaction():
                _assess(db, row, cached[digest].get(event_id), at, digest, now, counts)
        else:
            outstanding.append(row)
    requested = list(dict.fromkeys(numeric_id(row["info"]["root_event_id"]) for row in outstanding))
    summary = {"state": "complete", "candidates": len(fixtures), "requested_events": 0, "counts": counts}
    if not requested:
        return summary
    previous = _cache(db, CONTROL) or {}
    if (last := stamp(previous.get("requested_at"))) and now < last + timedelta(seconds=60):
        return {**summary, "state": "request_quota", "awaiting": len(requested)}
    with db.transaction():
        _save(db, CONTROL, {"requested_at": utc_iso(now), "event_ids": requested})
    summary["requested_events"] = len(requested)
    try:
        raw, fetched = fetch(requested)
    except SourceRefused as fault:
        received = db.execute("SELECT clock_timestamp() AS at").fetchone()["at"]
        pause = {"reason": fault.reason, "status": fault.status, "observed_at": utc_iso(received)}
        with db.transaction():
            pause = events.save(pause_key, pause)
        return {**summary, "state": "paused", **pause}
    except pm._PublicReadError as fault:
        return {**summary, "state": "unavailable", "reason": fault.reason_code}
    with db.transaction():
        digest = _archive(db, raw, fetched, requested)
    try:
        events = _events(raw, requested)
    except (ValueError, TypeError, pm._PublicReadError):
        return {**summary, "state": "unavailable", "reason": "invalid_gamma_event_batch", "sha256": digest}
    with db.transaction():
        for event_id in events:
            _save(db, PREFIX + "market-event/" + event_id, {"sha256": digest, "observed_at": utc_iso(fetched)})
        for row in outstanding:
            event_id = numeric_id(row["info"]["root_event_id"])
            _assess(db, row, events.get(event_id), fetched, digest, fetched, counts)
    return {**summary, "sha256": digest}


def collect(connection, now, *, limit=MAX_EVENTS, fetch=fetch_events):
    """Re-use retained bytes first, then read at most one batch under the shared quota and refusal latch."""
    if type(limit) != int or not 1 <= limit <= MAX_EVENTS or not isinstance(now, datetime) or now.utcoffset() is None:
        raise ValueError("invalid_market_reference_window")
    locked = connection.execute("SELECT pg_try_advisory_lock(hashtext(%s)) AS ok", (CONTROL,)).fetchone()["ok"]
    if not locked:
        return {"state": "already_running"}
    try:
        return _collect(connection, now, limit, fetch)
    finally:
        connection.execute("SELECT pg_advisory_unlock(hashtext(%s))", (CONTROL,))
