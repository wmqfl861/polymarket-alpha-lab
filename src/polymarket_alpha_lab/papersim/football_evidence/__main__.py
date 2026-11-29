"""Run the existing football evidence task, or inspect its adopted schema."""

import argparse
import json

from . import collect, service
from ..sports_paper_portfolio_store import require_relations


def preflight(connection):
    collect.ensure_schema(connection)
    require_relations(connection, tables=("fixture", "source_cache"))
    return {"state": "ready", "task": "evidence"}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--check-database", action="store_true", help="check required relations in a read-only session"
    )
    args = parser.parse_args(argv)
    try:
        with service.connect(read_only=args.check_database) as connection:
            result = preflight(connection) if args.check_database else service.evidence(connection)
    except Exception as error:
        raise SystemExit("football_evidence_failed_" + type(error).__name__) from None
    print(json.dumps(result, default=str, ensure_ascii=False))


if __name__ == "__main__":
    main()
