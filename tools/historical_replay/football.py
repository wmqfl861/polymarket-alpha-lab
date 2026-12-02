"""Replay a dated football export against registered history in a read-only transaction."""

import argparse
import gzip
import importlib
import json
import sys
from datetime import datetime
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parents[2]
if not __package__:
    sys.path.insert(0, str(ROOT))
from tools.historical_replay import football_registered_inputs, registered_strategy_inputs

PUBLISHED = ROOT / "docs/paper-sim/research/sports-historical-20261128"
EXPORTS = {
    "domestic": ("football-seven-domestic-replay.json.gz", "read_at_utc"),
    "registered": ("football-five-registered-replay.json.gz", "read_at_utc"),
    "prematch": ("football-genuine-pregame.json.gz", "read_at_utc"),
    "totals": ("football-totals-calibration-replay.json", "as_of"),
    "gaps": ("football-registered-gap-diagnostic.json", "as_of_utc"),
}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("group", choices=EXPORTS)
    parser.add_argument("runtime", type=Path, help="Restored release scripts directory")
    parser.add_argument("output", type=Path, help="Directory for new outputs")
    parser.add_argument(
        "--book-dir", type=Path, help="Five sealed closing-price CSVs for totals"
    )
    parser.add_argument("--training-only", action="store_true",
                        help="Verify the five registered pre-holdout training inputs through the ordinary center reader")
    default_source = object()
    registered_strategy_inputs.add_source(parser, default=default_source)
    args = parser.parse_args()
    if args.center_publication is default_source:
        args.center_publication = (football_registered_inputs.PUBLICATION if args.group == "registered"
                                   else registered_strategy_inputs.PUBLICATION)
    if args.training_only:
        if args.group != "registered" or args.center_publication is None:
            parser.error("--training-only uses the separate registered center training publication")
        training = football_registered_inputs.load(args.center_publication)
        args.output.mkdir(parents=True, exist_ok=True)
        target = args.output / "football-five-registered-training.json"
        with target.open("x", encoding="utf-8") as stream:
            json.dump(training.receipt, stream, ensure_ascii=False, sort_keys=True, indent=2)
            stream.write("\n")
        print(f"{training.receipt['matches']} registered training matches verified")
        return
    if args.group == "totals" and args.book_dir is None:
        parser.error("totals needs --book-dir")
    if args.group in ("domestic", "totals"):
        with TemporaryDirectory() as temporary:
            comparison = Path(temporary) / "comparison-inputs.json.gz"
            comparison.write_bytes(registered_strategy_inputs.load("seven", args.center_publication))
            return replay(args, comparison)
    if args.group != "registered" and args.center_publication not in (None, registered_strategy_inputs.PUBLICATION):
        parser.error("--center-publication applies to the domestic and totals comparison input")
    return replay(args)


def replay(args, comparison=None):
    sys.path.insert(0, str(args.runtime.resolve()))
    module = importlib.import_module("tools.historical_replay.football_registered" if args.group == "registered"
                                     else "football_" + args.group)
    # The portable runtime release carries only its own files. Its registered
    # project code and historical model inputs live in this checkout.
    archive = ROOT / "docs/paper-sim/research/league-admission-20261119"
    if args.group in ("domestic", "totals"):
        module.study.PROJECT = ROOT
        module.study.totals.ARCHIVE = comparison or (archive / "europe-football/comparison-inputs.json.gz")
    elif args.group == "registered":
        module.study.ARCHIVE = archive / "new-soccer"

    file, time_field = EXPORTS[args.group]
    if comparison is not None and args.group == "domestic":
        checksums = {name: digest for digest, name in
                     (line.split(maxsplit=1) for line in (PUBLISHED / "MANIFEST.sha256").read_text().splitlines())}
        reference = registered_strategy_inputs.registered_file(PUBLISHED / file, checksums[file], args.center_publication)
    else:
        reference = (PUBLISHED / file).read_bytes()
    previous = json.loads(
        gzip.decompress(reference) if file.endswith(".gz") else reference
    )
    # read_at is the original query cutoff, never a substitute for source data.
    cutoff = datetime.fromisoformat(previous[time_field])
    args.output.mkdir(parents=True, exist_ok=True)
    if args.group == "totals":
        result = module.replay(cutoff, args.book_dir)
    elif args.group == "registered":
        history_digests = {
            code: row["history_sha256"] for code, row in previous["leagues"].items()
        }
        training = (football_registered_inputs.load(args.center_publication)
                    if args.center_publication is not None else None)
        result = module.replay(cutoff, history_digests, training=training)
    else:
        result = module.replay(cutoff)
    encoded = (
        json.dumps(result, ensure_ascii=False, sort_keys=True, indent=2) + "\n"
    ).encode()
    payload = gzip.compress(encoded, 9, mtime=0) if file.endswith(".gz") else encoded
    with (args.output / file).open("xb") as dest:
        dest.write(payload)
    print(f"{sha256(payload).hexdigest()}  {file}")
    if payload != reference:
        different = sorted(
            key
            for key in previous.keys() | result.keys()
            if previous.get(key) != result.get(key)
        )
        raise SystemExit("Different top-level fields: " + ", ".join(different))


if __name__ == "__main__":
    main()
