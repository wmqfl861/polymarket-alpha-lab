"""Count each named closing source on the two published OPT-3 football denominators."""

import argparse
from collections import Counter, defaultdict
from datetime import datetime
import gzip
from hashlib import sha256
import json
from pathlib import Path
import re
import runpy
from statistics import fmean
from types import SimpleNamespace

from tools.analysis import sports_market_benchmarks as benchmarks
from tools.analysis.sports_market_benchmarks import closing_odds
from tools.historical_replay import new_five


HISTORY = Path(__file__).resolve().parents[2] / "docs/paper-sim/research/sports-historical-20261128"
WINNER = "match_winner"
TOTAL = "total_2_5"
SIDES = {WINNER: ("H", "D", "A"), TOTAL: (">2.5", "<2.5")}
# Names and abbreviations come from the archived Football-Data field definitions.
SOURCES = {
    "B365": "Bet365", "BFD": "Betfred", "BMGM": "BetMGM", "BV": "BetVictor",
    "BW": "Bet&Win", "CL": "Coral", "LB": "Ladbrokes", "PS": "Pinnacle",
    "BFE": "Betfair Exchange",
}


def frozen(name):
    return json.loads(gzip.decompress((HISTORY / name).read_bytes()))


def register_csv(directory, manifest):
    sources = {}
    for record in manifest["inputs"]:
        name = record["name"]
        if not name.startswith("csv-"):
            continue
        packed = directory / (name + ".json.gz")
        raw = gzip.decompress(packed.read_bytes()) if packed.is_file() else (directory / (name + ".csv")).read_bytes()
        if len(raw) != record["bytes"] or sha256(raw).hexdigest() != record["sha256"]:
            raise ValueError(f"Registered CSV does not match: {name}")
        sources[name] = raw, datetime.fromisoformat(record["received_utc"])
    if len(sources) != 5:
        raise ValueError("Expected the five registered Football-Data CSVs")
    return sources


def mapped_rows(league, fixtures, source):
    by_day = defaultdict(list)
    for csv_key, row in source.items():
        by_day[csv_key[0]].append((csv_key, row))
    used = set()
    for fixture in fixtures:
        kickoff = datetime.fromisoformat(fixture["kickoff"])
        matches = []
        for csv_key, row in by_day[kickoff.date()]:
            game = SimpleNamespace(
                kickoff=kickoff, score=tuple(fixture["score"]),
                home_name=row.get("HomeTeam") or row["Home"], away_name=row.get("AwayTeam") or row["Away"],
            )
            average, status, offset = new_five.compare_quotes(league, game, source)
            if (status == "matched" and offset == fixture["bookmaker_utc_minute_offset"]
                    and average == fixture["archived_bookmaker_close"]):
                matches.append((csv_key, row))
        if len(matches) != 1 or matches[0][0] in used:
            raise ValueError(f"Frozen fixture has no unique CSV match: {league} {fixture['fixture_id']}")
        csv_key, row = matches[0]
        used.add(csv_key)
        yield fixture, csv_key, row


def closing_columns(family, source):
    # Football-Data uses PSCH/PSCD/PSCA and PC>2.5/PC<2.5.
    stem = "P" if source == "PS" and family == TOTAL else source
    return tuple(stem + "C" + side for side in SIDES[family])


def registered_inputs(directory):
    csv_sources = register_csv(directory, frozen("new-five-sources.json.gz"))
    fixture_export = frozen("new-five-fixtures.json.gz")
    fixtures = defaultdict(list)
    for row in fixture_export["reconstructed_rows"]:
        fixtures[row["league"]].append(row)
    if set(fixtures) != set(new_five.LEAGUES):
        raise ValueError("Unexpected frozen league set")
    return csv_sources, fixtures


def measure(directory):
    csv_sources, fixtures = registered_inputs(directory)
    scope = defaultdict(Counter)
    totals = {family: Counter() for family in SIDES}
    coverage = {family: {name: Counter() for name in SOURCES} for family in SIDES}
    overlap = {family: Counter() for family in SIDES}
    crosswalk = []
    for league in sorted(fixtures):
        source = new_five.odds_rows(csv_sources.__getitem__, league)
        headers = set(next(iter(source.values())))
        # Treat the exchange separately in reporting, and keep Avg/Max out of all named-company counts.
        known = {field for family in SIDES for name in SOURCES for field in closing_columns(family, name)}
        actual = {h for h in headers if h and re.fullmatch(r".+C(?:[HDA]|[<>]2\.5)", h) and not h.startswith(("Max", "Avg"))}
        if actual - known or {h for h in headers if h and ("date" in h.lower() or "time" in h.lower())} != {"Date", "Time"}:
            raise ValueError("Closing or timestamp fields need review")
        for fixture, key, raw in mapped_rows(league, fixtures[league], source):
            crosswalk.append([league, fixture["fixture_id"], key[0].isoformat(), *key[1:]])
            for family in SIDES:
                if fixture["probabilities"].get(family) is None or fixture["archived_bookmaker_close"].get(family) is None:
                    continue
                scope[league][family] += 1
                available = {
                    name for name in SOURCES
                    if closing_odds(raw, closing_columns(family, name)) is not None
                }
                for name in available:
                    coverage[family][name][league] += 1
                    totals[family][name] += 1
                shared = sorted(available & {"B365", "PS"})
                overlap[family]["+".join(shared) or "neither"] += 1
    counts = {f: sum(c[f] for c in scope.values()) for f in SIDES}
    unique_ids = {(row[0], row[1]) for row in crosswalk}
    if len(crosswalk) != len(unique_ids) or (len(crosswalk), counts[WINNER], counts[TOTAL]) != (1289, 1225, 998):
        raise ValueError("Frozen fixture or scoring denominators disagree")
    frozen_mapping = json.dumps(sorted(crosswalk), ensure_ascii=False, separators=(",", ":")).encode()
    return {
        "matched_fixture_count": len(crosswalk), "fixture_to_csv_key_sha256": sha256(frozen_mapping).hexdigest(),
        "csv_source_sha256": {key: sha256(raw).hexdigest() for key, (raw, _) in sorted(csv_sources.items())},
        "eligible_fixtures": counts,
        "bet365_pinnacle_presence": {f: {k: overlap[f][k] for k in ("B365", "PS", "B365+PS", "neither")} for f in SIDES},
        "eligible_by_league": {lg: {f: scope[lg][f] for f in SIDES} for lg in sorted(fixtures)},
        "sources": {
            name: {
                "label": label, "type": "exchange" if name == "BFE" else "bookmaker",
                "independent_low_margin_status": "unknown", "verifiable_individual_last_quote_times": 0,
                "complete_closes": {f: totals[f][name] for f in SIDES},
                "complete_by_league": {lg: {f: coverage[f][name][lg] for f in SIDES} for lg in sorted(fixtures)},
            } for name, label in SOURCES.items()
        },
    }


def compare_bet365(directory):
    """Score the frozen predictions on complete, single-company Bet365 prices."""
    csv_sources, fixtures = registered_inputs(directory)
    pinnacle_archive = HISTORY.parent / "phase-zero-20261128" / "closing-odds.json.gz"
    extract = json.loads(gzip.decompress(pinnacle_archive.read_bytes()))
    original = {(league, fixture, family): case for league, fixture, _, family, case in benchmarks.paired_cases(extract)}
    counts = Counter()
    rows = defaultdict(list)
    margins = defaultdict(list)
    shared_margins = defaultdict(list)
    for league, games in fixtures.items():
        source = new_five.odds_rows(csv_sources.__getitem__, league)
        for fixture, _, csv_row in mapped_rows(league, games, source):
            for family in SIDES:
                case = original.pop((league, fixture["fixture_id"], family), None)
                if case is None:
                    continue
                model, average, pinnacle_probabilities, winner = case
                groups = [(league, family), ("all", family)]
                counts.update(groups)
                bet365 = closing_odds(csv_row, closing_columns(family, "B365"))
                if bet365 is None:
                    continue
                fair = benchmarks.power_probabilities(bet365)
                margin = sum(1 / odd for odd in bet365) - 1
                pinnacle = closing_odds(csv_row, closing_columns(family, "PS"))
                archived_fair = benchmarks.power_probabilities(pinnacle) if pinnacle else None
                if archived_fair != pinnacle_probabilities:
                    raise ValueError(f"Pinnacle extract disagrees with CSV for {league} {fixture['fixture_id']}")
                pinnacle_margin = sum(1 / odd for odd in pinnacle) - 1 if pinnacle else None
                for group in groups:
                    rows[group].append((model, average, fair, winner))
                    margins[group].append(margin)
                    if pinnacle_margin is not None:
                        shared_margins[group].append((margin, pinnacle_margin))
    if original:
        raise ValueError("Published benchmark contains unmatched fixtures")

    auditor = runpy.run_path(str(benchmarks.AUDITOR))
    results = {}
    for league in ["all", *sorted(fixtures)]:
        results[league] = {}
        for family in SIDES:
            group = (league, family)
            sample = rows[group]
            shared = shared_margins[group]
            results[league][family] = {
                "published_n": counts[group], "bet365_n": len(sample),
                "scores": {name: benchmarks.scores(sample, family, i, auditor["logistic"], auditor["logit"])
                           for i, name in enumerate(("model", "average_proportional", "bet365_power"))},
                "bet365_mean_overround": fmean(margins[group]) if sample else None,
                "common_with_pinnacle_n": len(shared),
                "common_bet365_mean_overround": fmean(b for b, _ in shared) if shared else None,
                "common_pinnacle_mean_overround": fmean(p for _, p in shared) if shared else None,
            }
    return {
        "benchmarks": results,
        "csv_source_sha256": {name: sha256(raw).hexdigest() for name, (raw, _) in csv_sources.items()},
        "fixtures_sha256": extract["fixtures_sha256"],
        "pinnacle_extract_sha256": sha256(pinnacle_archive.read_bytes()).hexdigest(),
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("csv_directory", type=Path, help="Directory of the five registered csv-CODE.csv or csv-CODE.json.gz originals")
    parser.add_argument("--bet365-scores", action="store_true", help="Report matched scores, calibration and observed overround")
    args = parser.parse_args()
    report = compare_bet365(args.csv_directory) if args.bet365_scores else measure(args.csv_directory)
    print(json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True))
