"""Check that the OPT-15 holdout ledger extends a published ledger without edits."""

import argparse
from datetime import UTC, datetime
from hashlib import sha256
import json
from math import isclose
from pathlib import Path
import re

from tools.historical_replay.football_development_sources import REGISTER

INITIAL_DIGEST = "3121bb4dfd9c70a4a34608695c2c895c10928a9df968ddb6515e28d4768b659b"
LEDGER = REGISTER / "holdout-ledger.jsonl"
DEVELOPMENT_COVERAGE = REGISTER.parents[1] / "recheck-20261201" / "opt15-coverage-v2.json"
TARGETS = ("home_and_away_calibration_0_9_to_1_1", "brier_gap_at_least_halved",
           "all_three_joint_model_coefficients_nonnegative")


def artifact(root, ref):
    path = (root / ref["path"]).resolve()
    if not path.is_relative_to(root.resolve()) or sha256(path.read_bytes()).hexdigest() != ref["sha256"]:
        raise ValueError("Missing or changed registered result artifact")
    return path


def passed(report):
    # Verify the actual pooled numbers as well as the recorded decision.
    summary = report["all_leagues"]
    model = summary["scores"]["candidate"]
    slopes = model["calibration_by_home_draw_away"]
    joint = model["model_coefficient_given_bet365_by_home_draw_away"]
    gap, candidate_gap = summary["old_brier_gap"], summary["candidate_brier_gap"]
    coverage = json.loads(DEVELOPMENT_COVERAGE.read_bytes())
    market_brier = summary["scores"]["bet365"]["brier"]
    paired_gaps_agree = (isclose(gap, summary["scores"]["old"]["brier"] - market_brier, abs_tol=1e-15)
                         and isclose(candidate_gap, model["brier"] - market_brier, abs_tol=1e-15))
    return (report["sample"] == coverage["schema"] and report["corpus_sha256"] == coverage["corpus_sha256"]
            and summary["common_fixtures"] > 0 and paired_gaps_agree
            and len(slopes) == 3 and all(0.9 <= slopes[i]["slope"] <= 1.1 for i in (0, 2))
            and gap > 0 and candidate_gap <= gap / 2
            and len(joint) == 3 and all(x is not None and x >= 0 for x in joint)
            and all(summary["targets"].get(key) is True for key in TARGETS))


def validate(previous, current, root=REGISTER):
    if not current.startswith(previous) or not current.endswith(b"\n"):
        raise ValueError("Existing ledger bytes must be preserved")
    lines = current.splitlines(keepends=True)
    if sha256(b"".join(lines[:2])).hexdigest() != INITIAL_DIGEST:
        raise ValueError("The two published historical results changed")
    initial = [json.loads(line)["candidate"] for line in lines[:2]]
    reservations, completed = {}, set(initial)
    examined = set()
    for number, line in enumerate(lines[2:], 3):
        event = json.loads(line)
        candidate = event["candidate"]
        if event["sequence"] != number or not isinstance(candidate, str) or not candidate.strip():
            raise ValueError("Invalid ledger sequence or candidate")
        at = datetime.fromisoformat(event["at_utc"])
        if at.tzinfo is None or at.utcoffset() != UTC.utcoffset(at):
            raise ValueError("Ledger event requires a UTC time")
        if candidate in completed:
            raise ValueError("A completed holdout candidate cannot be evaluated again")
        if event["event"] == "reserved":
            digest = event["candidate_sha256"]
            if candidate in reservations or digest in examined or not re.fullmatch("[a-f0-9]{64}", digest):
                raise ValueError("Duplicate or invalid candidate reservation")
            report = json.loads(artifact(root, event["development_report"]).read_bytes())
            if report["candidate_sha256"] != digest or not passed(report):
                raise ValueError("Matching development result did not pass all three targets")
            reservations[candidate] = (at, digest)
            examined.add(digest)
        elif event["event"] in ("finished", "interrupted"):
            if candidate not in reservations:
                raise ValueError("Holdout result was never reserved")
            first, digest = reservations[candidate]
            if at < first or event["candidate_sha256"] != digest:
                raise ValueError("Holdout result differs from its frozen reservation")
            artifact(root, event["result"])
            if event["event"] == "finished":
                completed.add(candidate)
        else:
            raise ValueError("Unknown holdout event")
    return len(lines)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--previous", type=Path, required=True,
                        help="Published ledger before this addition (for example from git show)")
    args = parser.parse_args()
    print(f"verified_ledger_records={validate(args.previous.read_bytes(), LEDGER.read_bytes())}")
