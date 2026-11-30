"""Count held ESPN pregame summary receipts against their independently archived scoreboards."""

import argparse
from contextlib import closing
from datetime import UTC, datetime, timedelta
from hashlib import sha256
import json
from pathlib import Path
from zoneinfo import ZoneInfo

from polymarket_alpha_lab.papersim import operating_basketball_sources as basketball
from polymarket_alpha_lab.papersim import operating_sports_calendars as calendars
from polymarket_alpha_lab.papersim import operating_sports_capture as capture
from polymarket_alpha_lab.papersim import sports_focus_archive as archive
from polymarket_alpha_lab.papersim.euro_soccer_store import ArchivedResponse
from polymarket_alpha_lab.papersim.sports_capture_windows import week_start
from polymarket_alpha_lab.papersim.store_psycopg import connect_managed


def measure(connection, start, end):
    if start.utcoffset() is None or end.utcoffset() is None or not start < end <= datetime.now(UTC):
        raise ValueError("specify a past interval with explicit UTC offsets")
    originals = archive.Originals(connection)
    result = {"from_utc": start.isoformat(), "until_utc_exclusive": end.isoformat(), "leagues": {}}
    lower, upper = start + timedelta(minutes=30), end + timedelta(minutes=75)
    east = ZoneInfo("America/New_York")
    first, last = lower.astimezone(east).date(), upper.astimezone(east).date()
    dates = {first + timedelta(days=n) for n in range((last - first).days + 1)}
    games_by_league = {}

    class Calendar:
        @staticmethod
        def fetch(url, *, max_age):
            rows = originals.by_request(capture._request(url, None), start - timedelta(days=2), end)
            if not rows:
                raise LookupError("no independent scoreboard receipt by the measurement cutoff")
            ref, rc = rows[-1]
            raw = originals.raw(ref["sha256"])
            return ArchivedResponse(
                json.loads(raw), archive.stamp(rc["received_at"]), ref["sha256"], raw, ref["receipt_sha256"]
            )

    for league, code in capture.ESPN_CODES.items():
        fixtures = {}
        evidence = set()
        missing = []
        for day in sorted(dates):
            # US evening fixtures may belong to the following UTC week.
            monday = week_start(datetime(day.year, day.month, day.day, 12, tzinfo=east))
            try:
                games, calendars_used = calendars._espn(Calendar(), league, monday, basketball, days={day})
            except LookupError:
                missing.append(day.isoformat())
                continue
            evidence.update(r.receipt_sha256 for r in calendars_used)
            for game in games:
                if lower < archive.stamp(game["kickoff"]) < upper:
                    fixtures[game["fixture_id"]] = game
        games_by_league[league] = sorted(fixtures)
        all_digests = []
        examples = []
        for identifier, game in sorted(fixtures.items()):
            tip = archive.stamp(game["kickoff"])
            left, right = max(start, tip - timedelta(minutes=75)), min(end, tip - timedelta(minutes=30))
            request = capture._request(f"{capture.ESPN}/{code}/summary?event={identifier}", None)
            rows = originals.by_request(request, left, right)
            for ref, rc in rows:
                if rc["request"] != request:
                    raise ValueError("ESPN fixture receipt does not match its request")
                all_digests.append(ref["receipt_sha256"])
            examples.append({"fixture_id": identifier, "kickoff_utc": tip.isoformat(), "receipts": len(rows)})
        result["leagues"][league] = {
            "scheduled_with_lineup_window": len(fixtures),
            "summary_request_receipts": len(all_digests),
            "sorted_request_receipts_sha256": sha256("\n".join(sorted(all_digests)).encode()).hexdigest(),
            "calendar_receipts": sorted(evidence),
            "calendar_days_without_evidence": missing,
            "fixtures": examples,
        }
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo-root", type=Path, required=True)
    parser.add_argument("--from-utc", type=datetime.fromisoformat, required=True)
    parser.add_argument("--until-utc", type=datetime.fromisoformat, required=True)
    args = parser.parse_args()
    with closing(connect_managed(args.repo_root)) as conn:
        print(json.dumps(measure(conn, args.from_utc, args.until_utc), indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
