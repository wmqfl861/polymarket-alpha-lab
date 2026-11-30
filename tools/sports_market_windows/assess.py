r"""Assess two sealed OPT-2 UTC weeks for each currently registered league.

From a clean checkout with the two JSON documents exported by operating.py archive:
    PYTHONPATH=src python -m tools.sports_market_windows.assess --first-week 2026-11-30 \
        --archives week-1.json week-2.json

Use --study-root PATH in place of --archives to read the original managed research store.
Add --format markdown to publish the same decision and the source counts as a weekly table.
Exit 0 means passed, 1 is an unmet or unavailable measurement, and 2 is an input error.
"""

import argparse
from contextlib import closing
from datetime import UTC, date, datetime, timedelta
import json
from pathlib import Path

from polymarket_alpha_lab.papersim import operating_sports_capture
from polymarket_alpha_lab.papersim.sports_market_coverage_assessment import (
    FIRST_COLLECTION_WEEK,
    TARGET,
    WEEKLY_PREFIX,
    assess,
)
from polymarket_alpha_lab.papersim.store_psycopg import connect_managed
from tools.sports_market_windows import weekly_table


__all__ = ["FIRST_COLLECTION_WEEK", "TARGET", "WEEKLY_PREFIX", "assess", "main"]


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--first-week", required=True, type=date.fromisoformat, help="first UTC Monday")
    parser.add_argument("--format", choices=("json", "markdown"), default="json", help="output format")
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--archives", nargs=2, type=Path, metavar=("FIRST_JSON", "SECOND_JSON"))
    source.add_argument("--study-root", type=Path, help="existing managed research checkout")
    parser.add_argument("--fx67-reports", nargs=2, type=Path, metavar=("FIRST_JSON", "SECOND_JSON"),
                        help="FX-67 reports for the two UTC week ends when rendering portable archives")
    args = parser.parse_args(argv)
    if args.fx67_reports and (not args.archives or args.format != "markdown"):
        parser.error("--fx67-reports requires --archives and --format markdown")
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
    if args.format == "markdown":
        notes = []
        try:
            for index, archive in enumerate(documents):
                if archive is None:
                    continue
                week = args.first_week + timedelta(weeks=index)
                report = json.loads(args.fx67_reports[index].read_bytes()) if args.fx67_reports else None
                line = weekly_table.fx67_line(week, args.study_root, report)
                if line:
                    notes.append(line)
        except (OSError, KeyError, ValueError, TypeError) as exc:
            parser.exit(2, f"could not verify weekly FX-67 count ({type(exc).__name__})\n")
        print(weekly_table.render(result, documents))
        if notes:
            print("\n".join(notes))
    else:
        print(json.dumps(result, ensure_ascii=False, sort_keys=True, indent=2))
    return 0 if result["status"] == "PASSED" else 1


if __name__ == "__main__":
    raise SystemExit(main())
