"""Football evidence collection from the registered football_learning source."""
from __future__ import annotations

from . import database as store
from ..basketball_study.cache import save_cache
from ..store_psycopg import connect_sports_paper_peer as connect


def evidence(connection):
    from .collect import collect

    summary = collect(connection, control_connect=connect)
    save_cache(connection, "football_learning/evidence", {"observed_at": store.db_now(connection).isoformat(), **summary})
    return summary
