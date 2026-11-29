"""Daily basketball research routines from the registered sports_runtime source."""
from __future__ import annotations
from contextlib import contextmanager
from datetime import timedelta
from ..sports_paper_portfolio_store import jsonb as Jsonb
from . import database as store
from .cache import BEIJING, cached, save_cache

CACHE = "basketball/1"
LATEST_STUDY = "basketball/study"
PUBLIC_LOCK = 20


@contextmanager
def task_lock(connection, number):
    keys = (store.LOCK_NAMESPACE, number)
    held = connection.execute("SELECT pg_try_advisory_lock(%s,%s) AS held", keys).fetchone()["held"]
    try:
        yield held
    finally:
        if held:
            connection.execute("SELECT pg_advisory_unlock(%s,%s)", keys)


def study(connection):
    from . import research as basketball

    with task_lock(connection, PUBLIC_LOCK) as held:
        if not held:
            return {"state": "public_update_running"}
        store.require_relations(
            connection,
            tables=("basketball_daily_study",),
        )
        start = store.db_now(connection)
        previous = cached(connection, CACHE)
        try:
            report, cache = basketball.refresh_research(start, source_cache=previous)
        except Exception as exc:
            save_cache(connection, LATEST_STUDY, {"state": "failed", "observed_at": store.db_now(connection).isoformat(),
                                                  "error": type(exc).__name__})
            raise
        if not isinstance(report, dict) or not report or not isinstance(cache, dict):
            raise ValueError("basketball_study_missing")
        now = store.db_now(connection)
        day = (start.astimezone(BEIJING) - timedelta(hours=6)).date()
        result = {"state": "complete", "observed_at": now.isoformat(), "study_day": str(day)}
        result["research_status"] = report.get("status")
        nba = report.get("nba") or {}
        result["nba"] = {key: nba[key] for key in ("eligible_games", "required_games", "completed_games",
                                                    "retest_ready", "last_completed_date_et") if key in nba}
        result["approved_families"] = report.get("approved_families", [])
        if ratings := report.get("nba_ratings"):
            result["nba_ratings"] = {key: ratings[key] for key in ("model_version", "model_status", "eligible_games")
                                     if key in ratings}
        with connection.transaction():
            store.lock_queue(connection)
            connection.execute("""
                INSERT INTO basketball_daily_study(study_day,observed_at,report) VALUES (%s,%s,%s)
                ON CONFLICT (study_day) DO UPDATE SET observed_at=excluded.observed_at,report=excluded.report
                WHERE basketball_daily_study.report IS DISTINCT FROM excluded.report
                """, (day, now, Jsonb(report)))
            save_cache(connection, CACHE, previous | cache | {"research_report": report})
            save_cache(connection, LATEST_STUDY, result)
        return result
