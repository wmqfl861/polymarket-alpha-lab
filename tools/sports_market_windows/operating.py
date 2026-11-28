"""Capture/measure the existing football and basketball operating inventory in the separate study database."""

from __future__ import annotations

import argparse
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import UTC, date, datetime, time, timedelta
import hashlib
import json
import os
from pathlib import Path
import sys
from zoneinfo import ZoneInfo

from polymarket_alpha_lab.papersim import basketball_league_calendars
from polymarket_alpha_lab.papersim import operating_sports_calendars as calendars
from polymarket_alpha_lab.papersim import operating_sports_capture as capture
from polymarket_alpha_lab.papersim import snapshots
from polymarket_alpha_lab.papersim.sports_capture_windows import coverage, week_start
from polymarket_alpha_lab.papersim.store_psycopg import connect_managed


def inventory(connection, start, end):
    # Select fixture discovery fields alone. Stored model scores, recommendations and ledgers are irrelevant.
    rows = connection.execute("""
        SELECT id, kickoff, info->>'league' AS league,
               info->>'base_slug' AS base_slug, info->>'game_id' AS game_id,
               info->>'root_event_id' AS root_event_id, info->'events' AS events,
               info->>'sport' AS sport, info->>'home' AS home, info->>'away' AS away,
               info->>'home_alias' AS home_alias, info->>'away_alias' AS away_alias,
               info->>'home_id' AS home_id, info->>'away_id' AS away_id,
               info->>'home_abbr' AS home_abbr, info->>'away_abbr' AS away_abbr,
               info->>'fixture_id' AS fixture_id, info->>'fotmob_home_id' AS fotmob_home_id,
               info->>'fotmob_away_id' AS fotmob_away_id, info->'basketball_official' AS basketball_official
        FROM football_notify.fixture WHERE kickoff >= %s AND kickoff < %s AND legacy_id IS NULL
        AND fixture_state NOT IN ('cancelled', 'postponed') AND info->>'league' = ANY(%s)
        ORDER BY kickoff, id""", (start, end, sorted(capture.SCOPE))).fetchall()
    return [dict(row, kickoff=row["kickoff"].astimezone(UTC).isoformat()) for row in rows]


def scan(root, infos, football, basketball):
    unbound = [i for i in infos if capture.operating_identity(i)["fixture_id"].startswith("operating/")
               and (i["league"] in capture.FOOTBALL or i["league"] in capture.ESPN_CODES
                    or i["league"] in basketball_league_calendars.READERS)]
    if unbound:
        with closing(connect_managed(root)) as conn:
            store = capture.MarketStore(conn)
            schedules = []
            weeks = {week_start(datetime.fromisoformat(i["kickoff"])) for i in unbound}
            for week in sorted(weeks):
                due = [i for i in unbound if week_start(datetime.fromisoformat(i["kickoff"])) == week]
                east = ZoneInfo("America/New_York")
                dates = {datetime.fromisoformat(i["kickoff"]).astimezone(east).date() for i in due}
                games, _, _ = calendars.for_week(store, week, football, basketball,
                      leagues={i["league"] for i in due}, espn_days=dates | {d - timedelta(days=1) for d in dates})
                schedules.extend(games)
        infos = calendars.bind_inventory(infos, schedules, football, basketball)

    def one(info):
        try:
            with closing(connect_managed(root)) as conn:
                saved = capture.capture_fixture(info, capture.MarketStore(conn), football, basketball)
                return "saved" if saved else "pending_or_already_sealed"
        except Exception as exc:
            return "source_or_fixture_error/" + type(exc).__name__
    with ThreadPoolExecutor(max_workers=8) as pool:
        return dict(sorted(Counter(pool.map(one, infos)).items()))


def capture_key(row):
    return row["fixture_id"], row["home_id"], row["away_id"], row["kickoff"]


def weekly(root, infos, week, football, basketball):
    with closing(connect_managed(root)) as conn:
        store = capture.MarketStore(conn)
        schedules, sources, unavailable = calendars.for_week(store, week, football, basketball)
        infos = calendars.bind_inventory(infos, schedules, football, basketball)
        at = datetime.now(UTC)
        docs = [doc for _, doc in store.records(capture.NAMESPACE)
                if week_start(datetime.fromisoformat(doc["kickoff"])) == week]
        official = coverage(schedules, docs, week, at, capture.SCOPE)
        observed = coverage([capture.operating_identity(i) for i in infos], docs, week, at, capture.SCOPE)
        examples = {}
        for league in sorted(capture.SCOPE):
            row = official["leagues"][league]
            row["operating_fixtures_discovered"] = observed["leagues"][league]["scheduled"]
            if league in unavailable:
                declared = unavailable[league]
                official["leagues"][league] = {"scheduled": None, "schedule_gap": declared,
                        "operating_inventory_only": observed["leagues"][league]}
        selected = {}
        for doc in docs:
            if doc["book_sha256"]:
                key = (doc["league"], doc["slot"])
                previous = selected.get(key)
                if previous is None or (doc["complete"], doc["received_at"]) > (previous["complete"], previous["received_at"]):
                    selected[key] = doc
        for (league, slot), doc in sorted(selected.items()):
            hashes = {item[key] for item in doc["references"] for key in ("sha256", "receipt_sha256")}
            verified = {}
            with conn.transaction():
                for digest in sorted(hashes):
                    raw = snapshots.read_snapshot(conn, digest)["content"]
                    if hashlib.sha256(raw).hexdigest() != digest:
                        raise ValueError("raw evidence digest mismatch")
                    verified[digest] = len(raw)
            result = {key: doc[key] for key in ("fixture_id", "slot", "kickoff", "received_at",
                             "book_sha256", "lineup_sha256", "complete", "gaps", "references")}
            result["verified_bytes"] = verified
            result["overtime_inclusion"] = dict(Counter(
                item["overtime_included"] for item in doc["contracts"] if item["overtime_included"]))
            examples[f"{league}/{slot}"] = result
        official["calendars"], official["examples"] = sources, examples
        unmatched = {}
        for league in sorted(capture.SCOPE - unavailable.keys()):
            expected = {capture_key(row) for row in schedules if row["league"] == league}
            actual = {capture_key(capture.operating_identity(info)) for info in infos if info["league"] == league}
            unmatched[league] = {"independent_unmatched": len(expected - actual), "operating_unmatched": len(actual - expected)}
        official["identity_reconciliation"] = unmatched
        return official


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("scan", "coverage"))
    parser.add_argument("--runtime-scripts", type=Path, default=os.environ.get("PAL_OPERATING_SPORTS_SCRIPTS"))
    parser.add_argument("--repo-root", type=Path, required=True)
    parser.add_argument("--week-start", type=date.fromisoformat)
    args = parser.parse_args()
    if args.runtime_scripts is None and args.action == "scan":
        print('{"status":"operating_inventory_not_configured"}')
        return
    if args.runtime_scripts is None or not args.runtime_scripts.is_absolute() or not (args.runtime_scripts / "football_store.py").is_file():
        parser.error("pass the existing operating scripts directory")
    sys.path.insert(0, str(args.runtime_scripts))
    import basketball_feed
    import football_feed
    import football_store

    at = datetime.now(UTC)
    week = args.week_start or week_start(at)
    if week.weekday() != 0:
        parser.error("week starts Monday UTC")
    if args.action == "coverage":
        start = datetime.combine(week, time(), tzinfo=UTC)
        end = start + timedelta(days=7)
    else:
        start, end = at, at + timedelta(minutes=75, seconds=1)
    with closing(football_store.connect(read_only=True)) as connection:
        infos = inventory(connection, start, end)
    if args.action == "coverage":
        result = weekly(args.repo_root, infos, week, football_feed, basketball_feed)
    else:
        infos = [info for info in infos if capture.capture_window(datetime.fromisoformat(info["kickoff"]), at)]
        result = scan(args.repo_root, infos, football_feed, basketball_feed)
    print(json.dumps(result, ensure_ascii=False, sort_keys=True, indent=2 if args.action == "coverage" else None))


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        print("operating market windows unavailable (" + type(exc).__name__ + ")", file=sys.stderr)
        raise SystemExit(1) from None
