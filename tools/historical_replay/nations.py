"""Verify sealed optimizer evidence and score original international-football forecasts."""

import argparse
import json
from datetime import datetime
from hashlib import sha256
from math import isclose, log
from pathlib import Path
from statistics import mean


def read(path):
    return json.loads(path.read_bytes())


def fingerprint(path):
    return sha256(path.read_bytes()).hexdigest()


def check_cards(root):
    original = root / "docs/paper-sim/design/optimizer-phase1"
    projection = read(original / "2026-11-24/historical-scorecards-projection.json")
    pinned = original / "2026-11-25"
    manifest = read(pinned / "scorecard-readback.json")["files"]
    for name, receipt in manifest.items():
        card = pinned / name
        if (
            card.stat().st_size != receipt["bytes"]
            or fingerprint(card) != receipt["sha256"]
        ):
            raise ValueError("Sealed scorecard mismatch")
    runs = []
    for row in projection["runs"]:
        name = f"historical-run-{row['run_id']}-scorecard.json"
        if manifest[name]["sha256"] != row["original_scorecard_sha256"]:
            raise ValueError("Scorecard and origin disagree")
        runs.append({k: row[k] for k in ("run_id", "model", "outcome")})
    nba = read(pinned / "nba-v2-terminal.json")
    if (
        nba["canonical_scorecard"]["sha256"]
        != manifest["nba-v2-scorecard.json"]["sha256"]
    ):
        raise ValueError("NBA terminal disagrees with its scorecard")
    return {
        "verified_scorecards": manifest,
        "historical_runs": runs,
        "optimizer_invocations_in_this_analysis": 0,
        "last_nba_run": {
            "run_id": nba["optimization_id"],
            "outcome": nba["outcome"],
            "attempt": nba["terminal"]["attempt"],
            "started": nba["started"]["occurred_at"],
            "terminal": nba["terminal"]["occurred_at"],
            "completed_trials": nba["physical_and_holdout_counts"]["completed_trials"],
            "holdout_callbacks": nba["physical_and_holdout_counts"][
                "holdout_callbacks"
            ],
        },
    }


def score_nations(root, current, totals):
    filename = "docs/paper-sim/research/league-admission-20261119/europe-football/shadow-34-verified.json"
    shadow = read(root / filename)
    checked = set()
    scored = []
    for record in shadow["records"]:
        fixture = record["espn_event_id"]
        recorded = datetime.fromisoformat(record["recorded_utc"])
        kickoff = datetime.fromisoformat(record["kickoff"])
        if fixture in checked or recorded >= kickoff or not record["espn_confirmed"]:
            raise ValueError("Invalid historical paired fixture")
        checked.add(fixture)
        outcome = sum(record["scores_by_team"].values()) >= 3
        if outcome != record["o25_occurred"]:
            raise ValueError("Score label mismatch")
        metrics = {}
        for name, field in [
            ("model", "model_over25"),
            ("market", "market_over25_midpoint"),
        ]:
            p = record[field]
            loss = -log(p if outcome else 1 - p)
            if not isclose(loss, record[name + "_o25_log_loss"], abs_tol=1e-12):
                raise ValueError("Paired loss differs from the sealed row")
            metrics[name] = ((p - outcome) ** 2, loss)
        scored.append(metrics)
    odds = {
        name: {
            "brier": mean(row[name][0] for row in scored),
            "log_loss": mean(row[name][1] for row in scored),
        }
        for name in ("model", "market")
    }
    for name in odds:
        if not isclose(
            odds[name]["log_loss"],
            shadow["old_o25"][name + "_o25_log_loss"],
            abs_tol=1e-12,
        ):
            raise ValueError("Paired market score differs from the archive")
    replay = read(current)
    trial = read(totals)
    return {
        "fixed_model_walk_forward": {
            "research_snapshot_sha256": replay["gate_a"]["snapshot_sha256"],
            "snapshot_rebuilt_equal": replay["gate_a"]["rebuild_from_cache_equal"],
            "walk_forward": replay["walk_forward_info"],
            "gates_offline": replay["gates"],
            "uefa_nations_league": replay["unl_metrics"],
            "pooled": replay["pooled_metrics"],
            "self_check_samples": replay["self_check"]["samples"],
        },
        "matchup_total_replay": {
            k: trial[k]
            for k in (
                "paired_matches",
                "sample_dates",
                "baseline",
                "shadow",
                "outcomes_basis",
                "fixed_elo_slope_evidence",
            )
        },
        "matchup_total_snapshot_sha256": trial["snapshot"]["sha256"],
        "pregame_total_market": {
            "n_fixtures": len(checked),
            "lead_hours": shadow["market_pregame_lead_hours"],
            "source": filename,
            "source_sha256": fingerprint(root / filename),
            "scores": odds,
            "scope": "Historical pregame model and market midpoint. No claim to an executable price.",
        },
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("repo", type=Path)
    parser.add_argument("international_results", type=Path)
    parser.add_argument("totals_replay", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    result = {
        "optimizer": check_cards(args.repo),
        "national_teams": score_nations(
            args.repo, args.international_results, args.totals_replay
        ),
    }
    with args.output.open("x", encoding="utf-8") as stream:
        stream.write(json.dumps(result, indent=2, sort_keys=True) + "\n")
