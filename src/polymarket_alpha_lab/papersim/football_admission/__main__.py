"""Run the registered football admission job or check its two existing database bindings."""
import argparse
import json
import os
from pathlib import Path

from . import policy, service


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--check-database', action='store_true', help='inspect business tables in a read-only transaction')
    args = parser.parse_args(argv)
    try:
        root = os.environ.get('PAPERSIM_MANAGED_REPO_ROOT')
        managed = Path(root).expanduser() if root else policy.PROJECT_ROOT
        with service.connect(read_only=args.check_database) as connection:
            result = service.preflight(connection, managed) if args.check_database else service.admission(connection)
    except Exception as error:
        raise SystemExit('football_admission_failed_' + type(error).__name__) from None
    print(json.dumps(result, ensure_ascii=False, default=str))


if __name__ == '__main__':
    main()
