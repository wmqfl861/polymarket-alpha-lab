"""Export UTC coverage and verify example raw bytes from the managed European study checkout."""

from __future__ import annotations

import argparse
from contextlib import closing
from datetime import UTC, date, datetime, timedelta
import hashlib
import json
from pathlib import Path

from polymarket_alpha_lab.papersim import euro_soccer_markets as markets
from polymarket_alpha_lab.papersim import euro_soccer_sources as sources
from polymarket_alpha_lab.papersim import snapshots
from polymarket_alpha_lab.papersim.euro_soccer_capture import identity
from polymarket_alpha_lab.papersim.euro_soccer_store import StudyStore
from polymarket_alpha_lab.papersim.sports_capture_windows import NAMESPACE, coverage, week_start
from polymarket_alpha_lab.papersim.store_psycopg import connect_managed


def read_coverage(root, week):
    with closing(connect_managed(root)) as conn:
        store = StudyStore(conn)
        at = datetime.now(UTC)
        if week is None:
            week = week_start(at)
        fixtures = []
        calendars = {}
        for league in sources.LEAGUES:
            # Use the season containing this week's fixtures, including weeks across a season boundary.
            seasons = set()
            for delta in (0, 6):
                day = datetime.combine(week + timedelta(days=delta), datetime.min.time(), tzinfo=UTC)
                seasons.add(sources.seasons_for(league, day)[1])
            for season in sorted(seasons):
                evidence = store.fetch(sources.calendar_url(league, season), max_age=timedelta(minutes=10))
                calendar = sources.parse_calendar(league, season, evidence.raw, observed_at=evidence.received_at)
                fixtures.extend(identity(g) for g in calendar if g.phase == "regular")
                calendars.setdefault(league, []).append({"season": season, "sha256": evidence.sha256,
                                                         "received_at": evidence.received_at.isoformat()})
        cutoff = datetime.now(UTC)
        records = [d for _, d in store.records(NAMESPACE)]
        report = coverage(fixtures, records, week, cutoff, sources.LEAGUES)
        report["schedule_source"] = "FotMob current fixture calendars, all regular-season games"
        report["scope"] = list(markets.FAMILIES)
        report["calendars"] = calendars
        examples = {}
        for row in sorted(records, key=lambda d: d["received_at"]):
            if (not row.get("book_sha256") or row["league"] in examples
                    or week_start(datetime.fromisoformat(row["kickoff"])) != week):
                continue
            refs = set(row["gamma_and_book_sha256s"]) | {row["schedule_sha256"]}
            if row["lineup_sha256"]:
                refs.add(row["lineup_sha256"])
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


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo-root", type=Path, required=True)
    parser.add_argument("--week-start", type=date.fromisoformat)
    args = parser.parse_args()
    print(json.dumps(read_coverage(args.repo_root, args.week_start), ensure_ascii=False, indent=2, sort_keys=True))
