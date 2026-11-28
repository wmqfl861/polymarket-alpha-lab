"""Rescore the WP-P5 archived, time-ordered UEFA fits without launching its optimizer."""

from __future__ import annotations

import argparse
import json
from collections import Counter
from hashlib import sha256
from pathlib import Path
from statistics import mean

import european_cup_scores as replay

from polymarket_alpha_lab.papersim.league_strength import AWAY_HAIRCUT, KAPPA

ORIGINAL_HARNESS = "e94a782dbdb9d2b765180b41145486b4d26c956cd0954fd6d99274476979011c"


def digest(path):
    return sha256(Path(path).read_bytes()).hexdigest()


def score(rows, column):
    result = {}
    for comp in sorted({row["comp"] for row in rows}):
        bucket = [row for row in rows if row["comp"] == comp]
        result[comp] = {
            "fixtures": len(bucket),
            "cross_league": sum(row["cross_league"] for row in bucket),
            "rps": mean(row["models"][column]["rps"] for row in bucket),
            "over25_brier": mean(row["models"][column]["over_brier"] for row in bucket),
        }
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    archived = json.loads((args.archive / "two_season_report.json").read_bytes())
    inputs = {}
    for original, receipt in archived["inputs"].items():
        name = Path(original).name
        # The registered absolute paths are advisory. A copied archive may
        # store the same input by its basename in the provided directory.
        paths = (args.archive / name, replay.MIRROR / name, Path(original))
        file = next(
            (p for p in paths if p.is_file() and digest(p) == receipt["sha256"]), None
        )
        if file is None:
            raise ValueError("WP-P5 archived input missing or changed: " + name)
        inputs[name] = file
    sources = archived["protocol"]["season_source_map"]
    # The original cache key identifies its archived harness, source map and
    # input bytes. It is independent of the location of the replay program.
    identity = {"sources": sources, "extra": "full", "harness": ORIGINAL_HARNESS}
    hasher = sha256(json.dumps(identity, sort_keys=True).encode())
    names = ["ucl_uel_results_3seasons.json", "xg_understat_25.json"]
    names.extend(
        "big5_" + year + ".json"
        for year in ("2023", "2024", "2025")
        if sources.get(year) == "fotmob"
    )
    for name in names:
        hasher.update(digest(inputs[name]).encode())
    config_hash = hasher.hexdigest()
    cache = json.loads(
        (args.archive / f"day_cache_{config_hash[:16]}.json").read_bytes()
    )
    if cache["config_hash"] != config_hash:
        raise ValueError("WP-P5 fit cache identity mismatch")
    histories = {
        season: replay.load_histories(inputs["big5_" + season + ".json"], season)
        for season, provider in sources.items()
        if provider == "fotmob"
    }
    matches, leagues, multipliers, observations, _, unresolved, _ = (
        replay.build_everything(
            inputs["ucl_uel_results_3seasons.json"],
            sources,
            histories,
            replay.load_histories(inputs["xg_understat_25.json"], "2025"),
        )
    )
    if unresolved:
        raise ValueError("Unmatched historical club identity")

    all_rows, by_season = [], {}
    model_check = None
    label = f"frozen+haircut_{round(AWAY_HAIRCUT * 100):03d}"
    for season in replay.EVAL_SEASONS:
        eligible = replay.eval_matches_for(matches, season)
        prepared = replay.prepare_eval_rows(eligible, leagues, multipliers)
        if len(prepared) != archived["counts"][season]["n_eval"]:
            raise ValueError("Changed evaluation fixture count")
        daily = {}
        for day in sorted({row["day"] for row in prepared}):
            saved = cache["days"][day]
            prior = [row for row in observations if row["date"][:10] < day]
            if (
                len(prior) != saved["n_train"]
                or sum(row["adjusted"] for row in prior)
                != saved["n_train_adjusted_obs"]
            ):
                raise ValueError("Inconsistent fitting cutoff")
            daily[day] = dict(saved, train_obs=prior)
        first_day = replay.FIRST_EVAL_DAY[season]
        frozen = cache["days"]["frozen|" + first_day]
        if frozen["n_train"] != sum(
            row["date"][:10] < first_day for row in observations
        ):
            raise ValueError("Inconsistent start-of-season fit")
        rows = replay.eval_variant(
            prepared, daily, "frozen", frozen["kappa"], haircut=AWAY_HAIRCUT
        )
        expected = archived["seasons"][season]["variants"]["corrector_grid"][label]
        actual = replay.t_stats(rows, expected["label"])
        if actual != expected:
            raise ValueError("Archived per-season metrics did not reproduce")
        all_rows.extend(rows)
        by_season[season] = {
            "archive_metrics": actual,
            "by_competition": score(rows, "bridged_clamped25"),
            "by_competition_unbridged": score(rows, "unbridged"),
        }
        if season == "2025-26":
            if {key: round(val, 6) for key, val in frozen["kappa"].items()} != dict(
                KAPPA.kappa
            ):
                raise ValueError(
                    "Production strength table differs from selected vintage"
                )
            current = replay.eval_variant(
                prepared, daily, "frozen", dict(KAPPA.kappa), haircut=AWAY_HAIRCUT
            )
            cross = [row for row in current if row["cross_league"]]
            model_check = {
                "eligible_cross_league_fixtures": len(cross),
                "by_competition": score(cross, "bridged_clamped25"),
                "same_fixture_unbridged": score(cross, "unbridged"),
            }
    expected = archived["pooled"][label]
    actual = replay.t_stats(all_rows, expected["label"])
    if actual != expected:
        raise ValueError("Archived pooled metrics did not reproduce")
    output = {
        "research_only": True,
        "source_digests": {
            Path(p).name: row["sha256"] for p, row in archived["inputs"].items()
        },
        "harness_sha256": ORIGINAL_HARNESS,
        "archived_report_sha256": digest(args.archive / "two_season_report.json"),
        "cache_config_hash": config_hash,
        "fit_day_rule": "strictly earlier UTC day",
        "away_haircut": AWAY_HAIRCUT,
        "source_map": sources,
        "frozen_archive_reproduced": True,
        "season_total": len(all_rows),
        "fixtures_by_competition": dict(Counter(row["comp"] for row in all_rows)),
        "by_season": by_season,
        "pooled_archived_metrics": actual,
        "production_2025_26_parameters_cross_league": model_check,
        "market_price_comparison": None,
        "executable_fills": None,
        "limits": [
            "At least one Big Five club. No post-January knockout rounds in the frozen corpus.",
            "Full archive statistic uses season-specific preseason tables with its own bridge variant.",
            "Separate 2025/26 diagnostic uses shipped rounded strength table, clamp and haircut on cross-league fixtures. Haircut choice postdates the fixtures.",
            "Independent executable quotes, fees and contemporary team news are not supplied by this archive.",
        ],
    }
    with args.output.open("x", encoding="utf-8") as stream:
        stream.write(json.dumps(output, indent=2, sort_keys=True) + "\n")


if __name__ == "__main__":
    main()
