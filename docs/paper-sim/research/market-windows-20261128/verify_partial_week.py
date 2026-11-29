"""Replay the published W48 table from its registered schedules and sealed market windows."""

import argparse
import json
import sys
from collections import Counter, defaultdict
from contextlib import closing
from datetime import date, datetime
from hashlib import sha256
from pathlib import Path

from polymarket_alpha_lab.papersim import (
    euro_soccer_sources,
    operating_sports_calendars,
    operating_sports_capture,
    snapshots,
    sports_capture_windows,
)
from polymarket_alpha_lab.papersim.euro_soccer_capture import identity
from polymarket_alpha_lab.papersim.euro_soccer_store import ArchivedResponse
from polymarket_alpha_lab.papersim.store_psycopg import connect_managed

REPORT = Path(__file__).with_name("coverage-2026-W48-update-20261129.json")
PROOF = REPORT.with_name(REPORT.stem + "-verification.json")


def check_equal(actual, expected, label):
    if actual != expected:
        raise ValueError(f"Evidence mismatch: {label}")


def original(connection, digest):
    raw = bytes(snapshots.read_snapshot(connection, digest)["content"])
    check_equal(sha256(raw).hexdigest(), digest, "archived response SHA-256")
    return raw


class ArchivedCalendars:
    def __init__(self, connection, entries, cutoff):
        self.responses = {}
        self.used = set()
        for entry in entries:
            digest = entry["sha256"]
            receipt_digest = entry["receipt_sha256"]
            raw = original(connection, digest)
            receipt = json.loads(original(connection, receipt_digest))
            request = receipt["request"]
            check_equal(receipt["body_sha256"], digest, "calendar receipt body binding")
            check_equal(
                receipt["received_at"], entry["received_at"], "calendar receipt time"
            )
            check_equal(
                (request["method"], request["body"]), ("GET", None), "calendar request"
            )
            received = datetime.fromisoformat(entry["received_at"])
            if received > cutoff or request["url"] in self.responses:
                raise ValueError(
                    "Calendar received after cutoff or duplicated in original batch"
                )
            media = request.get("response_media_type", "application/json")
            payload = json.loads(raw) if media == "application/json" else None
            self.responses[request["url"]] = ArchivedResponse(
                payload, received, digest, raw, receipt_digest
            )

    def fetch(self, url, body=None, *, max_age=None):
        if body is not None:
            raise ValueError("The archived calendar request was a GET")
        self.used.add(url)
        return self.responses[url]


def scheduled_keys(calendar, league, week, entries, football_feed, basketball_feed):
    if league in euro_soccer_sources.LEAGUES:
        games = []
        for entry in entries:
            season = entry["season"]
            source = calendar.fetch(euro_soccer_sources.calendar_url(league, season))
            rows = euro_soccer_sources.parse_calendar(
                league, season, source.raw, observed_at=source.received_at
            )
            games.extend(identity(row) for row in rows if row.phase == "regular")
    else:
        games, _, unavailable = operating_sports_calendars.for_week(
            calendar, week, football_feed, basketball_feed, leagues={league}
        )
        check_equal(unavailable, {}, f"{league} schedule availability")
    check_equal(calendar.used, set(calendar.responses), f"{league} schedule sources")
    return {
        sports_capture_windows.fixture_identity(game)
        for game in games
        if sports_capture_windows.week_start(datetime.fromisoformat(game["kickoff"]))
        == week
    }


def window_counts(store, connection, league, scheduled, cutoff, verified_books):
    namespace = (
        sports_capture_windows.NAMESPACE
        if league in euro_soccer_sources.LEAGUES
        else operating_sports_capture.NAMESPACE
    )
    matches = defaultdict(dict)
    for _, row in store.records(namespace + league + "/"):
        key = sports_capture_windows.fixture_identity(row)
        received = datetime.fromisoformat(row["received_at"])
        if key not in scheduled or received > cutoff:
            continue
        slot = row["slot"]
        check_equal(
            sports_capture_windows.capture_window(key[-1], received),
            slot,
            f"{league} window",
        )
        if slot in matches[key]:
            raise ValueError(f"Duplicate sealed window in {league}")
        matches[key][slot] = row
        book = row["book_sha256"]
        if book and book not in verified_books:
            original(connection, book)
            verified_books.add(book)
    windows = sports_capture_windows.WINDOWS
    return {
        "scheduled": len(scheduled),
        "books_received": {
            w: sum(bool(m.get(w, {}).get("book_sha256")) for m in matches.values())
            for w in windows
        },
        "same_batch_complete": {
            w: sum(m.get(w, {}).get("complete") is True for m in matches.values())
            for w in windows
        },
        "all_three_complete": sum(
            all(m.get(w, {}).get("complete") is True for w in windows)
            for m in matches.values()
        ),
    }


def check_fixture_index(store, connection, league, week, scheduled, cutoff, counts, seen):
    namespace = (
        sports_capture_windows.NAMESPACE
        if league in euro_soccer_sources.LEAGUES
        else operating_sports_capture.NAMESPACE
    )
    records = sports_capture_windows.week_records(store, namespace, [league], week, include_receipts=True)
    fixtures = [
        dict(league=code, fixture_id=fixture, home_id=home, away_id=away, kickoff=kickoff.isoformat())
        for code, fixture, home, away, kickoff in scheduled
    ]
    report = sports_capture_windows.coverage(fixtures, records, week, cutoff, [league], include_receipts=True)
    row = report["leagues"][league]
    for name, value in counts.items():
        check_equal(row[name], value, f"{league} indexed {name}")
    index = row["fixture_receipts"]
    check_equal(len(index), len(scheduled), f"{league} indexed schedule length")
    identities = {sports_capture_windows.fixture_identity({**fixture, "league": league}) for fixture in index}
    check_equal(identities, scheduled, f"{league} indexed schedule membership")
    for fixture in index:
        identity = sports_capture_windows.fixture_identity({**fixture, "league": league})
        for slot, window in fixture["windows"].items():
            digest = window["slot_record_sha256"]
            if digest in seen:
                raise ValueError("Duplicate archived receipt in fixture index")
            seen.add(digest)
            doc = json.loads(original(connection, digest))["document"]
            check_equal(sports_capture_windows.fixture_identity(doc), identity, f"{league} receipt fixture")
            check_equal(doc["slot"], slot, f"{league} receipt window")
            for name in ("received_at", "book_sha256", "complete"):
                check_equal(doc[name], window[name], f"{league} receipt {name}")
            if slot == "lineup":
                check_equal(doc["lineup_sha256"], window["lineup_sha256"], f"{league} lineup evidence")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--study-root", type=Path, required=True)
    parser.add_argument("--runtime-scripts", type=Path, required=True)
    parser.add_argument("--check-fixture-index", action="store_true",
                        help="also match every fixture and indexed window to the original stored document")
    args = parser.parse_args()
    sys.path.insert(0, str(args.runtime_scripts.resolve(strict=True)))
    import basketball_feed
    import football_feed

    report = json.loads(REPORT.read_bytes())
    proof = json.loads(PROOF.read_bytes())
    scope = set(euro_soccer_sources.LEAGUES) | set(operating_sports_capture.SCOPE)
    check_equal(set(report["leagues"]), scope, "registered leagues")
    check_equal(
        set(proof["calendar_references_by_league"]),
        scope,
        "registered schedule evidence",
    )
    check_equal(report["source_commit"], proof["source_commit"], "report version")
    week = date.fromisoformat(report["week_start_utc"])
    verified_books, calendars, receipts = set(), set(), set()
    indexed_windows = set()
    totals = {
        "leagues": len(scope),
        "scheduled": 0,
        "all_three_complete": 0,
        "books_received": Counter(),
        "same_batch_complete": Counter(),
    }
    with closing(connect_managed(args.study_root)) as connection:
        connection.read_only = True
        store = operating_sports_capture.MarketStore(connection)
        for league in sorted(scope):
            european = league in euro_soccer_sources.LEAGUES
            profile = "european" if european else "operating"
            cutoff = report[
                "european_study_as_of_utc" if european else "operating_as_of_utc"
            ]
            check_equal(cutoff, proof["cutoffs"][profile], f"{league} cutoff")
            cutoff = datetime.fromisoformat(cutoff)
            entries = proof["calendar_references_by_league"][league]
            calendar = ArchivedCalendars(connection, entries, cutoff)
            scheduled = scheduled_keys(
                calendar, league, week, entries, football_feed, basketball_feed
            )
            counts = window_counts(
                store, connection, league, scheduled, cutoff, verified_books
            )
            if args.check_fixture_index:
                check_fixture_index(store, connection, league, week, scheduled, cutoff, counts, indexed_windows)
            for field, value in counts.items():
                check_equal(
                    value, report["leagues"][league][field], f"{league} {field}"
                )
            totals["scheduled"] += counts["scheduled"]
            totals["all_three_complete"] += counts["all_three_complete"]
            for field in ("books_received", "same_batch_complete"):
                totals[field].update(counts[field])
            calendars.update(entry["sha256"] for entry in entries)
            receipts.update(entry["receipt_sha256"] for entry in entries)
    check_equal(totals, report["totals_with_known_denominator"], "table totals")
    check_equal(
        len(calendars), proof["distinct_calendar_body_hashes"], "calendar body count"
    )
    check_equal(
        len(receipts),
        proof["distinct_calendar_receipt_hashes"],
        "calendar receipt count",
    )
    check_equal(
        len(verified_books),
        proof["distinct_matched_window_books_rehashed"],
        "order book count",
    )
    print(
        f"{len(scope)} league rows verified from {len(receipts)} calendar receipts "
        f"and {len(verified_books)} distinct order books"
    )

    if args.check_fixture_index:
        print(f"{totals['scheduled']} scheduled fixtures and {len(indexed_windows)} distinct window originals matched; "
              f"{totals['all_three_complete']} fixtures with three complete windows")


if __name__ == "__main__":
    main()
