"""Rescore the WP-P5 archived, time-ordered UEFA fits without launching its optimizer."""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from hashlib import sha256
from pathlib import Path
from statistics import mean

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from polymarket_alpha_lab.papersim.league_strength import AWAY_HAIRCUT, KAPPA
from tools.historical_replay import european_cup_inputs as inputs
from tools.historical_replay import european_cup_scores as replay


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


def rescore(archive):
    sources, cache = archive.sources, archive.cache
    histories = {
        season: replay.load_histories(archive.files["big5_" + season + ".json"], season)
        for season, provider in sources.items()
        if provider == "fotmob"
    }
    matches, leagues, multipliers, observations, _, unresolved, _ = (
        replay.build_everything(
            archive.files["ucl_uel_results_3seasons.json"],
            sources,
            histories,
            replay.load_histories(archive.files["xg_understat_25.json"], "2025"),
        )
    )
    if unresolved:
        raise ValueError("Unmatched historical club identity")

    all_rows, by_season = [], {}
    model_check = None
    for season in replay.EVAL_SEASONS:
        eligible = replay.eval_matches_for(matches, season)
        prepared = replay.prepare_eval_rows(eligible, leagues, multipliers)
        expected = archive.expected_seasons[season]
        if len(prepared) != expected["n_eval"]:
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
    expected = archive.expected_pooled
    actual = replay.t_stats(all_rows, expected["label"])
    if actual != expected:
        raise ValueError("Archived pooled metrics did not reproduce")
    return {
        "research_only": True,
        "source_digests": archive.digests,
        "harness_sha256": inputs.ORIGINAL_HARNESS,
        "archived_report_sha256": archive.archived_report_sha256,
        "cache_config_hash": cache["config_hash"],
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


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path, nargs="?", help="legacy positional frozen archive directory")
    parser.add_argument("output", type=Path, help="new JSON report (center inputs by default)")
    parser.add_argument("--origin", type=Path, metavar="ARCHIVE", help="use the specified frozen local archive")
    args = parser.parse_args(argv)
    if args.archive is not None and args.origin is not None:
        parser.error("supply the archive once, using --origin or the legacy positional argument")
    origin = args.origin or args.archive
    if origin is None:
        try:
            archive = inputs.center_inputs()
        except OSError as exc:
            raise RuntimeError("Cannot run the shared-history reader for the WP-P5 replay") from exc
    else:
        label = f"frozen+haircut_{round(AWAY_HAIRCUT * 100):03d}"
        archive = inputs.origin_inputs(origin, replay.MIRROR, label, replay.EVAL_SEASONS)
    body = (json.dumps(rescore(archive), indent=2, sort_keys=True) + "\n").encode()
    if origin is None and sha256(body).hexdigest() != inputs.REFERENCE_SHA256:
        raise ValueError("Recomputed WP-P5 report differs from the pinned center benchmark")
    with args.output.open("xb") as stream:
        stream.write(body)


if __name__ == "__main__":
    main()
