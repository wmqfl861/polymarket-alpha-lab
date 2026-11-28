"""Export UTC coverage and verify example raw bytes from the managed European study checkout."""

from __future__ import annotations

from contextlib import closing
from datetime import UTC, datetime, timedelta
import hashlib
from json import JSONDecodeError

from . import euro_soccer_markets as markets
from . import euro_soccer_sources as sources
from . import snapshots
from .euro_soccer_capture import identity
from .euro_soccer_store import StudyStore
from .sports_capture_windows import NAMESPACE, coverage, week_start
from .store_psycopg import connect_managed


def read_coverage(root, week, *, leagues=None):
    leagues = sources.LEAGUES if leagues is None else leagues
    with closing(connect_managed(root)) as conn:
        store = StudyStore(conn)
        at = datetime.now(UTC)
        if week is None:
            week = week_start(at)
        fixtures = []
        calendars = {}
        missing = {}
        for league in sorted(leagues):
            # Include both seasons if the week crosses a season boundary.
            seasons = {
                sources.seasons_for(league, datetime.combine(
                    week + timedelta(days=delta), datetime.min.time(), tzinfo=UTC))[1]
                for delta in (0, 6)
            }
            league_fixtures = []
            for season in sorted(seasons):
                try:
                    evidence = store.fetch(sources.calendar_url(league, season), max_age=timedelta(minutes=10))
                except JSONDecodeError:
                    missing[league] = "independent_calendar_incomplete/JSONDecodeError"
                    break
                except ValueError as exc:
                    if str(exc) not in {"euro_study_http_rejected", "euro_study_public_response_invalid"}:
                        raise
                    missing[league] = "independent_calendar_unavailable"
                    break
                calendars.setdefault(league, []).append({
                    "season": season, "sha256": evidence.sha256, "receipt_sha256": evidence.receipt_sha256,
                    "received_at": evidence.received_at.isoformat(),
                })
                try:
                    calendar = sources.parse_calendar(league, season, evidence.raw, observed_at=evidence.received_at)
                except (KeyError, TypeError, ValueError) as exc:
                    missing[league] = "independent_calendar_incomplete/" + type(exc).__name__
                    break
                league_fixtures.extend(identity(game) for game in calendar if game.phase == "regular")
            else:
                fixtures.extend(league_fixtures)
        cutoff = datetime.now(UTC)
        records = [document for league in sorted(leagues)
                   for _, document in store.records(NAMESPACE + league + "/")
                   if week_start(datetime.fromisoformat(document["kickoff"])) == week]
        report = coverage(fixtures, records, week, cutoff, leagues)
        for league, reason in missing.items():
            report["leagues"][league] = {"scheduled": None, "schedule_gap": reason}
        report["schedule_source"] = "FotMob current fixture calendars, all regular-season games"
        report["scope"] = list(markets.FAMILIES)
        report["calendars"] = calendars
        examples = {}
        for row in sorted(records, key=lambda d: d["received_at"]):
            if not row.get("book_sha256") or row["league"] in examples:
                continue
            refs = set(row["gamma_and_book_sha256s"]) | {row["schedule_sha256"]}
            if row["lineup_sha256"]:
                refs.add(row["lineup_sha256"])
            refs.update(row[name] for name in ("schedule_receipt_sha256", "lineup_receipt_sha256") if row.get(name))
            checked = {}
            with conn.transaction():
                for digest in sorted(refs):
                    content = snapshots.read_snapshot(conn, digest)["content"]
                    if hashlib.sha256(content).hexdigest() != digest:
                        raise ValueError("raw snapshot hash mismatch")
                    checked[digest] = len(content)
            examples[row["league"]] = {key: row[key] for key in ("fixture_id", "slot", "kickoff", "received_at",
                    "complete", "book_sha256", "lineup_sha256", "schedule_sha256", "gaps")}
            examples[row["league"]]["verified_bytes"] = checked
        report["examples"] = examples
        return report
