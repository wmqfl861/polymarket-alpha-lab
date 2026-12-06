"""Score the registered English Premier League replay from its five sealed season files."""

import argparse
import csv
import gzip
import json
import math
from contextlib import closing
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from io import StringIO
from itertools import groupby, permutations
from pathlib import Path
from statistics import fmean
from zoneinfo import ZoneInfo

from polymarket_alpha_lab.papersim import snapshots, soccer_model, store_psycopg as pg
from tools.analysis.sports_history_resampling import mean_summary
from tools.analysis.sports_market_benchmarks import closing_odds
from tools.historical_replay.football_opponent_ratings import league_ratings
from tools.historical_replay.shared_history_reader import HistoryReader


RESEARCH = Path(__file__).resolve().parents[2] / "docs/paper-sim/research/epl-history-20261201"
SEASONS = ("2122", "2223", "2324", "2425", "2526")
LONDON = ZoneInfo("Europe/London")
RESULT_LAG = timedelta(hours=48)
FIELDS = {"over_2_5": ("AvgC>2.5", "AvgC<2.5"), "winner": ("AvgCH", "AvgCD", "AvgCA")}


def closing_probabilities(row):
    result = {}
    for market, fields in FIELDS.items():
        odds = closing_odds(row, fields)
        if odds is None:
            result[market] = None
        else:
            inverse = [1 / value for value in odds]
            total = sum(inverse)
            result[market] = [p / total for p in inverse]
    return result


def regulation_games(code, body, *, with_closing=False):
    reader = csv.DictReader(StringIO(body.decode("utf-8-sig")))
    required = {"Div", "Date", "Time", "HomeTeam", "AwayTeam", "FTHG", "FTAG", "FTR"}
    if with_closing:
        required.update(*FIELDS.values())
    if not required.issubset(reader.fieldnames or ()):
        raise ValueError(f"Missing registered fields in {code}")
    if len(reader.fieldnames) != len(set(reader.fieldnames)):
        raise ValueError(f"Duplicate CSV columns in {code}")
    for row in reader:
        local = datetime.strptime(f"{row['Date']} {row['Time']}", "%d/%m/%Y %H:%M").replace(tzinfo=LONDON)
        home, away = row["HomeTeam"].strip(), row["AwayTeam"].strip()
        h, a = int(row["FTHG"]), int(row["FTAG"])
        year = local.year if local.month >= 7 else local.year - 1
        if (row["Div"] != "E0" or year != 2000 + int(code[:2]) or min(h, a) < 0 or not home or not away
                or row["FTR"] != ("H" if h > a else "D" if h == a else "A")):
            raise ValueError(f"Invalid fixture in {code}: {home} vs {away}")
        game = {"season": code, "kickoff": local.astimezone(UTC).isoformat(), "home": home, "away": away, "score": [h, a]}
        if with_closing:
            game["close"] = closing_probabilities(row)
        yield game


def season_games(code, body):
    games = list(regulation_games(code, body, with_closing=True))
    pairs = {(g["home"], g["away"]) for g in games}
    teams = {club for pair in pairs for club in pair}
    if len(games) != 380 or len(teams) != 20 or pairs != set(permutations(teams, 2)):
        raise ValueError(f"Incomplete or duplicate home/away fixtures in {code}")
    return sorted(games, key=lambda g: (g["kickoff"], g["home"], g["away"]))


CENTER_DATASET = "alpha-football-data-history"
CENTER_VERSION = "20261201T234000Z-r2"
CENTER_MANIFEST = "5ac3385f9bac11584eae72a71b1a2c9e23aa22cb8e69d19457282da1ea8e8a46"


def central_season_bytes(reader, sources):
    publication = reader.manifest(CENTER_DATASET, CENTER_VERSION, CENTER_MANIFEST)
    selected = {}
    for code, source in sources.items():
        observation = "research/" + source["receipt_sha256"]
        matches = [entry for entry in publication["files"] if entry["receipt_id"] == observation]
        if (len(matches) != 1 or matches[0]["sha256"] != source["sha256"]
                or matches[0]["bytes"] != source["bytes"] or matches[0]["publisher_received_at"] != source["received_at"]):
            raise ValueError(f"Center observation differs from the registered source for {code}")
        selected[code] = matches[0]
    bodies = reader.read(publication, selected.values())
    return {code: bodies[entry["path"]] for code, entry in selected.items()}


def load_seasons(manifest, *, csv_dir=None, conn=None, reader=None):
    if set(manifest) != set(SEASONS):
        raise ValueError("Expected the five registered seasons")
    central = central_season_bytes(reader, manifest) if reader is not None else None
    seasons = {}
    for code in SEASONS:
        source = manifest[code]
        if source["url"] != f"https://football-data.co.uk/mmz4281/{code}/E0.csv":
            raise ValueError(f"Unexpected source for {code}")
        if central is not None:
            # These five acquisition receipts use the publisher's canonical compact JSON.
            registered = {key: value for key, value in source.items() if key != "receipt_sha256"}
            receipt_bytes = json.dumps(registered, sort_keys=True, separators=(",", ":")).encode()
            if sha256(receipt_bytes).hexdigest() != source["receipt_sha256"]:
                raise ValueError(f"Source receipt mismatch for {code}")
            body = central[code]
        elif csv_dir is None:
            receipt = snapshots.read_snapshot(conn, source["receipt_sha256"])
            expected = {k: v for k, v in source.items() if k != "receipt_sha256"}
            if (not receipt or receipt["kind"] != "epl_score_replay_csv_receipt" or receipt["source"] != source["url"]
                    or sha256(receipt["content"]).hexdigest() != source["receipt_sha256"]
                    or json.loads(receipt["content"]) != expected):
                raise ValueError(f"Source receipt mismatch for {code}")
            raw = snapshots.read_snapshot(conn, source["sha256"])
            if raw is None:
                raise ValueError(f"Missing original for {code}")
            body = raw["content"]
        else:
            body = (csv_dir / f"{code}-E0.csv").read_bytes()
        if len(body) != source["bytes"] or sha256(body).hexdigest() != source["sha256"]:
            raise ValueError(f"Changed season file for {code}")
        seasons[code] = season_games(code, body)
    return seasons


def probabilities(home_rate, away_rate):
    grid = soccer_model.variant_outputs(home_rate, away_rate)
    over = soccer_model.over_probability(grid, 2.5)
    return {"over_2_5": [over, 1 - over], "winner": [grid.home_win, grid.draw, grid.away_win]}


def forecast_season(warmup, targets):
    # Only admitted scorelines enter the fit. All fixtures at a kickoff share one fit.
    targets = sorted(targets, key=lambda g: (g["kickoff"], g["home"], g["away"]))
    history = [{k: game[k] for k in ("kickoff", "home", "away", "score")} for game in (*warmup, *targets)]
    history.sort(key=lambda g: g["kickoff"])
    eligible = 0
    cases = []
    for kickoff, together in groupby(targets, key=lambda g: g["kickoff"]):
        cutoff = datetime.fromisoformat(kickoff) - timedelta(hours=1)
        limit = (cutoff - RESULT_LAG).isoformat()
        while eligible < len(history) and history[eligible]["kickoff"] <= limit:
            eligible += 1
        home_rate, away_rate, attack, defense, count = league_ratings(history[:eligible], cutoff)
        if count != eligible:
            raise ValueError("Training prefix disagrees with the model clock")
        baseline = probabilities(home_rate, away_rate)
        for game in together:
            home, away = game["home"], game["away"]
            team = probabilities(home_rate * attack.get(home, 1.0) * defense.get(away, 1.0),
                                 away_rate * attack.get(away, 1.0) * defense.get(home, 1.0))
            cases.append({**game, "cutoff": cutoff.isoformat(), "training_count": count,
                          "last_training_kickoff": history[eligible - 1]["kickoff"], "league": baseline, "team": team})
    return cases


def scores(p, outcome):
    if len(p) == 2:
        brier = (p[0] - int(outcome == 0)) ** 2
    else:
        brier = sum((v - int(i == outcome)) ** 2 for i, v in enumerate(p))
    return {"brier": brier, "log_loss": -math.log(p[outcome])}


def summarize(cases, market):
    rows = []
    for game in cases:
        home, away = game["score"]
        winner = 0 if home > away else 1 if home == away else 2
        outcome = int(home + away < 3) if market == "over_2_5" else winner
        week = datetime.fromisoformat(game["kickoff"]).isocalendar()[:2]
        row = {name: scores(game[name][market], outcome) for name in ("team", "league", "close")
               if game[name][market] is not None}
        rows.append((week, row))
    common = [(w, r) for w, r in rows if "close" in r]

    def means(sample, names):
        return {name: {metric: fmean(r[name][metric] for _, r in sample) for metric in ("brier", "log_loss")}
                for name in names} if sample else {}

    def difference(sample, comparator):
        return mean_summary([(w, r["team"]["brier"] - r[comparator]["brier"]) for w, r in sample])

    report = {"fixtures": len(rows), "market_paired": len(common), "missing_market": len(rows) - len(common),
              "all": means(rows, ("team", "league")), "paired": means(common, ("team", "league", "close")),
              "team_minus_league": difference(rows, "league"), "team_minus_close": difference(common, "close")}
    if market == "over_2_5":
        report["all_over_rate"] = {name: fmean(g[name][market][0] for g in cases) for name in ("team", "league")}
        report["all_over_rate"]["observed"] = fmean(sum(g["score"]) > 2.5 for g in cases)
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    origin = parser.add_mutually_exclusive_group()
    origin.add_argument("--center", action="store_true", help="use the pinned center archive (default)")
    origin.add_argument("--study-root", type=Path, help="managed research instance with registered sources")
    origin.add_argument("--csv-dir", type=Path, help="verified publisher originals named SEASON-E0.csv (e.g. 2122-E0.csv)")
    parser.add_argument("--predictions", type=Path, help="export gzip-compressed per-game predictions")
    args = parser.parse_args()
    manifest_file = (RESEARCH / "sources.json").read_bytes()
    manifest = json.loads(manifest_file)
    if args.study_root is not None:
        with closing(pg.connect_managed(args.study_root.resolve())) as conn, pg.d1_read_view(conn):
            seasons = load_seasons(manifest, conn=conn)
    elif args.csv_dir is not None:
        seasons = load_seasons(manifest, csv_dir=args.csv_dir)
    else:
        seasons = load_seasons(manifest, reader=HistoryReader())
    groups = {}
    for i in range(2, len(SEASONS)):
        groups[SEASONS[i]] = forecast_season(seasons[SEASONS[i - 2]] + seasons[SEASONS[i - 1]], seasons[SEASONS[i]])
    cases = [game for group in groups.values() for game in group]
    raw = (json.dumps(cases, sort_keys=True, separators=(",", ":"), allow_nan=False) + "\n").encode()
    if args.predictions:
        args.predictions.write_bytes(gzip.compress(raw, mtime=0))
    results = {scope: {market: summarize(group, market) for market in FIELDS}
               for scope, group in {**groups, "all": cases}.items()}
    print(json.dumps({"source_manifest_sha256": sha256(manifest_file).hexdigest(),
                      "predictions_uncompressed_sha256": sha256(raw).hexdigest(), "results": results},
                     sort_keys=True, indent=2, allow_nan=False))


if __name__ == "__main__":
    main()
