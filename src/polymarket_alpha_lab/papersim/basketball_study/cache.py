"""Daily basketball research routines from the registered football_learning source."""
from __future__ import annotations
from zoneinfo import ZoneInfo
from ..sports_paper_portfolio_store import jsonb as Jsonb

BEIJING = ZoneInfo("Asia/Shanghai")


def cached(connection, key):
    row = connection.execute("SELECT payload FROM source_cache WHERE cache_key = %s", (key,)).fetchone()
    return row["payload"] if row else {}


def save_cache(connection, key, value):
    connection.execute(
        """INSERT INTO source_cache (cache_key,payload) VALUES (%s,%s)
           ON CONFLICT (cache_key) DO UPDATE SET payload=excluded.payload
           WHERE source_cache.payload IS DISTINCT FROM excluded.payload""", (key, Jsonb(value)))
