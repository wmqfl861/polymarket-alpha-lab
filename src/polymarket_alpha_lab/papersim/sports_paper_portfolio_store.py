"""Sports paper ledger database primitives operating on the caller’s existing connection."""

from datetime import UTC, datetime


LOCK_NAMESPACE = 1957521795


def jsonb(value):
    # psycopg is a project extra. Only database writes need its JSON adapter.
    from psycopg.types.json import Jsonb

    return Jsonb(value)



def require_account_key(value):
    if not isinstance(value, str) or not value.strip():
        raise ValueError("paper_account_key_required")


class StoreError(Exception):
    """A fixed diagnostic suitable for the service journal."""


def db_now(connection):
    return connection.execute("SELECT clock_timestamp() AS at").fetchone()["at"]


def timestamp(value):
    if isinstance(value, str):
        value = datetime.fromisoformat(value)
    if not isinstance(value, datetime) or value.utcoffset() is None:
        raise ValueError("expected a timestamp with an offset")
    return value.astimezone(UTC)


def require_relations(connection, *, tables=(), views=(), indexes=()):
    """Require this operation's registered objects in the business schema."""
    expected = {name: kind for kind, names in (("r", tables), ("v", views), ("i", indexes)) for name in names}
    rows = connection.execute(
        """
        SELECT c.relname::text AS name, c.relkind::text AS kind
        FROM pg_catalog.pg_class c
        JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace
        WHERE n.nspname = 'football_notify' AND c.relname::text = ANY(%s::text[])
        """, (list(expected),),
    ).fetchall()
    if {row["name"]: row["kind"] for row in rows} != expected:
        raise StoreError("runtime_schema_migration_required")
