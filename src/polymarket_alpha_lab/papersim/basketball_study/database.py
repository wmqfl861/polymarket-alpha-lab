"""Use the existing sports database and its shared queue lock for the daily study."""

from ..sports_paper_portfolio_store import LOCK_NAMESPACE, StoreError, db_now, require_relations
from ..store_psycopg import connect_sports_paper_peer as connect

QUEUE_LOCK = 1


def lock_queue(connection):
    connection.execute("SELECT pg_advisory_xact_lock(%s, %s)", (LOCK_NAMESPACE, QUEUE_LOCK))
