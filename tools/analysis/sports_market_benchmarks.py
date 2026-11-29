"""Reproduce the OPT-3 two closing-market benchmarks on the frozen five-league sample.

Run from the project root with python -m tools.analysis.sports_market_benchmarks.
The capture subcommand reads the original registered bytes in managed PostgreSQL.
The report and source-quality subcommands reproduce the original comparison and the
publisher-warning sensitivity offline from the same frozen extract.
"""
from __future__ import annotations

import argparse
import gzip
import json
import math
import runpy
from collections import defaultdict
from contextlib import closing
from datetime import date, datetime
from hashlib import sha256
from pathlib import Path
from statistics import fmean

ROOT = Path(__file__).resolve().parents[2]
HISTORY = ROOT / "docs/paper-sim/research/sports-historical-20261128"
AUDITOR = ROOT / "docs/handoffs/2026-11-28-validation-review/evidence/independent_backtest_analysis.py"
FIELDS = {
    "match_winner": ("PSCH", "PSCD", "PSCA"),
    "total_2_5": ("PC>2.5", "PC<2.5"),
}


def archived(name):
    return json.loads(gzip.decompress((HISTORY / name).read_bytes()))


def closing_odds(row, fields):
    try:
        values = [float(row[key]) for key in fields]
    except (ValueError, TypeError, KeyError):
        return None
    if not all(math.isfinite(x) and x > 1 for x in values):
        return None
    return values


def power_probabilities(prices):
    """Find the unique k > 0 with sum((1 / odds) ** k) == 1."""
    inverse = [1 / price for price in prices]
    if len(inverse) < 2 or any(not 0 < p < 1 for p in inverse):
        raise ValueError("Invalid decimal odds")
    lower, upper = 0.0, 1.0
    while sum(p**upper for p in inverse) > 1:
        upper *= 2
    for _ in range(64):
        middle = (lower + upper) / 2
        if sum(p**middle for p in inverse) > 1:
            lower = middle
        else:
            upper = middle
    return [p ** ((lower + upper) / 2) for p in inverse]


def capture(research_checkout):
    from polymarket_alpha_lab.papersim.store_psycopg import connect_managed
    from tools.historical_replay import new_five

    manifest = archived("new-five-sources.json.gz")
    fixtures = archived("new-five-fixtures.json.gz")["reconstructed_rows"]
    indexed = {(r["league"], r["fixture_id"]): r for r in fixtures}
    data = []
    if len(indexed) != len(fixtures):
        raise ValueError("Duplicated fixture identity")
    with closing(connect_managed(research_checkout)) as conn, conn.transaction():
        conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
        get, seen = new_five.raw_loader(conn, manifest)
        for league in new_five.LEAGUES:
            book = new_five.odds_rows(get, league)
            for game in new_five.calendars(get, league):
                frozen = indexed.get((league, game.fixture_id))
                if frozen is None:
                    continue
                if game.kickoff != datetime.fromisoformat(frozen["kickoff"]) or list(game.score) != frozen["score"]:
                    raise ValueError(f"Calendar and fixture disagree: {game.fixture_id}")
                published, status, offset = new_five.compare_quotes(league, game, book)
                if (status != "matched" or published != frozen["archived_bookmaker_close"]
                        or offset != frozen["bookmaker_utc_minute_offset"]):
                    raise ValueError(f"Original market comparison disagrees: {game.fixture_id}")
                key = (game.kickoff.date(), new_five.normalized(league, game.home_name),
                       new_five.normalized(league, game.away_name))
                row = book[key]
                data.append({"league": league, "fixture_id": game.fixture_id,
                             "pinnacle_closing_decimal": {family: closing_odds(row, fields)
                                                         for family, fields in FIELDS.items()}})
    if len(data) != len(indexed) or len({(r["league"], r["fixture_id"]) for r in data}) != len(indexed):
        raise ValueError("Capture does not cover the complete original fixture set")
    return {"source_sha256": {x["name"]: x["sha256"] for x in manifest["inputs"] if x["name"] in seen},
            "fixtures_sha256": sha256((HISTORY / "new-five-fixtures.json.gz").read_bytes()).hexdigest(),
            "quote_fields": FIELDS, "rows": sorted(data, key=lambda r: (r["league"], r["fixture_id"]))}


def scores(rows, family, index, logistic, logit):
    if not rows:
        return None
    probabilities = [row[index] for row in rows]
    hits = [row[3] for row in rows]
    # The historical total uses one binary event, and the winner the three-class sum.
    dimensions = (0,) if family == "total_2_5" else (0, 1, 2)
    brier = fmean(sum((p[j] - int(hit == j))**2 for j in dimensions)
                  for p, hit in zip(probabilities, hits, strict=True))
    deltas = []
    for j in dimensions:
        beta, se = logistic([[logit(p[j])] for p in probabilities], [int(hit == j) for hit in hits])
        deltas.append({"slope": beta[1], "slope_minus_one": beta[1] - 1, "standard_error": se[1]})
    return {"brier": brier, "log_loss": fmean(-math.log(p[y]) for p, y in zip(probabilities, hits, strict=True)),
            "calibration": deltas}


def paired_cases(extract):
    """Apply the same frozen fixture, price, outcome and sample checks to both reports."""
    reference = archived("new-five-fixtures.json.gz")["reconstructed_rows"]
    quotes = {(r["league"], r["fixture_id"]): r["pinnacle_closing_decimal"] for r in extract["rows"]}
    fixture_keys = {(r["league"], r["fixture_id"]) for r in reference}
    if (extract["fixtures_sha256"] != sha256((HISTORY / "new-five-fixtures.json.gz").read_bytes()).hexdigest()
            or len(quotes) != len(extract["rows"]) or set(quotes) != fixture_keys):
        raise ValueError("Quote extract identity mismatch")
    for row in reference:
        league, fixture = row["league"], row["fixture_id"]
        home, away = row["score"]
        game_date = datetime.fromisoformat(row["kickoff"]).date()
        for family in FIELDS:
            model = row["probabilities"].get(family)
            average = row["archived_bookmaker_close"].get(family)
            if model is None or average is None:
                continue
            raw = quotes[league, fixture][family]
            alternate = power_probabilities(raw) if raw else None
            winner = (0 if home > away else 2 if home < away else 1)
            if family == "total_2_5":
                winner = int(home + away < 3)
            yield league, fixture, game_date, family, (model, average, alternate, winner)


def report(extract):
    auditor = runpy.run_path(str(AUDITOR))
    groups = defaultdict(list)
    gaps = []
    for league, fixture, _, family, case in paired_cases(extract):
        if case[2] is None:
            gaps.append({"league": league, "fixture_id": fixture, "market": family})
        for key in (league, "all"):
            groups[key, family].append(case)
    result = {}
    for league in ["all", *sorted({league for league, _ in groups} - {"all"})]:
        result[league] = {}
        for family in FIELDS:
            original = groups[league, family]
            common = [row for row in original if row[2] is not None]
            entry = {"published_n": len(original), "paired_n": len(common), "missing_single_book": len(original) - len(common)}
            for scope, sample, labels in (("original", original, ["model", "average_proportional"]),
                                          ("paired", common, ["model", "average_proportional", "pinnacle_power"])):
                entry[scope] = {label: scores(sample, family, i, auditor["logistic"], auditor["logit"])
                                for i, label in enumerate(labels)}
                if sample:
                    for label in labels[1:]:
                        market = entry[scope][label]
                        model = entry[scope]["model"]
                        market["model_minus_market_brier"] = model["brier"] - market["brier"]
                        market["model_minus_market_log_loss"] = model["log_loss"] - market["log_loss"]
            result[league][family] = entry
    if (len(groups["all", "match_winner"]), len(groups["all", "total_2_5"])) != (1225, 998):
        raise ValueError("The historical denominators changed")
    return {"benchmarks": result, "missing_single_book": gaps,
            "calibration_axis": {"match_winner": ["home", "draw", "away"], "total_2_5": ["over"]}}


def source_quality(extract):
    """Describe availability relative to the publisher's dated feed warning on the frozen sample."""
    warning = date(2025, 7, 23)
    counts = {}
    earlier = defaultdict(list)
    fixture_ids = defaultdict(list)
    for league, fixture, day, family, case in paired_cases(extract):
        state = "missing" if case[2] is None else "quoted"
        period = "before_notice" if day < warning else "since_notice"
        for key in (league, "all"):
            by_market = counts.setdefault(key, {})
            by_period = by_market.setdefault(family, {})
            entry = by_period.setdefault(period, {"quoted": 0, "missing": 0})
            entry[state] += 1
        if state == "quoted" and day < warning:
            earlier[family].append(case)
            fixture_ids[family].append([league, fixture])
    auditor = runpy.run_path(str(AUDITOR))
    sensitivity = {}
    labels = ("model", "average_proportional", "pinnacle_power")
    for family in FIELDS:
        sample = earlier[family]
        sensitivity[family] = {
            "fixture_ids": sorted(fixture_ids[family]),
            "paired_n": len(sample),
            "scores": {label: scores(sample, family, i, auditor["logistic"], auditor["logit"])
                       for i, label in enumerate(labels)},
        }
    return {"league_market_counts": counts, "before_notice_sensitivity": sensitivity,
            "warning_start_inclusive": warning.isoformat(), "quote_timestamps_available": False}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_subparsers(dest="mode", required=True)
    capture_parser = modes.add_parser("capture")
    capture_parser.add_argument("research_checkout", type=Path)
    for name in ("report", "source-quality"):
        modes.add_parser(name).add_argument("extract", type=Path)
    args = parser.parse_args()
    if args.mode == "capture":
        data = capture(args.research_checkout)
    else:
        extract = json.loads(gzip.decompress(args.extract.read_bytes()))
        data = report(extract) if args.mode == "report" else source_quality(extract)
    print(json.dumps(data, ensure_ascii=False, allow_nan=False, indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
