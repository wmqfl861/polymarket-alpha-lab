"""Replay the registered OPT-5 football candidate, with no production dependencies."""

from datetime import datetime, timedelta
import gzip
from hashlib import sha256
import json
from pathlib import Path
from statistics import fmean

from tools.analysis import sports_forward_scores as scoring
from tools.analysis import sports_market_benchmarks as benchmarks
from tools.historical_replay import football_opponent_ratings as model

ROOT = Path(__file__).resolve().parents[2]
RESEARCH = ROOT / "docs/paper-sim/research"
EVIDENCE = RESEARCH / "phase-zero-20261128/opt5"
HISTORY = RESEARCH / "sports-historical-20261128/new-five-fixtures.json.gz"


def grade(rows):
    """Evaluate every predictor on exactly these games and the same market baseline."""
    metric = {}
    for name in ("old", "candidate", "bet365"):
        brier = fmean(sum((r[name][j] - int(j == r["result"])) ** 2 for j in range(3)) for r in rows)
        slopes, joint = [], []
        for j in range(3):
            probability = [r[name][j] for r in rows]
            outcome = [int(r["result"] == j) for r in rows]
            beta, se = scoring.AUDIT["logistic"]([[scoring.AUDIT["logit"](p)] for p in probability], outcome)
            slopes.append({"slope": beta[1], "standard_error": se[1]})
            if name != "bet365":
                joint.append(scoring.joint_coefficient(
                    [{"model_probability": p, "market_probability": r["bet365"][j], "outcome": y}
                     for p, r, y in zip(probability, rows, outcome, strict=True)]
                ))
        metric[name] = {"brier": brier, "calibration_by_home_draw_away": slopes}
        if name != "bet365":
            metric[name]["model_coefficient_given_bet365_by_home_draw_away"] = joint
    gap = metric["old"]["brier"] - metric["bet365"]["brier"]
    new_gap = metric["candidate"]["brier"] - metric["bet365"]["brier"]
    calibration = metric["candidate"]["calibration_by_home_draw_away"]
    joint = metric["candidate"]["model_coefficient_given_bet365_by_home_draw_away"]
    return {
        "common_fixtures": len(rows), "scores": metric,
        "old_brier_gap": gap, "candidate_brier_gap": new_gap,
        "relative_gap_reduction": 1 - new_gap / gap if gap > 0 else None,
        "targets": {"home_and_away_calibration_0_9_to_1_1": all(0.9 <= calibration[j]["slope"] <= 1.1 for j in (0, 2)),
                    "brier_gap_at_least_halved": gap > 0 and new_gap <= gap / 2,
                    "all_three_joint_model_coefficients_nonnegative": all(x is not None and x >= 0 for x in joint)},
    }


def replay():
    packed = (EVIDENCE / "inputs.json.gz").read_bytes()
    names = EVIDENCE / "sources.json"
    inputs = json.loads(gzip.decompress(packed))
    if inputs["source_manifest_sha256"] != sha256(names.read_bytes()).hexdigest():
        raise ValueError("Research source index mismatch")
    reference = json.loads(gzip.decompress(HISTORY.read_bytes()))
    frozen = {(r["league"], r["fixture_id"]): r for r in reference["reconstructed_rows"]}
    cases, leagues, coverage = [], {}, {}
    for league, cohort in sorted(inputs["leagues"].items()):
        first, second, target = cohort["seasons"]
        warmup = first["games"] + second["games"]
        if max(r["kickoff"] for r in warmup) >= min(r["kickoff"] for r in target["games"]):
            raise ValueError("Warmup and evaluation seasons overlap")
        history = warmup + target["games"]
        target_games = {game["fixture_id"]: game for game in target["games"]}
        group, by_cutoff = [], {}
        coverage[league] = {
            "seasons": [{k: v for k, v in season.items() if k != "games"} | {"included": len(season["games"])}
                        for season in cohort["seasons"]],
            "old_model_and_average_quote": len(cohort["evaluations"]),
            "all_bet365_sides_missing_or_incomplete": 0,
        }
        for item in cohort["evaluations"]:
            if item["bet365_decimal"] is None:
                coverage[league]["all_bet365_sides_missing_or_incomplete"] += 1
                continue
            identity = item["fixture_id"]
            game = target_games[identity]
            old = frozen[league, identity]
            cutoff = datetime.fromisoformat(old["reconstruction_cutoff"])
            if (old["score"] != game["score"]
                    or cutoff + timedelta(minutes=30) != datetime.fromisoformat(game["kickoff"])):
                raise ValueError("Frozen fixture or prediction time mismatch")
            if cutoff not in by_cutoff:
                by_cutoff[cutoff] = model.league_ratings(history, cutoff)
            ratings = by_cutoff[cutoff]
            h, a = game["score"]
            sample = {"league": league, "fixture_id": identity, "kickoff": game["kickoff"],
                      "result": 0 if h > a else 1 if h == a else 2,
                      "training_fixtures": ratings[-1], "estimated_league_home_goals": ratings[0],
                      "estimated_league_away_goals": ratings[1],
                      "old": old["probabilities"]["match_winner"],
                      "candidate": model.probabilities(ratings, game["home"], game["away"]),
                      "bet365": benchmarks.power_probabilities(item["bet365_decimal"])}
            group.append(sample)
        coverage[league]["matched"] = len(group)
        coverage[league]["training_games_at_first_scored_fixture"] = min(r["training_fixtures"] for r in group)
        leagues[league] = grade(group)
        cases.extend(group)
    cases.sort(key=lambda row: (row["league"], row["kickoff"], row["fixture_id"]))
    reference_scores = json.loads((EVIDENCE.parent / "bet365-scores.json").read_bytes())["benchmarks"]
    combined = grade(cases)
    for league, report in [("all", combined), *leagues.items()]:
        published = reference_scores[league]["match_winner"]
        if (report["common_fixtures"] != published["bet365_n"] or any(
                abs(report["scores"][field]["brier"] - published["scores"][prior]["brier"]) > 1e-12
                for field, prior in (("old", "model"), ("bet365", "bet365_power")))):
            raise ValueError("Frozen same-fixture benchmark was not reproduced")
    summary = {"schema": "opt5-opponent-adjusted-poisson-v1", "source_sha256": sha256(names.read_bytes()).hexdigest(),
               "input_sha256": sha256(packed).hexdigest(), "old_fixture_export_sha256": sha256(HISTORY.read_bytes()).hexdigest(),
               "all_leagues": combined, "individual_leagues": leagues, "coverage": coverage,
               "predictions_sha256": sha256(encoded(cases)).hexdigest()}
    return cases, summary


def encoded(value):
    return (json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True, allow_nan=False) + "\n").encode()


if __name__ == "__main__":
    import argparse
    import sys

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--predictions", type=Path, help="Write the exact per-game predictions to this file")
    args = parser.parse_args()
    rows, summary = replay()
    if args.predictions:
        args.predictions.write_bytes(encoded(rows))
    sys.stdout.buffer.write(encoded(summary))
