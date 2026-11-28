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
root = project / "docs/paper-sim/research/league-admission-20261119"
parser = argparse.ArgumentParser(
    description="Recompute five registered files from frozen match and market inputs"
)
parser.add_argument("output", type=Path)
args = parser.parse_args()


def compare(reference, actual):
    a = reference.read_bytes()
    assert a == actual.read_bytes(), reference.name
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
    for name in ("compare.py", "comparison-inputs.json.gz"):
        shutil.copyfile(source / name, loc / name)
    proc = subprocess.run(
        [sys.executable, "-B", str(loc / "compare.py"), "score"],
        capture_output=True,
        check=True,
    )
    readback = json.loads((loc / "summary.json").read_text())["leagues"]
    summary["replays"]["seven_domestic_20261119"] = {
        "exit_code": proc.returncode,
        "outputs": [compare(source / "summary.json", loc / "summary.json")],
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
print(
    summary["replays"]["seven_domestic_20261119"]["fixture_count_by_market"],
    summary["replays"]["five_archived_20261119"]["all_fixtures"],
)
