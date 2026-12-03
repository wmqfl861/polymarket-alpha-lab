"""Inspect or release a specific public collector's retained source refusal."""

import argparse
from contextlib import closing, contextmanager
import json
from pathlib import Path

from . import euro_soccer_store as archive
from .sports_paper_portfolio_store import LOCK_NAMESPACE, jsonb
from .store_psycopg import connect_managed, connect_sports_paper_peer


EVIDENCE_PAUSE = "football_learning/fotmob/source-pause"


class CacheEvents:
    """Immutable, source-qualified documents inside the adopted notification database."""

    def __init__(self, connection):
        self.connection = connection

    def latest(self, key):
        row = self.connection.execute(
            "SELECT payload FROM football_notify.source_cache WHERE cache_key = %s", (key,)
        ).fetchone()
        return row["payload"] if row is not None else None

    def save(self, key, document):
        with self.connection.transaction():
            self.connection.execute(
                """INSERT INTO football_notify.source_cache(cache_key,payload) VALUES (%s,%s)
                   ON CONFLICT (cache_key) DO NOTHING""", (key, jsonb(document))
            )
            stored = self.latest(key)
            if stored is None:
                raise ValueError("source_pause_event_missing")
            return stored


def _peer_scope(source):
    from . import prediction_market_reference
    from .football_evidence.collect import COLLECT_LOCK
    from .football_scan import research_finals

    return {
        "football-evidence": (EVIDENCE_PAUSE, "%s,%s", (LOCK_NAMESPACE, COLLECT_LOCK)),
        "espn-finals": (research_finals.SOURCE_PAUSE, "hashtext(%s)", (research_finals.PREFIX,)),
        "gamma-reference": (prediction_market_reference.PAUSE, "hashtext(%s)", (prediction_market_reference.CONTROL,)),
    }[source]


@contextmanager
def _peer_lock(connection, lock_sql, lock_values):
    with connection.transaction():
        acquired = connection.execute(
            "SELECT pg_try_advisory_lock(" + lock_sql + ") AS held", lock_values,
        ).fetchone()["held"]
    try:
        yield acquired
    finally:
        if acquired:
            with connection.transaction():
                connection.execute("SELECT pg_advisory_unlock(" + lock_sql + ")", lock_values)


def _inspect_or_release(events, key, lock, pause_id, basis):
    if pause_id is None:
        return archive.source_status(events, key)
    with lock as acquired:
        if not acquired:
            return {"state": "busy"}
        recovery = archive.recover_source(events, key, pause_id, basis)
        return {"state": "active", "last_recovery": recovery}


def main(argv=None):
    from .news_iteration import worker_lock
    from .news_iteration_sources import FEEDS, PREFIX, ClubFeedStore

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", choices=("football-evidence", "espn-finals", "gamma-reference", *FEEDS))
    parser.add_argument("--repo-root", type=Path, help="managed research checkout for a club subscription")
    parser.add_argument("--resume", metavar="PAUSE_SHA256")
    parser.add_argument("--basis", help="owner authorization for this exact refusal")
    args = parser.parse_args(argv)
    if (args.resume is None) != (args.basis is None):
        parser.error("--resume and --basis must be supplied together")
    if (args.repo_root is not None) != (args.source in FEEDS):
        parser.error("--repo-root must be supplied for a club subscription only")
    try:
        if args.source in FEEDS:
            with closing(connect_managed(args.repo_root)) as connection:
                connection.read_only = args.resume is None
                result = _inspect_or_release(ClubFeedStore(connection), PREFIX + "source-pauses/" + args.source,
                                             worker_lock(connection), args.resume, args.basis)
        else:
            key, lock_sql, values = _peer_scope(args.source)
            with closing(connect_sports_paper_peer(read_only=args.resume is None)) as connection:
                result = _inspect_or_release(CacheEvents(connection), key, _peer_lock(connection, lock_sql, values),
                                             args.resume, args.basis)
    except ValueError as exc:
        known = {"calendar_recovery_basis_required", "calendar_not_paused", "calendar_pause_reference_mismatch",
                 "calendar_recovery_binding_invalid"}
        result = {"state": "error", "reason": str(exc) if str(exc) in known else "source_state_invalid"}
    except Exception as exc:
        result = {"state": "error", "reason": type(exc).__name__}
    print(json.dumps({"source": args.source, **result}, ensure_ascii=False))
    return int(result["state"] in {"busy", "error"})


if __name__ == "__main__":
    raise SystemExit(main())
