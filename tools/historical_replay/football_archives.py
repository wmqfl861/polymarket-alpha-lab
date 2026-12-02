import argparse
import json
import shutil
import subprocess
import sys
import tempfile
from datetime import UTC, datetime
from hashlib import sha256
from pathlib import Path

project = Path(__file__).resolve().parents[2]
if not __package__:
    sys.path.insert(0, str(project))
from tools.historical_replay import registered_strategy_inputs

root = project / "docs/paper-sim/research/league-admission-20261119"
parser = argparse.ArgumentParser(
    description="Recompute five registered files from frozen match and market inputs"
)
parser.add_argument("output", type=Path)
parser.add_argument("--seven-only", action="store_true", help="Rebuild only the seven-league comparison (center default)")
registered_strategy_inputs.add_source(parser)
args = parser.parse_args()
seven_only = args.seven_only or args.center_publication is not None


def compare(reference, actual, checksum=None):
    a = (reference.read_bytes() if checksum is None else
         registered_strategy_inputs.registered_file(reference, checksum, args.center_publication))
    if a != actual.read_bytes():
        raise ValueError("Recomputed output differs from its frozen reference: " + reference.name)
    return {
        "file": reference.relative_to(project).as_posix(),
        "sha256": sha256(a).hexdigest(),
        "bytes": len(a),
    }


summary = {
    "at_utc": datetime.now(UTC).isoformat(),
    "python": sys.version.split()[0],
    "replays": {},
}
with tempfile.TemporaryDirectory() as temp:
    loc = Path(temp)
    source = root / "europe-football"
    shutil.copyfile(source / "compare.py", loc / "compare.py")
    (loc / "comparison-inputs.json.gz").write_bytes(registered_strategy_inputs.load("seven", args.center_publication))
    proc = subprocess.run(
        [sys.executable, "-B", str(loc / "compare.py"), "score"],
        capture_output=True,
        check=True,
    )
    readback = json.loads((loc / "summary.json").read_text())["leagues"]
    summary["replays"]["seven_domestic_20261119"] = {
        "exit_code": proc.returncode,
        "outputs": [compare(source / "summary.json", loc / "summary.json",
                            "cbed42762971f55bcdbd4a44a4c022808b83540006632c59a726247423573388")],
        "fixture_count_by_market": {
            scope: sum(l[scope]["n"] for l in readback.values())
            for scope in ("1X2", "O2.5")
        },
        "per_league": {
            league: {
                kind: {
                    "n": v["n"],
                    "blocks": v["blocks"],
                    "logloss": v["logloss"],
                    "recalib_vs_market": v["paired"]["recalibrated_minus_market"],
                }
                for kind, v in d.items()
            }
            for league, d in readback.items()
        },
    }
if not seven_only:
    with tempfile.TemporaryDirectory() as temp:
        loc = Path(temp)
        source = root / "new-soccer"
        shutil.copyfile(source / "frozen_parameters.json", loc / "frozen_parameters.json")
        proc = subprocess.run(
            [
                sys.executable,
                "-B",
                str(source / "backtest.py"),
                "score",
                "--data",
                str(source / "frozen-inputs"),
                "--output",
                str(loc),
            ],
            capture_output=True,
            check=True,
        )
        computed = json.loads((loc / "metrics.json").read_text())
        selected = [
            r for r in computed if r["market"] == "1x2" and r["cohort"] == "matched"
        ]
        summary["replays"]["five_archived_20261119"] = {
            "exit_code": proc.returncode,
            "outputs": [
                compare(source / name, loc / name)
                for name in (
                    "holdout_predictions.csv",
                    "metrics.csv",
                    "metrics.json",
                    "outcome_metrics.csv",
                )
            ],
            "all_fixtures": sum(x["all_holdout_n"] for x in selected),
            "market_paired_1x2": sum(x["n"] for x in selected),
        }
dest = args.output
with dest.open("x", encoding="utf-8") as stream:
    stream.write(
        json.dumps(summary, ensure_ascii=False, sort_keys=True, indent=2) + "\n"
    )
seven = summary["replays"]["seven_domestic_20261119"]["fixture_count_by_market"]
if seven_only:
    print(seven)
else:
    print(seven, summary["replays"]["five_archived_20261119"]["all_fixtures"])
