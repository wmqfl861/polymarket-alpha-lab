"""Recheck the three EPL batches and five NBA lineup windows in the retained research archive."""

import argparse
from collections import Counter
from contextlib import closing
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from hashlib import sha256
import json
from pathlib import Path
import sys

from polymarket_alpha_lab.papersim import operating_sports_capture as capture
from polymarket_alpha_lab.papersim.sports_capture_windows import LEAD_MINUTES
from polymarket_alpha_lab.papersim.store_psycopg import connect_managed

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
from verify_basketball_gap import digests_by_request
from verify_intraday_week import response, verify_new_window
from verify_partial_week import check_equal, original


def boundaries(kickoff, slot):
    end_minutes, start_minutes = LEAD_MINUTES[slot]
    return kickoff - timedelta(minutes=start_minutes), kickoff - timedelta(minutes=end_minutes)


def check_epl(connection, facts):
    raw = (HERE.parent / facts["coverage_snapshot"]).read_bytes()
    check_equal(sha256(raw).hexdigest(), facts["coverage_sha256"], "published EPL week")
    weekly = json.loads(raw)
    published = weekly["leagues"]["epl"]
    check_equal(weekly["operating_as_of_utc"], facts["cutoff_utc"], "EPL cutoff")
    check_equal((published["scheduled"], published["books_received"]["forward"], published["same_batch_complete"]["forward"]),
                (facts["scheduled_fixtures"], facts["forward_books_received"], facts["forward_books_complete"]), "EPL coverage")
    check_equal(len(facts["fixtures"]), published["books_received"]["forward"], "all received EPL forward books")
    check_equal(len({row["fixture_id"] for row in facts["fixtures"]}), len(facts["fixtures"]), "distinct EPL fixtures")
    calendar_ref, = weekly["calendar_references_by_league"]["epl"]
    check_equal(calendar_ref, facts["calendar"], "EPL calendar receipt")
    calendar, _ = response(connection, calendar_ref["receipt_sha256"])
    check_equal(calendar.sha256, calendar_ref["sha256"], "EPL calendar body")
    matches = {str(game["id"]): game for game in calendar.payload["fixtures"]["allMatches"]}

    for row in facts["fixtures"]:
        document = json.loads(original(connection, row["sealed_window_sha256"]))["document"]
        fixture_id = row["fixture_id"]
        check_equal((document["league"], document["slot"], document["fixture_id"]), ("epl", "forward", fixture_id), "EPL seal")
        game = matches[fixture_id]
        kickoff = datetime.fromisoformat(game["status"]["utcTime"])
        start, end = boundaries(kickoff, "forward")
        check_equal([game[side]["name"] for side in ("home", "away")], row["teams"], "EPL team names")
        check_equal([str(game[side]["id"]) for side in ("home", "away")],
                    [document[side + "_id"] for side in ("home", "away")], "EPL team identities")
        check_equal((document["kickoff"], row["kickoff_utc"], row["window_start_utc"]),
                    (kickoff.isoformat(), kickoff.isoformat(), start.isoformat()), "EPL forward window")
        entry = {name: document[name] for name in ("league", "fixture_id", "slot", "received_at", "book_sha256", "complete", "gaps")}
        entry.update(book_receipt_sha256=row["receipt_sha256"], terms_receipt_sha256s=row["terms_receipt_sha256s"])
        verify_new_window(connection, entry, document)
        book, request = response(connection, row["receipt_sha256"])
        check_equal((book.sha256, book.received_at.isoformat(), len(document["contracts"]), len(book.payload)),
                    (row["response_sha256"], row["received_utc"], row["market_count"], row["directions"]), "whole EPL batch")
        check_equal((document["complete"], document["gaps"]), (False, row["gaps"]), "EPL original gap labels")
        receipts = list(digests_by_request(connection, request, start, end))
        check_equal(len(receipts), row["independent_archive_full_request_receipts_in_window"], "matching EPL requests in the independent archive")
        check_equal(receipts, [(row["receipt_sha256"], book.sha256)], "independent archive request and response")
        counts = Counter()
        source_times = []
        for direction in book.payload:
            when = datetime.fromtimestamp(int(direction["timestamp"]) / 1000, UTC)
            source_times.append(when)
            if when > book.received_at:
                raise ValueError("Quote from after its receipt")
            bids = [Decimal(level["price"]) for level in direction["bids"] if Decimal(level["size"]) > 0]
            asks = [Decimal(level["price"]) for level in direction["asks"] if Decimal(level["size"]) > 0]
            missing = not bids or not asks
            counts["before_window"] += when < start
            counts["older_than_five_minutes"] += when < book.received_at - timedelta(minutes=5)
            counts["missing_bid"] += not bids
            counts["missing_ask"] += not asks
            counts["without_two_sides"] += missing
            counts["before_and_side_missing"] += when < start and missing
            counts["crossed_or_locked"] += bool(bids and asks and max(bids) >= min(asks))
        check_equal(dict(counts), row["direct_raw_counts"], "EPL timing and executable sides")
        check_equal((min(source_times).isoformat(), max(source_times).isoformat()),
                    (row["earliest_book_timestamp_utc"], row["latest_book_timestamp_utc"]), "original quote timestamps")


def teams(competition):
    groups = competition["competitors"]
    check_equal(sorted(group["homeAway"] for group in groups), ["away", "home"], "one visitor and one home team")
    return {competitor["homeAway"]: competitor["team"] for competitor in groups}


def check_nba(connection, facts):
    expected_calendar = facts["calendar"]
    calendar, calendar_request = response(connection, expected_calendar["receipt_sha256"])
    check_equal(calendar_request, capture._request(capture.ESPN + "/nba/scoreboard?dates=" +
                expected_calendar["date"].replace("-", "") + "&limit=1000", None), "official daily NBA calendar request")
    check_equal((calendar.sha256, calendar.received_at.isoformat()),
                (expected_calendar["body_sha256"], expected_calendar["received_utc"]), "NBA calendar originals")
    events = {e["id"]: e for e in calendar.payload["events"]}
    check_equal(sorted(events), sorted(row["fixture_id"] for row in facts["fixtures"]), "all five calendar games")
    for row in facts["fixtures"]:
        fixture_id = row["fixture_id"]
        game, = events[fixture_id]["competitions"]
        kickoff = datetime.fromisoformat(game["date"])
        start, end = boundaries(kickoff, "lineup")
        check_equal((kickoff.isoformat(), start.isoformat(), end.isoformat()),
                    (row["kickoff_utc"], row["window_start_utc"], row["window_end_exclusive_utc"]), "registered lineup window")
        expected_teams = teams(game)
        for side in ("home", "away"):
            check_equal((expected_teams[side]["id"], expected_teams[side]["displayName"]),
                        (row[side]["id"], row[side]["name"]), "NBA calendar teams")
        request = capture._request(capture.ESPN + "/nba/summary?event=" + fixture_id, None)
        pairs = list(digests_by_request(connection, request, start, end))
        times = []
        roster_rows = boxscore_rows = 0
        for receipt_sha, body_sha in pairs:
            received = datetime.fromisoformat(json.loads(original(connection, receipt_sha))["received_at"])
            times.append(received)
            payload = json.loads(original(connection, body_sha))
            header = payload["header"]
            competition, = header["competitions"]
            check_equal((header["id"], competition["id"], datetime.fromisoformat(competition["date"]), competition["status"]["type"]["state"]),
                        (fixture_id, fixture_id, kickoff, "pre"), "ESPN pregame fixture")
            check_equal({side: team["id"] for side, team in teams(competition).items()},
                        {side: team["id"] for side, team in expected_teams.items()}, "ESPN pregame opponents")
            roster_rows += sum(len(group.get("roster") or group.get("athletes") or []) for group in payload.get("rosters") or [])
            boxscore_rows += sum(len(stat.get("athletes") or []) for group in (payload.get("boxscore") or {}).get("players") or []
                                 for stat in group.get("statistics") or [])
        check_equal((len(pairs), len(set(b for _, b in pairs)), len(times)),
                    (row["response_receipts"], row["distinct_bodies"], row["matching_pregame"]), "NBA receipt and body counts")
        # For these fixed originals both source structures were empty, sufficient to rule out ten named starters.
        check_equal((roster_rows, boxscore_rows), (row["roster_rows"], row["boxscore_player_rows"]), "ESPN player rows")
        check_equal((roster_rows, boxscore_rows, row["confirmed_both_teams"]), (0, 0, 0), "no player rows in either structure")
        check_equal((min(times).isoformat(), max(times).isoformat()), (row["first_receipt_utc"], row["last_receipt_utc"]), "first and last receipt")
        observed = {when.replace(second=0, microsecond=0) for when in times}
        possible = {start + timedelta(minutes=i) for i in range((end - start) // timedelta(minutes=1))}
        check_equal((len(observed), [m.isoformat(timespec="minutes") for m in sorted(possible - observed)]),
                    (row["observed_minutes"], row["missing_minutes_utc"]), "unobserved NBA minutes")
        manifest = "\n".join(receipt + " " + body for receipt, body in pairs).encode()
        check_equal(sha256(manifest).hexdigest(), row["ordered_receipt_body_pairs_sha256"], "ordered NBA original hashes")

    for article in facts["retrospective_articles"]:
        game, = events[article["fixture_id"]]["competitions"]
        kickoff = datetime.fromisoformat(game["date"])
        published = datetime.fromisoformat(article["published_utc"])
        check_equal((kickoff - published) // timedelta(milliseconds=1), article["lead_milliseconds"], "publisher timestamp comparison")
        if not boundaries(kickoff, "lineup")[1] <= published < kickoff < datetime.fromisoformat(article["received_utc"]):
            raise ValueError("Article outside the stated retrospective timing")
        if article["team"] not in {team["displayName"] for team in teams(game).values()}:
            raise ValueError("Article attached to an unrelated team")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--study-root", type=Path, required=True, help="checkout with the retained managed research database")
    args = parser.parse_args()
    facts = json.loads((HERE / "evidence.json").read_bytes())
    with closing(connect_managed(args.study_root)) as connection:
        connection.read_only = True
        with connection.transaction():
            connection.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
            check_equal(connection.execute("SHOW transaction_read_only").fetchone()[0], "on", "read-only transaction")
            check_epl(connection, facts["epl"])
            check_nba(connection, facts["nba"])
    print("Verified 3 EPL forward batches and their terms, 203 NBA receipts in 5 windows, and 4 recorded publication times.")


if __name__ == "__main__":
    main()
