"""Run the existing football study, or verify its storage in a read-only transaction."""
import argparse
import json

from ..store_psycopg import connect_sports_paper_peer
from . import service


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--check-database', action='store_true',
                        help='check the registered study inputs and business database privileges')
    args = parser.parse_args(argv)
    try:
        with connect_sports_paper_peer(read_only=args.check_database) as connection:
            result = service.preflight(connection) if args.check_database else service.models(connection, study=True)
    except Exception as error:
        raise SystemExit(f'football_study_failed_{type(error).__name__}') from None
    print(json.dumps(result, ensure_ascii=False, default=str))


if __name__ == '__main__':
    main()
