"""Record FX-74 evidence for a paper entry from an already registered Gamma snapshot."""

import argparse
from contextlib import closing
import json
from pathlib import Path

from polymarket_alpha_lab.papersim import scan, store_psycopg


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--study-root", type=Path, required=True)
    parser.add_argument("--team", required=True)
    parser.add_argument("--entry-id", type=int, required=True)
    parser.add_argument("--snapshot-sha256", required=True,
                        help="direct Gamma body digest or the operating collector HTTP receipt digest")
    args = parser.parse_args()
    scan.require_clean_worktree(Path(__file__).resolve().parents[1])
    with closing(store_psycopg.connect_managed(args.study_root)) as connection:
        result = store_psycopg.record_split_from_snapshot(
            connection, team=args.team, entry_id=args.entry_id, digest=args.snapshot_sha256,
        )
    print(json.dumps(result, sort_keys=True))


if __name__ == "__main__":
    main()
