"""Replay official European basketball seasons, or reproduce the frozen local multi-league export."""

from __future__ import annotations

import argparse
import csv
import gzip
import hashlib
import importlib.util
import json
import math
import re
import sys
from collections import Counter, defaultdict
from datetime import date, timedelta
from pathlib import Path
from statistics import fmean

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
if not __package__:
    sys.path.insert(0, str(ROOT))
PUBLISHED = ROOT / "docs/paper-sim/research/sports-historical-20261128"
SRC = ROOT / "docs/paper-sim/research/league-admission-20261119"
EU = SRC / "europe-basketball"
NBA = SRC / "nba"
TERMINAL = (
    ROOT / "docs/paper-sim/design/optimizer-phase1/2026-11-25/nba-v2-terminal.json"
)
SNAP = PUBLISHED / "basketball-observations.json.gz"
SCOPES = PUBLISHED / "basketball-contract-scopes.json"


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


PINS = {
    "basketball_models.py": "9eb1da9dc2e56ae41ea69f65070c1139b47e8f42244b7e71ac7c034f2cf9fc5b",
    "basketball_nba_ratings.py": "5bec2bef181c0d39dca34ed6197e071b3aa56b3c55c4c5830a75d804f972152e",
    "basketball_nba_ratings_replay.py": "bd6ccb6973d95773bc23685ae81973ebabc262b3450285fad38379de3bbf6f87",
    "basketball_college.py": "15ac365fe02a9765f1ffa977d9c1f8a193ba167c99b82c40d254422ebe34eaa5",
}


def csv_rows(path):
    with path.open(encoding="utf8", newline="") as source:
        return list(csv.DictReader(source))


def slim(row, keys):
    return {key: row[key] for key in keys if key in row}


def proper(probs, labels):
    if not probs:
        return {"n": 0, "brier": None, "log_loss": None, "accuracy": None}
    assert (
        len(probs) == len(labels)
        and all(0 < p < 1 for p in probs)
        and all(y in (0, 1) for y in labels)
    )
    return {
        "n": len(probs),
        "brier": fmean((p - y) ** 2 for p, y in zip(probs, labels)),
        "log_loss": fmean(-math.log(p if y else 1 - p) for p, y in zip(probs, labels)),
        "accuracy": fmean(
            (p > 0.5) == bool(y) if p != 0.5 else 0.5 for p, y in zip(probs, labels)
        ),
    }


def bounds(rows, field):
    return [min(r[field] for r in rows), max(r[field] for r in rows)] if rows else None


def grouped(rows, fields):
    groups = defaultdict(list)
    for row in rows:
        groups[tuple(row[k] for k in fields)].append(row)
    return sorted(groups.items())


def game_scores(rows):
    scores = {}
    for variant in ("baseline", "candidate"):
        finals = [int(r["final_home"]) > int(r["final_away"]) for r in rows]
        scores[variant] = proper([float(r[f"{variant}_p_home"]) for r in rows], finals)
        if rows:
            scores[variant]["total_mae"] = fmean(
                abs(
                    float(r[f"{variant}_total"])
                    - int(r["final_home"])
                    - int(r["final_away"])
                )
                for r in rows
            )
            scores[variant]["margin_mae"] = fmean(
                abs(
                    float(r[f"{variant}_margin"])
                    - int(r["final_home"])
                    + int(r["final_away"])
                )
                for r in rows
            )
    return {"date_range": bounds(rows, "date"), "games": len(rows), **scores}


def market_scores(rows):
    return {
        f"{name}": proper(
            [float(r[col]) for r in rows], [int(float(r["actual"])) for r in rows]
        )
        for name, col in (
            ("baseline", "baseline_p"),
            ("candidate", "candidate_p"),
            ("market", "market_p"),
        )
    }


def european(snapshot, models):
    if importlib.util.find_spec("requests") is None:
        sys.path.append("/usr/lib/python3/dist-packages")
    spec = importlib.util.spec_from_file_location(
        "euro_verify", EU / "verify_outputs.py"
    )
    verifier = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(verifier)
    verified = {
        "archive_members": verifier.check_frozen_archive(EU),
        **verifier.check_rows(EU),
    }
    rows = csv_rows(EU / "game_predictions.csv")
    prices = csv_rows(EU / "polymarket_market_replay.csv")
    strict = [r for r in prices if r["status"] == "matched price history"]
    game_result = [
        {"league": lg, "split": period, **game_scores(batch)}
        for (lg, period), batch in grouped(rows, ("league", "split"))
    ]
    contract_result = [
        {
            "league": lg,
            "split": period,
            "market_kind": kind,
            "date_range": bounds(batch, "date"),
            "contracts": len(batch),
            **market_scores(batch),
        }
        for (lg, period, kind), batch in grouped(strict, ("league", "split", "market"))
    ]
    proxy = []
    for filename in (
        "sportsbook_closing_moneyline_comparison.csv",
        "sportsbook_france_pro_b_timed_totals.csv",
    ):
        for (lg, period, kind), batch in grouped(
            csv_rows(EU / filename), ("league", "split", "market")
        ):
            proxy.append(
                {
                    "league": lg,
                    "split": period,
                    "market_kind": kind,
                    "file": filename,
                    "games": len(batch),
                    "date_range": bounds(batch, "date"),
                    **market_scores(batch),
                }
            )
    # The archive cutoff is 19 November 00:00 UTC. Listed results below were acquired later and never become forward forecasts.
    cutoff = models.stamp("2026-11-19T00:00:00Z")
    extra = []
    for code, games in snapshot["europe"].items():
        archived = models.euro_archive(code)
        current = {g["id"]: g for g in games if g["state"] == "final"}
        history = archived + list(current.values())
        conflict = False
        if code == "bkbbl":
            history, conflict = models._bbl_history(
                archived, snapshot["bbl_training"]["fixtures"] + list(current.values())
            )
        extension = [
            g
            for g in current.values()
            if cutoff <= models.stamp(g["kickoff"]) <= models.stamp(snapshot["read_at"])
        ]
        batch = []
        for target in extension:
            if conflict:
                continue
            tip = models.stamp(target["kickoff"])
            info = {"league": code, "id": target["id"], "kickoff": target["kickoff"]}
            official = slim(
                target,
                [
                    "provider",
                    "id",
                    "home_id",
                    "away_id",
                    "home_code",
                    "away_code",
                    "neutral",
                    "season_year",
                    "kickoff",
                ],
            )
            pred = models._euro_forecast(
                info,
                official,
                [x for x in history if x["id"] != target["id"]],
                tip - timedelta(minutes=30),
            )
            if pred is None:
                continue
            assert (
                models.stamp(pred["training_cutoff"]) < tip
                and max(models.stamp(pred["training_cutoff"]), cutoff) <= tip
            )
            row = {
                "date": tip.date().isoformat(),
                "final_home": target["home_score"],
                "final_away": target["away_score"],
            }
            for i, v in enumerate(("baseline", "candidate")):
                row.update(
                    {
                        f"{v}_p_home": pred["moneyline"][i],
                        f"{v}_margin": pred["distributions"][i][0],
                        f"{v}_total": pred["distributions"][i][2],
                    }
                )
            batch.append(row)
        extra.append(
            {
                "league": models.EURO_LEAGUES[code],
                "available_finals_after_archive": len(extension),
                "history_conflict": conflict,
                "reconstructed_without_at_time_feed_snapshot": True,
                **game_scores(batch),
            }
        )
    return {
        "verified_archive": verified,
        "archived_score_replay": game_result,
        "strict_archived_prices": contract_result,
        "sportsbook_proxies": proxy,
        "post_archive_score_only": extra,
    }


def ncaa(snapshot, models, college):
    assert digest(college.FROZEN_SCORES) == college.FROZEN_SHA256
    assets = college._frozen_scores()
    for league, seasons in college.SOURCES.items():
        for season, expected in seasons.items():
            assert assets[f"{league}:{season}"]["source_sha256"] == expected
    rows = snapshot["college_rows"]
    result = {}
    for lg in college.LEAGUES:
        selected = [r for r in rows if r["league"] == lg]
        final = {}
        pairs = {}
        prices = set()
        for r in selected:
            key = r["official_id"], r["kickoff"]
            tip = models.stamp(r["kickoff"])
            observed = models.stamp(r["observed_at"])
            assert observed < tip and date.fromisoformat(
                r["ratings_through"]
            ) < college.season_day(tip)
            if r["priced"]:
                prices.add(key)
            if r["state"] != "final":
                continue
            won = int(r["home_score"] > r["away_score"])
            final.setdefault(key, (float(r["home_probability"]), won))
            if (
                r["market_state"] == "verified"
                and r["price"] is not None
                and r["model_at_price"] is not None
            ):
                pt = models.stamp(r["price_at"])
                assert tip - timedelta(minutes=30) <= pt < tip - timedelta(minutes=20)
                p, q = float(r["model_at_price"]), float(r["price"])
                assert 0 < p < 1 and 0 < q < 1
                if key not in pairs or pt < pairs[key][0]:
                    pairs[key] = (pt, p, q, won)
        all_scores = proper(
            [p for p, y in final.values()], [y for p, y in final.values()]
        )
        pair_model = proper(
            [p for t, p, q, y in pairs.values()], [y for t, p, q, y in pairs.values()]
        )
        pair_market = proper(
            [q for t, p, q, y in pairs.values()], [y for t, p, q, y in pairs.values()]
        )
        api = snapshot["college_live_metrics_check"][lg]
        for mine, theirs in (
            (all_scores, api["discovery"]),
            (pair_model, api["strict_T30_model"]),
            (pair_market, api["strict_T30_market"]),
        ):
            assert mine["n"] == theirs["games"] and (
                not mine["n"]
                or all(
                    math.isclose(mine[k], theirs[k], abs_tol=1e-12)
                    for k in ("brier", "accuracy", "log_loss")
                )
            )
        val = college.build(lg)["validation"]
        held = college.archive_games(lg, 2026)
        current = college.archive_games(lg, college.SEASON)

        def day_bounds(games):
            return [min(games), max(games)]

        result[lg] = {
            "version": college.VERSION,
            "frozen_score_only": val,
            "heldout_range": day_bounds([v[0] for v in held.values()]),
            "current_range": day_bounds(
                [
                    v[0]
                    for v in current.values()
                    if college.season_day(models.stamp(v[0])) <= college.SEED_THROUGH
                ]
            ),
            "prospective": {
                "forecast_revisions": len(selected),
                "priced_fixtures": len(prices),
                "final_kickoff_range": day_bounds([k[1] for k in final])
                if final
                else None,
                "strict_kickoff_range": day_bounds([k[1] for k in pairs])
                if pairs
                else None,
                "all_settled": all_scores,
                "strict_model": pair_model,
                "strict_market": pair_market,
            },
        }
    return result


def nba(snapshot, models, nbaproof, nov23_sources):
    archived = csv_rows(NBA / "predictions.csv")
    report = {}
    report["historical_fixed_models"] = [
        nbaproof._replay(season, archived) for season in ("2025-26", "2026-27")
    ]
    cache = snapshot["nba_cache"]
    report["rolling_fixed_models"] = nbaproof._replay("2026-27", archived, cache)
    # A separate 19 November exploratory column exists. Only its designated held-out games are scored.
    exploratory = []
    for (season, source, kind), batch in grouped(
        [
            r
            for r in archived
            if r["split"] == "holdout"
            and r["p_optimized"]
            and r["outcome"] in ("0", "1")
        ],
        ("season", "source", "market"),
    ):
        ys = [int(r["outcome"]) for r in batch]
        market = [r for r in batch if r["p_market"]]
        scores = {
            "baseline": proper([float(r["p_baseline"]) for r in batch], ys),
            "archived_optimized": proper([float(r["p_optimized"]) for r in batch], ys),
        }
        if market:
            assert len(batch) == len(market)
            scores["market"] = proper([float(r["p_market"]) for r in market], ys)
        exploratory.append(
            {
                "season": season,
                "source_class": source,
                "market_kind": kind,
                "date_range_et": bounds(batch, "date_et"),
                **scores,
            }
        )
    report["archived_exploratory_spec_same_heldout_rows"] = exploratory
    terms = {}
    for season in ("2025-26", "2026-27"):
        file = NBA / f"pm-{season}.json.gz"
        payload = json.loads(gzip.decompress(file.read_bytes()))
        total = [
            r["quotes"]["total"]["settlement"]
            for r in payload["rows"]
            if "total" in r["quotes"]
        ]
        d = [x["description"] for x in total]
        assert all(isinstance(x, str) and x.strip() for x in d)
        terms[season] = {
            "retrieved_at": payload["retrieved_at"],
            "total_descriptions": len(d),
            "descriptions_mention_overtime_or_OT": sum(
                bool(re.search(r"over\s*time|\bOT\b", line, re.IGNORECASE))
                for line in d
            ),
            "normalized_scopes": dict(Counter(x["scope"] for x in total)),
        }
    report["archived_total_wording"] = terms
    grouped_evidence = []
    for (phase, kind, scope), batch in grouped(
        snapshot["nba_forward_game_scopes"], ("phase", "kind", "scope")
    ):
        grouped_evidence.append(
            {
                "window": phase,
                "market": kind,
                "settlement_scope": scope,
                "unique_fixture_kickoffs": len(
                    {(r["fixture_key"], r["kickoff"]) for r in batch}
                ),
                "kickoff_range": bounds(batch, "kickoff"),
            }
        )
    report["observed_pregame_direct_and_priced_scopes"] = grouped_evidence
    rolling_evidence = []
    for name in ("nba_strict_pm", "nba_diagnostic_pm"):
        counts = Counter(
            (kind, quote.get("settlement_scope"))
            for value in cache[name].values()
            for kind, quote in value.items()
        )
        rolling_evidence.extend(
            {"capture_set": name, "market": kind, "scope": scope, "games": count}
            for (kind, scope), count in sorted(counts.items())
        )
    report["rolling_price_archive_scopes"] = rolling_evidence
    if nov23_sources.is_file():
        raw = json.loads(gzip.decompress(nov23_sources.read_bytes()))
        records = [
            x["raw"]
            for x in raw["raw_contracts"].values()
            if x["raw"].get("slug", "").startswith("nba-")
        ]
        captured = models.stamp(raw["captured_at"])
        report["additional_raw_contract_check"] = {
            "retrieved_at": raw["captured_at"],
            "raw_NBA_markets": dict(Counter(x["sportsMarketType"] for x in records)),
            "raw_NBA_totals_observed_before_kickoff": sum(
                x.get("sportsMarketType") == "totals"
                and bool((t := models.stamp(x.get("gameStartTime"))) and t > captured)
                for x in records
            ),
        }
    unique = {}
    for r in snapshot["nba_forward_home_records"]:
        tip = models.stamp(r["kickoff"])
        captured = models.stamp(r["captured_at"])
        assert models.stamp(r["settled_at"]) > tip
        assert (
            tip - timedelta(minutes=30)
            <= models.stamp(r["started_at"])
            <= captured
            < tip - timedelta(minutes=20)
        )
        assert (
            models.stamp(r["price_at"]) <= captured
            and r["model_version"] == models.NBA_VERSION
        )
        assert r["home_score"] != r["away_score"] and int(
            r["home_score"] > r["away_score"]
        ) == r["payout"] == int(r["result"] == "win")
        if r["candidate"] is not None:
            assert (
                models.stamp(r["candidate_input_cutoff"])
                <= models.stamp(r["candidate_observed"])
                <= captured
            )
        if r["baseline"] is None or r["market"] is None:
            continue
        key = r["fixture_key"], r["kickoff"]
        prev = unique.setdefault(key, r)
        assert (r["home_score"], r["away_score"]) == (
            prev["home_score"],
            prev["away_score"],
        )
    natural = {}
    for key in ("baseline", "candidate"):
        common = [r for r in unique.values() if r[key] is not None]
        ys = [int(r["payout"]) for r in common]
        natural[key] = {
            "kickoff_range": bounds(common, "kickoff"),
            "model": proper([r[key] for r in common], ys),
            "market": proper([r["market"] for r in common], ys),
            "mad": fmean(abs(r[key] - r["market"]) for r in common) if common else None,
        }
    report["prospective_strict_T30_home_side"] = natural
    report["paper_eligibility_snapshot"] = {
        "approved_families": snapshot["approved_families"],
        "approved_families_by_model": snapshot["approved_families_by_model"],
    }
    official = json.loads(TERMINAL.read_bytes())
    report["sealed_optimizer_not_rerun"] = {
        "run": official["optimization_id"],
        "attempt": official["attempt_telemetry"]["terminal_attempt"],
        "started_at": official["started"]["occurred_at"],
        "trials": official["physical_and_holdout_counts"]["completed_trials"],
        "holdout_callbacks": official["physical_and_holdout_counts"][
            "holdout_callbacks"
        ],
        "outcome": official["outcome"],
    }
    return report


def full_replay(runtime, college_scores, nov23_sources, dest):
    runtime = runtime.resolve()
    for module, expected in PINS.items():
        if digest(runtime / module) != expected:
            raise ValueError("Restored runtime research module mismatch: " + module)
    sys.path[0:0] = [str(runtime), str(EU)]
    college = importlib.import_module("basketball_college")
    models = importlib.import_module("basketball_models")
    nbaproof = importlib.import_module("basketball_nba_ratings_replay")
    if (
        digest(nov23_sources)
        != "663f0995c88297ef7046b7958520dc735425e5fcd4d2b93e0e27164514607116"
    ):
        raise ValueError("November 23 source digest mismatch")
    college.FROZEN_SCORES = college_scores
    snap = json.loads(gzip.decompress(SNAP.read_bytes()))
    scope_proof = json.loads(SCOPES.read_bytes())
    assert all(
        models.stamp(row["kickoff"]) - timedelta(minutes=30)
        >= models.stamp(scope_proof["registered_at"])
        for row in snap["nba_forward_home_records"]
    )
    doc = {
        "format": "historical-basketball-v1",
        "snapshot_read_at": snap["read_at"],
        "basketball_cache_as_of": snap["nba_cache"]["research_report"]["observed_at"],
        "basketball_forward": snap["forward_status"],
        "nba": nba(snap, models, nbaproof, nov23_sources),
        "ncaa": ncaa(snap, models, college),
        "europe": european(snap, models),
    }
    doc["nba"]["pregame_scope_audit"] = scope_proof
    with dest.open("x", encoding="utf-8") as stream:
        stream.write(
            json.dumps(
                doc, indent=2, sort_keys=True, allow_nan=False, ensure_ascii=False
            )
            + "\n"
        )
    if dest.read_bytes() != (PUBLISHED / "basketball.json").read_bytes():
        raise SystemExit("Basketball export differs from publication")
    print(f"{digest(dest)}  basketball.json")


def main(argv=None):
    from tools.historical_replay import basketball_official, registered_strategy_inputs

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("paths", type=Path, nargs="+",
                        help="Output file, or four legacy paths: runtime, college scores, November source and output")
    automatic = object()
    registered_strategy_inputs.add_source(parser, automatic)
    args = parser.parse_args(argv)
    if len(args.paths) == 4:
        if args.center_publication is automatic or args.center_publication is None:
            return full_replay(*args.paths)
        parser.error("The four-path export requires the original archives")
    if len(args.paths) != 1:
        parser.error("Specify one output for the European baseline or four paths for the full original export")
    publication = basketball_official.PUBLICATION if args.center_publication is automatic else args.center_publication
    document = basketball_official.replay(publication)
    dest, = args.paths
    with dest.open("x", encoding="utf-8") as stream:
        json.dump(document, stream, ensure_ascii=False, indent=2, sort_keys=True, allow_nan=False)
        stream.write("\n")
    print(f"{digest(dest)}  {dest.name}")


if __name__ == "__main__":
    sys.dont_write_bytecode = True
    main()
