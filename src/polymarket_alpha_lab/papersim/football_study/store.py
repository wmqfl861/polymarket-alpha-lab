"""Registered football study routines from football_store."""

from __future__ import annotations
import hashlib
import json
from ..sports_paper_portfolio_store import jsonb as Jsonb
from ..basketball_study.database import lock_queue
from ..football_admission.service import source_cache
from ..sports_paper_portfolio_store import LOCK_NAMESPACE, StoreError, db_now, require_relations


PREGAME_STAGES = ("advance", "t90", "t30", "safety")


def digest(value):
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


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
