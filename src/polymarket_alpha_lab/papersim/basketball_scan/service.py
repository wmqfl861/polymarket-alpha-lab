"""Registered basketball scan routines from sports_runtime."""
from __future__ import annotations
from ..football_scan import service as daily
from ..basketball_study import database as store
from ..basketball_study.daily import CACHE, PUBLIC_LOCK, task_lock
from ..sports_settlement.service import college_scan
from ..basketball_study.cache import cached, save_cache
from collections import Counter
from datetime import timedelta


LATEST_SCAN = "basketball/scan"


def scan(connection):
    from . import league_feed as basketball
    from . import forward as basketball_forward
    with task_lock(connection, PUBLIC_LOCK) as held:
        if not held:
            return {"state": "public_update_running"}
        start = store.db_now(connection)
        end = start + timedelta(hours=daily.SCAN_HOURS)
        previous = cached(connection, CACHE)
        try:
            managed = basketball_forward.active_scopes(connection, now=start)
            fixtures, stats = basketball.discover(start, hours=daily.SCAN_HOURS, source_cache=previous,
                                                 managed_scopes=managed)
        except Exception as exc:
            save_cache(connection, LATEST_SCAN, {
                "state": "failed", "observed_at": store.db_now(connection).isoformat(),
                "last_complete_at": cached(connection, LATEST_SCAN).get("last_complete_at"),
                "window_start": start.isoformat(), "window_end": end.isoformat(), "error": type(exc).__name__,
            })
            raise
        observations, rejected = daily.validated_observations(fixtures, start, end)
        if any(info.get("sport") != "basketball" for info, _ in observations):
            raise ValueError("basketball_fixture_namespace_mismatch")
        summary = daily.scan_summary(stats, observations, rejected, modeled_leagues=basketball.RESEARCH_LEAGUES,
                                     model_keys=("model", "nba_ratings_model"))
        partial = summary["partial"]
        now = store.db_now(connection)
        # last_complete_at is the existing timestamp for a complete market listing.
        report = {"state": summary["state"], "acquisition_state": summary["acquisition_state"],
                  "model_state": summary["model_state"], "model_coverage": summary["model_coverage"],
                  "missing_model_reasons": summary["missing_model_reasons"],
                  "observed_at": now.isoformat(),
                  "last_complete_at": cached(connection, LATEST_SCAN).get("last_complete_at") if partial else now.isoformat(),
                  "window_start": start.isoformat(), "window_end": end.isoformat(),
                  "fixtures": len(observations), "leagues": dict(Counter(info["league"] for info, _ in observations)),
                  "modeled": summary["modeled"],
                  "nba_ratings_modeled": stats.get("nba_ratings_modeled", 0),
                  "matched": sum(bool(info.get("basketball_official")) for info, _ in observations),
                  "model_status": dict(Counter(info.get("model_status", "unknown") for info, _ in observations)),
                  "model_partial": summary["model_partial"],
                  "rejected": summary["rejected"], "sources": summary["sources"]}
        with connection.transaction():
            store.lock_queue(connection)
            seen = [daily.replace_fixture(connection, info, kickoff, now)["id"]
                    for info, kickoff in observations if kickoff > now]
            if not partial:
                connection.execute("""
                    UPDATE fixture SET missing_scans=least(2,missing_scans+1)
                    WHERE info->>'sport'='basketball' AND fixture_state='scheduled' AND last_seen<%s
                      AND kickoff>%s AND kickoff<%s AND NOT(id=ANY(%s))
                    """, (start, now, end, seen))
            if isinstance(stats.get("source_cache"), dict):
                save_cache(connection, CACHE, previous | stats["source_cache"])
            save_cache(connection, LATEST_SCAN, report)
    report["college_research"] = college_scan(connection)
    return report
