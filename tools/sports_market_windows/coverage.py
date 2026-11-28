"""Export UTC coverage and verify example raw bytes from the managed European study checkout."""

import argparse
from datetime import date
import json
from pathlib import Path

from polymarket_alpha_lab.papersim.euro_soccer_coverage import read_coverage


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo-root", type=Path, required=True)
    parser.add_argument("--week-start", type=date.fromisoformat)
    args = parser.parse_args()
    print(json.dumps(read_coverage(args.repo_root, args.week_start), ensure_ascii=False, indent=2, sort_keys=True))
