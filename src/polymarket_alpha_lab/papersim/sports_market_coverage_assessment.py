"""Evaluate the two registered UTC coverage weeks from their sealed league reports."""

from datetime import UTC, date, datetime, time, timedelta
from fractions import Fraction
from hashlib import sha256
import re

from .euro_soccer_store import document_bytes
from .sports_capture_windows import WINDOWS, capture_window, week_start


# Collection started during this UTC week. Only later weeks supply full-week evidence.
FIRST_COLLECTION_WEEK = date(2026, 11, 23)
WEEKLY_PREFIX = "sports-market-coverage-week-v1/"
LEAGUE_WEEK_PREFIX = "sports-market-coverage-league-v1/"
TARGET = Fraction(9, 10)
# Fixed by the first published OPT-2 coverage table and the owner's two-week registration.
REGISTERED_LEAGUES = frozenset("""
aseanc bel1 bkbbl bkcl bkeurocup bkfr1 bkfr2 bkligend bkseriea bkvtb bra bun cbb
col2 cwbb elc epl ere euroleague fl1 lal nba nor por scop sea tur ucl uel uru1 uzb1
""".split())
_SHA256 = re.compile(r"[0-9a-f]{64}")


def _status(statuses):
    statuses = set(statuses)
    if "BELOW_TARGET" in statuses:
        return "BELOW_TARGET"
    if "INSUFFICIENT_EVIDENCE" in statuses or "PASSED" not in statuses:
        return "INSUFFICIENT_EVIDENCE"
    return "PASSED"


def _instant(value):
    if isinstance(value, str):
        try:
            stamp = datetime.fromisoformat(value)
        except ValueError:
            return None
        if stamp.utcoffset() is not None:
            return stamp.astimezone(UTC)
    return None


def _digest(value):
    return isinstance(value, str) and _SHA256.fullmatch(value) is not None


def _calendar_evidence(part, league, cutoff):
    calendars = part.get("calendars")
    if not isinstance(calendars, dict) or calendars.keys() != {league}:
        return False
    sources = calendars[league]
    if not isinstance(sources, list) or not sources:
        return False
    seen = set()
    for source in sources:
        if not isinstance(source, dict):
            return False
        body, receipt = source.get("sha256"), source.get("receipt_sha256")
        received = _instant(source.get("received_at"))
        if (not _digest(body) or not _digest(receipt) or receipt == body or receipt in seen
                or received is None or received > cutoff):
            return False
        seen.add(receipt)
    return True


def _possible_counts(row, scheduled, intersection):
    for field in ("window_elapsed", "books_received", "same_batch_complete"):
        counts = row.get(field)
        if (not isinstance(counts, dict) or counts.keys() != set(WINDOWS)
                or any(type(n) is not int or not 0 <= n <= scheduled for n in counts.values())):
            return False
    for slot in WINDOWS:
        if (row["window_elapsed"][slot] != scheduled
                or not intersection <= row["same_batch_complete"][slot] <= row["books_received"][slot]):
            return False
    return intersection >= sum(row["same_batch_complete"].values()) - 2 * scheduled


def _fixture_evidence(row, week, cutoff, used_records):
    # Older sealed zero-game rows have nothing to index. Their dated calendar and zero counts still apply.
    if row["scheduled"] == 0 and "fixture_receipts" not in row:
        return set()
    fixtures = row.get("fixture_receipts")
    if not isinstance(fixtures, list) or len(fixtures) != row["scheduled"]:
        return None
    received_counts = dict.fromkeys(WINDOWS, 0)
    complete_counts = dict.fromkeys(WINDOWS, 0)
    intersection = 0
    fixtures_seen, records_seen = set(), set()
    for fixture in fixtures:
        if not isinstance(fixture, dict):
            return None
        keys = [fixture.get(key) for key in ("fixture_id", "home_id", "away_id")]
        kickoff = _instant(fixture.get("kickoff"))
        windows = fixture.get("windows")
        if (not all(isinstance(key, str) and key.strip() for key in keys)
                or keys[0] in fixtures_seen or keys[1] == keys[2] or kickoff is None or week_start(kickoff) != week
                or not isinstance(windows, dict) or not set(windows) <= set(WINDOWS)):
            return None
        fixtures_seen.add(keys[0])
        complete_slots = 0
        for slot, record in windows.items():
            if not isinstance(record, dict):
                return None
            digest = record.get("slot_record_sha256")
            book = record.get("book_sha256")
            at = _instant(record.get("received_at"))
            complete = record.get("complete")
            if (not _digest(digest) or digest in records_seen or digest in used_records or at is None or at > cutoff
                    or capture_window(kickoff, at) != slot or type(complete) is not bool
                    or (book is not None and not _digest(book)) or (complete and not _digest(book))
                    or (complete and slot == "lineup" and not _digest(record.get("lineup_sha256")))):
                return None
            records_seen.add(digest)
            received_counts[slot] += book is not None
            complete_counts[slot] += complete
            complete_slots += complete
        intersection += complete_slots == len(WINDOWS)
    if (row["books_received"] != received_counts or row["same_batch_complete"] != complete_counts
            or row["all_three_complete"] != intersection):
        return None
    return records_seen


def _league_result(part, league, week, ended, sealed, used_records, part_digest):
    result = {"status": "INSUFFICIENT_EVIDENCE", "scheduled": None, "all_three_complete": None}
    if not isinstance(part, dict) or part.get("week_start_utc") != week.isoformat():
        return result | {"reason": "league_week_mismatch"}
    cutoff = _instant(part.get("as_of_utc"))
    if cutoff is None or not ended <= cutoff <= sealed:
        return result | {"reason": "league_report_outside_sealing_period"}
    rows = part.get("leagues")
    if not isinstance(rows, dict) or rows.keys() != {league} or not isinstance(rows[league], dict):
        return result | {"reason": "league_report_mismatch"}
    row = rows[league]
    expected = row.get("scheduled")
    complete = row.get("all_three_complete")
    if expected is None or "schedule_gap" in rows[league]:
        return result | {"reason": "independent_schedule_unavailable"}
    if type(expected) is not int or expected < 0:
        return result | {"reason": "invalid_denominator"}
    result["scheduled"] = expected
    if type(complete) is not int or not 0 <= complete <= expected:
        return result | {"reason": "invalid_three_window_count"}
    if not _calendar_evidence(part, league, cutoff):
        return result | {"reason": "calendar_receipts_missing_or_invalid"}
    if not _possible_counts(row, expected, complete):
        return result | {"reason": "inconsistent_window_counts"}
    receipts = _fixture_evidence(row, week, cutoff, used_records)
    if receipts is None:
        return result | {"reason": "fixture_receipts_missing_or_inconsistent"}
    key = LEAGUE_WEEK_PREFIX + week.isoformat() + "/" + league
    try:
        digest_matches = _digest(part_digest) and sha256(document_bytes(key, part)).hexdigest() == part_digest
    except (ValueError, TypeError):
        digest_matches = False
    if not digest_matches:
        return result | {"reason": "sealed_league_report_digest_missing_or_mismatched"}
    used_records.update(receipts)
    result["all_three_complete"] = complete
    if expected == 0:
        return result | {"status": "NO_GAMES"}
    reaches_target = TARGET.denominator * complete >= TARGET.numerator * expected
    return result | {"status": "PASSED" if reaches_target else "BELOW_TARGET"}


def _week_result(document, week, as_of, leagues, used_records):
    result = {"week_start_utc": week.isoformat(), "archive_key": WEEKLY_PREFIX + week.isoformat(),
              "status": "INSUFFICIENT_EVIDENCE"}
    ended = datetime.combine(week + timedelta(weeks=1), time(), tzinfo=UTC)
    if week <= FIRST_COLLECTION_WEEK:
        return result | {"reason": "not_a_full_collection_week"}
    if ended > as_of:
        return result | {"reason": "utc_week_not_closed"}
    if document is None:
        return result | {"reason": "archive_missing"}
    if not isinstance(document, dict) or document.get("week_start_utc") != week.isoformat():
        return result | {"reason": "archive_week_mismatch"}
    if document.get("first_collection_week_partial") is not False:
        return result | {"reason": "archive_not_marked_full"}
    sealed = _instant(document.get("sealed_at_utc"))
    if sealed is None or not ended <= sealed <= as_of:
        return result | {"reason": "invalid_sealing_time"}
    result["sealed_at_utc"] = sealed.isoformat()
    parts = document.get("leagues")
    if not isinstance(parts, dict) or parts.keys() != leagues:
        return result | {"reason": "registered_league_set_mismatch"}
    digests = document.get("league_report_sha256", {})
    if not isinstance(digests, dict) or not digests.keys() <= leagues:
        return result | {"reason": "invalid_league_report_digest_set"}
    rows = {league: _league_result(parts[league], league, week, ended, sealed, used_records, digests.get(league))
            for league in sorted(leagues)}
    return result | {"leagues": rows, "status": _status(row["status"] for row in rows.values())}


def assess(first_week, documents, *, as_of):
    """Evaluate exactly the two requested consecutive weeks, using the registered league set."""
    if first_week.weekday() != 0 or len(documents) != 2 or as_of.utcoffset() is None:
        raise ValueError("expected a UTC Monday, two archives and an aware observation time")
    leagues = REGISTERED_LEAGUES
    used_records = set()
    weeks = [_week_result(document, first_week + timedelta(weeks=i), as_of, leagues, used_records)
             for i, document in enumerate(documents)]
    return {"as_of_utc": as_of.astimezone(UTC).isoformat(), "target_fraction": str(TARGET),
            "registered_leagues": sorted(leagues),
            "status": _status(week["status"] for week in weeks), "weeks": weeks}
