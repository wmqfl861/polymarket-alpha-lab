"""Registered existing sports database helper functions."""
from __future__ import annotations
import re
from ..sports_paper_portfolio_store import LOCK_NAMESPACE, db_now, require_relations, timestamp
from datetime import timedelta


HEX64 = re.compile(r"[0-9a-f]{64}\Z")


REASON = re.compile(r"[a-z][a-z0-9_]{0,79}\Z")


FIXTURE_FRESHNESS = timedelta(minutes=35)


def is_hex(value, pattern=HEX64):
    return isinstance(value, str) and pattern.fullmatch(value) is not None


def safe_reason(value, default):
    return value if isinstance(value, str) and REASON.fullmatch(value) else default
