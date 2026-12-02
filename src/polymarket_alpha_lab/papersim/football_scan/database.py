"""Football scan and queue from the registered football_store source."""
from __future__ import annotations

from ..sports_paper_portfolio_store import LOCK_NAMESPACE, StoreError, db_now, jsonb as Jsonb, timestamp
import hashlib
import json


QUEUE_LOCK = 1
SCAN_LOCK = 2
CALENDAR_SCOPE = "football-scan/seven-leagues"
PREGAME_STAGES = ("advance", "t90", "t30", "safety")


def digest(value):
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def lock_queue(connection):
    connection.execute("SELECT pg_advisory_xact_lock(%s, %s)", (LOCK_NAMESPACE, QUEUE_LOCK))


def lock_scan(connection):
    return connection.execute(
        "SELECT pg_try_advisory_lock(%s, %s) AS granted", (LOCK_NAMESPACE, SCAN_LOCK)
    ).fetchone()["granted"]


def binding(connection):
    # Only the scan activation status is needed; the binding value stays inside PostgreSQL.
    ready = connection.execute(
        "SELECT EXISTS (SELECT 1 FROM binding WHERE singleton AND target_digest ~ '^[0-9a-f]{64}$') AS ready"
    ).fetchone()["ready"]
    if not ready:
        raise StoreError("notification_owner_binding_uninitialized")


class CalendarEvents:
    """Immutable calendar pause and recovery documents in the football scan database."""

    def __init__(self, connection):
        self.connection = connection

    def latest(self, key: str) -> dict | None:
        row = self.connection.execute(
            "SELECT payload FROM football_notify.source_cache WHERE cache_key = %s",
            (f"{CALENDAR_SCOPE}/{key}",),
        ).fetchone()
        return row["payload"] if row else None

    def save(self, key: str, document: dict) -> dict:
        if not isinstance(document, dict):
            raise ValueError("football_calendar_event_invalid")
        # A refusal must survive a later failure in the fixture/queue transaction.
        if self.connection.info.transaction_status.name != "IDLE":
            raise StoreError("football_calendar_event_requires_idle_connection")
        with self.connection.transaction():
            self.connection.execute("SET TRANSACTION ISOLATION LEVEL READ COMMITTED")
            self.connection.execute(
                """INSERT INTO football_notify.source_cache (cache_key, payload) VALUES (%s, %s)
                   ON CONFLICT (cache_key) DO NOTHING""",
                (f"{CALENDAR_SCOPE}/{key}", Jsonb(document)),
            )
            # A concurrent first writer can win the insert. Read its committed document.
            stored = self.latest(key)
            if stored is None:
                raise StoreError("football_calendar_event_missing")
            return stored


def source_cache(connection):
    row = connection.execute("SELECT payload FROM source_cache WHERE cache_key = 'feed/1'").fetchone()
    return row["payload"] if row else None


def save_source_cache(connection, cache):
    if not isinstance(cache, dict):
        return
    try:
        encoded = json.dumps(cache, ensure_ascii=False, allow_nan=False).encode("utf-8")
    except (TypeError, ValueError):
        return
    if len(encoded) > 2_000_000 or b"\\u0000" in encoded:
        return
    connection.execute(
        """
        INSERT INTO source_cache (cache_key, payload) VALUES ('feed/1', %s)
        ON CONFLICT (cache_key) DO UPDATE SET payload = excluded.payload
        WHERE source_cache.payload IS DISTINCT FROM excluded.payload
        """,
        (Jsonb(cache),),
    )


def save_scan_state(connection, started, finished, result, summary):
    connection.execute(
        """
        INSERT INTO scan_state (started_at, finished_at, result, summary, last_success_at, last_complete_at)
        VALUES (%s, %s, %s, %s, %s, %s)
        ON CONFLICT (singleton) DO UPDATE SET
          started_at = excluded.started_at, finished_at = excluded.finished_at,
          result = excluded.result, summary = excluded.summary,
          last_success_at = coalesce(excluded.last_success_at, scan_state.last_success_at),
          last_complete_at = coalesce(excluded.last_complete_at, scan_state.last_complete_at)
        """,
        (started, finished, result, Jsonb(summary), finished if result != "failed" else None,
         finished if result == "complete" else None),
    )


def add_job(connection, stage, starts, deadline, *, fixture=None, day=None, detail=None, legacy_window=False):
    if stage not in PREGAME_STAGES or starts >= deadline:
        return
    fixture_key, revision = (fixture["id"], fixture["revision"]) if fixture else (None, None)
    key = digest(json.dumps([fixture_key, revision, stage, str(day) if day else None]))
    connection.execute(
        """
        INSERT INTO job (key, fixture_key, revision, stage, local_day, starts_at, deadline, next_try, state, detail)
        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, 'pending', %s)
        ON CONFLICT (key) DO UPDATE SET
          deadline = excluded.deadline,
          state = CASE WHEN job.state = 'suppressed' THEN 'pending' ELSE job.state END,
          next_try = CASE WHEN job.state = 'suppressed' THEN excluded.next_try ELSE job.next_try END,
          reason = CASE WHEN job.state = 'suppressed' THEN NULL ELSE job.reason END
        WHERE (job.stage = 'advance' AND job.state IN ('pending', 'leased') AND job.deadline > excluded.deadline)
            OR (%s AND ((job.state = 'suppressed' AND job.reason = 'owned_by_fixed_nov22_timer')
                OR (job.state IN ('pending', 'leased') AND job.deadline <> excluded.deadline)))
        """,
        (key, fixture_key, revision, stage, day, starts, deadline, starts, Jsonb(detail or {}), legacy_window),
    )
