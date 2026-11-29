"""Football evidence collection from the registered football_store source."""
from __future__ import annotations

from ..sports_paper_portfolio_store import LOCK_NAMESPACE, db_now, require_relations
from datetime import timedelta
import re


HEX64 = re.compile(r"[0-9a-f]{64}\Z")
FIXTURE_FRESHNESS = timedelta(minutes=35)


def is_hex(value, pattern=HEX64):
    return isinstance(value, str) and pattern.fullmatch(value) is not None
