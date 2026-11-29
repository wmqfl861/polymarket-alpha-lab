"""Registered football study routines from football_learning."""

from __future__ import annotations
from contextlib import contextmanager
from datetime import timedelta
from ..sports_paper_portfolio_store import jsonb as Jsonb
from . import calendar as daily
from . import store
from ..basketball_study.cache import BEIJING, cached, save_cache


MODEL_LOCK = 12


@contextmanager
def model_lock(connection):
    key = (store.LOCK_NAMESPACE, MODEL_LOCK)
    owned = connection.execute("SELECT pg_try_advisory_lock(%s,%s) AS ok", key).fetchone()["ok"]
    try:
        yield owned
    finally:
        if owned:
            connection.execute("SELECT pg_advisory_unlock(%s,%s)", key)


def publish_research(connection, rows, fixtures, now):
    by_id = {row["info"]["id"]: row for row in rows}
    matched = 0
    with connection.transaction():
        store.lock_queue(connection)
        for info in fixtures:
            research = info.get("research")
            if not research:
                continue
            row = by_id[info["id"]]
            patch = {name: info[name] for name in
                     ("research", "fixture_id", "fotmob_home_id", "fotmob_away_id", "fotmob_league_id")
                     if name in info}
            if len(patch) != 5:
                continue
            if any(row["info"].get(name) not in (None, patch[name]) for name in patch if name != "research"):
                continue
            fixture = connection.execute(
                """UPDATE fixture SET info = info || %s, watch = true
                   WHERE id=%s AND revision=%s AND fixture_state='scheduled'
                     AND kickoff=%s AND kickoff>clock_timestamp() AND missing_scans<2
                   RETURNING *""",
                (Jsonb(patch), row["id"], row["revision"], row["kickoff"])).fetchone()
            if fixture is None:
                continue
            matched += 1
            for stage, opening, cutoff in daily.stage_windows(fixture["kickoff"], True, False):
                if stage in {"t90", "t30"} and cutoff > now:
                    store.add_job(connection, stage, opening, cutoff, fixture=fixture)
    return matched


def domestic_study(connection, day):
    from .domestic import run_daily

    last = connection.execute(
        "SELECT study_day, report FROM football_domestic_study WHERE study_day<=%s ORDER BY study_day DESC LIMIT 1",
        (day,)).fetchone()
    if last and last["study_day"] == day:
        return "already_recorded"
    report = run_daily(store.db_now(connection), store.source_cache(connection),
                       connection=connection, previous=last["report"] if last else None)
    connection.execute(
        """INSERT INTO football_domestic_study (study_day,completed_at,report)
           VALUES (%s,%s,%s) ON CONFLICT (study_day) DO NOTHING""",
        (day, store.db_now(connection), Jsonb(report)))
    return str(day)


def models(connection, *, study=False):
    from . import research as research

    with model_lock(connection) as owned:
        if not owned:
            return {"state": "another_model_update_running"}
        if study:
            from .forward_schema import ensure_schema

            ensure_schema(connection)
            store.require_relations(
                connection,
                tables=("football_learning_study", "football_domestic_study",),
                views=("football_prediction_feedback",),
            )
        now = store.db_now(connection)
        local_day = (now.astimezone(BEIJING) - timedelta(hours=6)).date()
        cache = cached(connection, "research/1")
        rows = connection.execute(
            """SELECT id,revision,kickoff,info FROM fixture WHERE fixture_state='scheduled'
               AND missing_scans<2 AND kickoff>%s AND kickoff<=%s ORDER BY kickoff,id""",
            (now, now + timedelta(hours=daily.SCAN_HOURS))).fetchall()
        fixtures, cache = research.refresh([dict(row["info"]) for row in rows], now, cache)
        with connection.transaction():
            matched = publish_research(connection, rows, fixtures, store.db_now(connection))
            save_cache(connection, "research/1", cache)
        result = {"state": "complete", "scope_fixtures": matched, "fixtures": len(rows)}
        if study:
            existing = connection.execute(
                "SELECT 1 FROM football_learning_study WHERE study_day=%s", (local_day,)).fetchone()
            needs_registry = "model_registry" not in cache.get("research", {})
            if existing is None or needs_registry:
                report, cache = research.optimize(store.db_now(connection), cache, use_network=True,
                                                  force=True, connection=connection)
                if not isinstance(report, dict) or not report:
                    raise ValueError("football_study_report_missing")
                finished = store.db_now(connection)
                with connection.transaction():
                    save_cache(connection, "research/1", cache)
                    connection.execute(
                        """INSERT INTO football_learning_study VALUES (%s,%s,%s,%s)
                           ON CONFLICT (study_day) DO NOTHING""", (local_day, now, finished, Jsonb(report)))
                result["study"] = str(local_day)
                if needs_registry:
                    refreshed, cache = research.refresh(fixtures, store.db_now(connection), cache)
                    with connection.transaction():
                        result["scope_fixtures"] = publish_research(connection, rows, refreshed, store.db_now(connection))
                        save_cache(connection, "research/1", cache)
            else:
                result["study"] = "already_recorded"
            result["domestic_study"] = domestic_study(connection, local_day)
        save_cache(connection, "football_learning/models", {"observed_at": now.isoformat(), **result})
        return result


def preflight(connection):
    """Read the registered football-study inputs and permissions of the current business role."""
    from . import domestic, forward_schema, research

    forward_schema.ensure_schema(connection)
    store.require_relations(connection, tables=('football_learning_study', 'football_domestic_study',
                                                'source_cache', 'fixture', 'job', 'football_admission_state',
                                                'football_admission_study'),
                            views=('football_prediction_feedback',))
    row = connection.execute("""
        SELECT current_setting('transaction_read_only') = 'on' AS read_only,
               bool_and(has_table_privilege(current_user, relation::regclass, privilege)) AS allowed
          FROM (VALUES ('football_notify.football_learning_study','SELECT,INSERT'),
                       ('football_notify.football_domestic_study','SELECT,INSERT'),
                       ('football_notify.source_cache','SELECT,INSERT,UPDATE'),
                       ('football_notify.fixture','SELECT,UPDATE'),
                       ('football_notify.job','SELECT,INSERT,UPDATE'),
                       ('football_notify.football_admission_state','SELECT'),
                       ('football_notify.football_admission_study','SELECT'),
                       ('football_notify.football_prediction_feedback','SELECT'),
                       ('football_notify.football_forward_observation','SELECT'),
                       ('football_notify.football_forward_contract','SELECT'),
                       ('football_notify.football_forward_result','SELECT'),
                       ('football_notify.football_forward_close','SELECT')) required(relation, privileges)
         CROSS JOIN LATERAL unnest(string_to_array(privileges, ',')) AS grant_type(privilege)
    """).fetchone()
    if row != {'read_only': True, 'allowed': True}:
        raise store.StoreError('football_study_preflight_failed')
    for archive_path in research._ARCHIVE_HASHES:
        research._verified_file(archive_path)
    domestic._protocol()
    return {'state': 'ready', 'read_only': True, 'registered_archives_verified': len(research._ARCHIVE_HASHES),
            'domestic_protocol_verified': True, 'write_privileges_verified': True}
