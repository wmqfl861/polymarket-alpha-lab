"""Daily basketball research routines from the registered football_feed source."""
from __future__ import annotations
from contextvars import ContextVar
from datetime import UTC, datetime, timedelta
from decimal import Decimal
import hashlib
import json
import math
import re
import time
from . import book_archive as paper_book_archive
from polymarket_alpha_lab.papersim.adapters import polymarket as pm

response_observer = ContextVar("basketball_public_response_observer", default=None)

_SLUG = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*")
_TEAM_TITLE = re.compile(r"\s+vs?\.?\s+", re.I)


def stamp(value, *, naive_utc=False):
    if not isinstance(value, str) or len(value) < 16:
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None
    if parsed.utcoffset() is None:
        return parsed.replace(tzinfo=UTC) if naive_utc else None
    return parsed.astimezone(UTC)


def utc_iso(value):
    return value.astimezone(UTC).isoformat().replace("+00:00", "Z")


def document_digest(value):
    raw = json.dumps(value, sort_keys=True, allow_nan=False, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(raw.encode()).hexdigest()


def record(value):
    return value if isinstance(value, dict) else {}


def rows(value):
    return [item for item in value if isinstance(item, dict)] if isinstance(value, list) else []


def numeric_id(value):
    if type(value) not in (int, str):
        return None
    return str(value) if re.fullmatch(r"[0-9]{1,78}", str(value)) else None


def number(value):
    if type(value) not in (int, float, str, Decimal):
        return None
    try:
        val = float(value)
    except (ValueError, OverflowError):
        return None
    return val if math.isfinite(val) else None


def clean_label(value, limit=90):
    if not isinstance(value, str):
        return ""
    return " ".join(part for part in value.split() if part.isprintable())[:limit].strip()


def _clock(start):
    from_tick = time.monotonic()
    return lambda: start + timedelta(seconds=time.monotonic() - from_tick)


def public_budget(deadline, requests=1, limit=4 * 1024**2, total=None):
    return pm.FetchBudget(max_requests=requests, max_response_bytes=limit,
                          max_total_response_bytes=total or limit,
                          deadline_monotonic=deadline, request_timeout_seconds=7)


def _public(url, budget, clock, opener=None):
    observe = response_observer.get()
    requested = clock() if observe is not None else None
    raw, fetched = pm._fetch_bytes(url, opener=opener or pm.BoundedPublicOpener(), budget=budget, now_utc=clock)
    if observe is not None:
        observe(url, raw, requested, fetched)
    if url == pm.CLOB_BASE_URL + "/books" or url.startswith(pm.CLOB_BOOK_URL + "?"):
        return paper_book_archive.retain(raw, fetched, pm._decode_json), fetched
    return pm._decode_json(raw), fetched


def _gamma_state(event):
    if event.get("cancelled") is True or event.get("canceled") is True:
        return "cancelled"
    if event.get("postponed") is True:
        return "postponed"
    if event.get("live") is True or event.get("ended") is True:
        return "started"
    return "scheduled"


def _contract_pairs(market):
    outcomes = pm._maybe_json_list(market.get("outcomes"))
    tokens = pm._maybe_json_list(market.get("clobTokenIds"))
    if (outcomes is None or tokens is None or len(outcomes) != 2 or len(tokens) != 2
            or not all(isinstance(item, str) for item in outcomes + tokens)
            or outcomes[0] == outcomes[1] or tokens[0] == tokens[1]
            or not all(numeric_id(item) for item in tokens)):
        raise ValueError("invalid binary outcomes")
    return tuple(zip(outcomes, tokens))


def _open_market(market):
    return (market.get("active") is True and market.get("closed") is False
            and market.get("archived") is not True and market.get("acceptingOrders") is True
            and market.get("enableOrderBook") is True and _gamma_state(market) == "scheduled")
