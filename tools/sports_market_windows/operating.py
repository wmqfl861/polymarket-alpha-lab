"""Capture/measure the existing football and basketball operating inventory in the separate study database."""

from __future__ import annotations

import argparse
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import UTC, date, datetime, time, timedelta
import hashlib
import json
from pathlib import Path
import sys
from zoneinfo import ZoneInfo

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from tools.analysis import sports_research_scan
from polymarket_alpha_lab.papersim import basketball_league_calendars
from polymarket_alpha_lab.papersim import euro_soccer_sources as european_sources
from polymarket_alpha_lab.papersim import operating_basketball_sources as basketball_feed
from polymarket_alpha_lab.papersim import operating_sports_calendars as calendars
from polymarket_alpha_lab.papersim import operating_sports_capture as capture
from polymarket_alpha_lab.papersim import snapshots
from polymarket_alpha_lab.papersim import sports_focus_archive as focus_archive
from polymarket_alpha_lab.papersim.basketball_study import database as football_store
from polymarket_alpha_lab.papersim.euro_soccer_coverage import read_coverage
from polymarket_alpha_lab.papersim.football_evidence import public_data as football_feed
from polymarket_alpha_lab.papersim.sports_capture_windows import coverage, week_records, week_start
from polymarket_alpha_lab.papersim.sports_market_coverage_assessment import (
    FIRST_COLLECTION_WEEK,
    LEAGUE_WEEK_PREFIX,
    WEEKLY_PREFIX,
    assess,
)
from polymarket_alpha_lab.papersim.store_psycopg import connect_managed


def inventory(connection, start, end, leagues=capture.SCOPE):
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
        ORDER BY kickoff, id""", (start, end, sorted(leagues))).fetchall()
    return [dict(row, kickoff=row["kickoff"].astimezone(UTC).isoformat()) for row in rows]


def scan(root, infos, football, basketball):
    calendar_gaps = {}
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
                games, _, missing = calendars.for_week(store, week, football, basketball,
                      leagues={i["league"] for i in due}, espn_days=dates | {d - timedelta(days=1) for d in dates})
                schedules.extend(games)
                calendar_gaps.update({league: reason for league, reason in missing.items() if league in capture.FOOTBALL})
        infos = calendars.bind_inventory(infos, schedules, football, basketball, forward_at=datetime.now(UTC))

    def one(info):
        try:
            with closing(connect_managed(root)) as conn:
                saved = capture.capture_fixture(info, capture.MarketStore(conn), football, basketball)
                return "saved" if saved else "pending_or_already_sealed"
        except Exception as exc:
            return "source_or_fixture_error/" + type(exc).__name__
    with ThreadPoolExecutor(max_workers=8) as pool:
        result = dict(sorted(Counter(pool.map(one, infos)).items()))
    if calendar_gaps:
        result["football_calendar_gaps"] = calendar_gaps
    return result


def capture_key(row):
    return row["fixture_id"], row["home_id"], row["away_id"], row["kickoff"]


def weekly(root, infos, week, football, basketball, leagues=capture.SCOPE, *, include_receipts=False):
    with closing(connect_managed(root)) as conn:
        store = capture.MarketStore(conn)
        schedules, sources, unavailable = calendars.for_week(store, week, football, basketball, leagues=leagues)
        infos = calendars.bind_inventory(infos, schedules, football, basketball)
        at = datetime.now(UTC)
        docs = week_records(store, capture.NAMESPACE, leagues, week, include_receipts=include_receipts)
        official = coverage(schedules, docs, week, at, leagues, include_receipts=include_receipts)
        observed = coverage([capture.operating_identity(i) for i in infos], docs, week, at, leagues)
        examples = {}
        for league in sorted(leagues):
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
        for league in sorted(set(leagues) - unavailable.keys()):
            expected = {capture_key(row) for row in schedules if row["league"] == league}
            actual = {capture_key(capture.operating_identity(info)) for info in infos if info["league"] == league}
            unmatched[league] = {"independent_unmatched": len(expected - actual), "operating_unmatched": len(actual - expected)}
        official["identity_reconciliation"] = unmatched
        return official


def due_week(sealed_keys, at):
    last = week_start(at) - timedelta(days=7)
    candidate = FIRST_COLLECTION_WEEK
    while candidate <= last:
        if WEEKLY_PREFIX + candidate.isoformat() not in sealed_keys:
            return candidate
        candidate += timedelta(days=7)
    return None


def seal_week(root, football_store, football, basketball, at):
    """After live capture, compile at most one league from the earliest missing closed week."""
    if week_start(at) <= FIRST_COLLECTION_WEEK:
        return None
    with closing(connect_managed(root)) as connection:
        archive = capture.MarketStore(connection)
        week = due_week(archive.keys(WEEKLY_PREFIX), at)
        if week is None:
            return None
        parts_prefix = LEAGUE_WEEK_PREFIX + week.isoformat() + "/"
        saved_parts = archive.keys(parts_prefix)
        leagues = sorted(capture.SCOPE.union(european_sources.LEAGUES))
        for league in leagues:
            key = parts_prefix + league
            if key in saved_parts:
                continue
            if league in capture.SCOPE:
                start = datetime.combine(week, time.min, tzinfo=UTC)
                with closing(football_store.connect(read_only=True)) as inventory_connection:
                    infos = inventory(inventory_connection, start, start + timedelta(days=7), {league})
                report = weekly(root, infos, week, football, basketball, {league}, include_receipts=True)
            else:
                report = read_coverage(root, week, leagues={league}, include_receipts=True)
            archive.save(key, report)
            return None
        # Read each sealed league document and its original digest in the same transaction.
        parts = archive.records(parts_prefix, with_sha256=True)
        report = {
            "week_start_utc": week.isoformat(),
            "sealed_at_utc": at.astimezone(UTC).isoformat(),
            "first_collection_week_partial": week == FIRST_COLLECTION_WEEK,
            "leagues": {key.removeprefix(parts_prefix): part for key, part, _ in parts},
            "league_report_sha256": {key.removeprefix(parts_prefix): digest for key, _, digest in parts},
        }
        previous = week - timedelta(weeks=1)
        if previous > FIRST_COLLECTION_WEEK:
            prior_report = archive.latest(WEEKLY_PREFIX + previous.isoformat())
            report["two_week_assessment"] = assess(previous, [prior_report, report], as_of=at)
        archive.save(WEEKLY_PREFIX + week.isoformat(), report)
        return week.isoformat()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("scan", "coverage", "archive", "focus-archive"))
    parser.add_argument("--repo-root", type=Path, required=True)
    parser.add_argument("--week-start", type=date.fromisoformat)
    parser.add_argument("--markdown", action="store_true", help="render the paired focus archive")
    args = parser.parse_args()
    if args.action in {"archive", "focus-archive"}:
        if args.week_start is None or args.week_start.weekday() != 0:
            parser.error("specify the archived UTC Monday with --week-start")
        with closing(connect_managed(args.repo_root)) as connection:
            prefix = focus_archive.WEEK_PREFIX if args.action == "focus-archive" else WEEKLY_PREFIX
            report = capture.MarketStore(connection).latest(prefix + args.week_start.isoformat())
        if report is None:
            parser.exit(1, "week has not been sealed\n")
        if args.markdown and args.action == "focus-archive":
            if __package__:
                from .weekly_table import fx67_line
            else:
                from weekly_table import fx67_line
            line = fx67_line(args.week_start, args.repo_root)
            print(focus_archive.render(report), end="")
            if line:
                print("\n" + line)
        else:
            print(json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True))
        return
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
    research_error = None
    if args.action == "coverage":
        result = weekly(args.repo_root, infos, week, football_feed, basketball_feed)
    else:
        infos = [info for info in infos
                 if capture.scheduled_slot(info["league"], datetime.fromisoformat(info["kickoff"]), at)]
        result = scan(args.repo_root, infos, football_feed, basketball_feed)
        if at >= sports_research_scan.positions.REGISTERED:
            try:
                result["one_share_research"] = sports_research_scan.consume(args.repo_root)
            except Exception as exc:
                research_error = type(exc).__name__
                result["one_share_research"] = {"error": research_error}
        if sealed := seal_week(args.repo_root, football_store, football_feed, basketball_feed, datetime.now(UTC)):
            result["archived_week"] = sealed
        archive_at = datetime.now(UTC)
        if archive_at.date() >= date.fromisoformat(focus_archive.focus.FIRST_WEEK) + timedelta(weeks=1):
            with closing(connect_managed(args.repo_root)) as connection:
                if focus_week := focus_archive.seal_next(capture.MarketStore(connection), archive_at):
                    result["archived_focus_week"] = focus_week
    print(json.dumps(result, ensure_ascii=False, sort_keys=True, indent=2 if args.action == "coverage" else None))
    if research_error:
        raise SystemExit(1)


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        print("operating market windows unavailable (" + type(exc).__name__ + ")", file=sys.stderr)
        raise SystemExit(1) from None
