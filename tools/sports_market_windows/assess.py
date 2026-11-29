r"""Assess two sealed OPT-2 UTC weeks for each currently registered league.

From a clean checkout with the two JSON documents exported by operating.py archive:
    PYTHONPATH=src python -m tools.sports_market_windows.assess --first-week 2026-11-30 \
        --archives week-1.json week-2.json

Use --study-root PATH in place of --archives to read the original managed research store.
Exit 0 means passed, 1 is an unmet or unavailable measurement, and 2 is an input error.
"""

import argparse
from contextlib import closing
from datetime import UTC, date, datetime, time, timedelta
from fractions import Fraction
import json
from pathlib import Path

from polymarket_alpha_lab.papersim import euro_soccer_sources, operating_sports_capture
from polymarket_alpha_lab.papersim.store_psycopg import connect_managed
from tools.sports_market_windows.operating import FIRST_COLLECTION_WEEK, WEEKLY_PREFIX


TARGET = Fraction(9, 10)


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


def _league_result(part, league, week, ended, sealed):
    result = {"status": "INSUFFICIENT_EVIDENCE", "scheduled": None, "all_three_complete": None}
    if not isinstance(part, dict) or part.get("week_start_utc") != week.isoformat():
        return result | {"reason": "league_week_mismatch"}
    cutoff = _instant(part.get("as_of_utc"))
    if cutoff is None or not ended <= cutoff <= sealed:
        return result | {"reason": "league_report_outside_sealing_period"}
    rows = part.get("leagues")
    if not isinstance(rows, dict) or rows.keys() != {league} or not isinstance(rows[league], dict):
        return result | {"reason": "league_report_mismatch"}
    expected = rows[league].get("scheduled")
    complete = rows[league].get("all_three_complete")
    if expected is None or "schedule_gap" in rows[league]:
        return result | {"reason": "independent_schedule_unavailable"}
    if type(expected) is not int or expected < 0:
        return result | {"reason": "invalid_denominator"}
    result["scheduled"] = expected
    if type(complete) is not int or not 0 <= complete <= expected:
        return result | {"reason": "invalid_three_window_count"}
    result["all_three_complete"] = complete
    if expected == 0:
        return result | {"status": "NO_GAMES"}
    reaches_target = TARGET.denominator * complete >= TARGET.numerator * expected
    return result | {"status": "PASSED" if reaches_target else "BELOW_TARGET"}


def _week_result(document, week, as_of, leagues):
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
    rows = {league: _league_result(parts[league], league, week, ended, sealed) for league in sorted(leagues)}
    return result | {"leagues": rows, "status": _status(row["status"] for row in rows.values())}


def assess(first_week, documents, *, as_of):
    """Evaluate exactly the two requested consecutive weeks, using the registered league set."""
    if first_week.weekday() != 0 or len(documents) != 2 or as_of.utcoffset() is None:
        raise ValueError("expected a UTC Monday, two archives and an aware observation time")
    leagues = operating_sports_capture.SCOPE.union(euro_soccer_sources.LEAGUES)
    weeks = [_week_result(document, first_week + timedelta(weeks=i), as_of, leagues)
             for i, document in enumerate(documents)]
    return {"as_of_utc": as_of.astimezone(UTC).isoformat(), "target_fraction": str(TARGET),
            "registered_leagues": sorted(leagues),
            "status": _status(week["status"] for week in weeks), "weeks": weeks}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--first-week", required=True, type=date.fromisoformat, help="first UTC Monday")
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--archives", nargs=2, type=Path, metavar=("FIRST_JSON", "SECOND_JSON"))
    source.add_argument("--study-root", type=Path, help="existing managed research checkout")
    args = parser.parse_args(argv)
    if args.first_week.weekday() != 0:
        parser.error("--first-week must be a UTC Monday")
    if args.archives:
        documents = []
        for path in args.archives:
            try:
                documents.append(json.loads(path.read_bytes()))
            except FileNotFoundError:
                documents.append(None)
            except (OSError, ValueError) as exc:
                parser.exit(2, f"could not read the supplied archives ({type(exc).__name__})\n")
    else:
        try:
            with closing(connect_managed(args.study_root)) as connection:
                connection.read_only = True
                store = operating_sports_capture.MarketStore(connection)
                documents = [store.latest(WEEKLY_PREFIX + (args.first_week + timedelta(weeks=i)).isoformat())
                             for i in range(2)]
        except Exception as exc:
            parser.exit(2, f"could not read the research archives ({type(exc).__name__})\n")
    result = assess(args.first_week, documents, as_of=datetime.now(UTC))
    print(json.dumps(result, ensure_ascii=False, sort_keys=True, indent=2))
    return 0 if result["status"] == "PASSED" else 1


if __name__ == "__main__":
    raise SystemExit(main())
