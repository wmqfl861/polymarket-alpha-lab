"""Rebuild the OPT-15 development corpus. The replay holdout is never read."""

import argparse
from collections import Counter, defaultdict
from contextlib import closing
import csv
from datetime import datetime
import gzip
from hashlib import sha256
import io
import json
from pathlib import Path
import sys

from polymarket_alpha_lab.papersim.store_psycopg import connect_managed
from tools.analysis import sports_market_benchmarks as benchmarks
from tools.historical_replay import football_development_sources as sources
from tools.historical_replay import epl_scores
from tools.historical_replay import new_five
from tools.historical_replay.football_opponent_backtest import encoded
from tools.historical_replay.football_opponent_inputs import export_league_games

FIELDS = ("B365CH", "B365CD", "B365CA")
COUNTS = ("matched", "date_or_team_unmatched", "ambiguous", "score_mismatch",
          "missing_closing_columns", "empty_closing_quote", "invalid_closing_quote")
DEVELOPMENT_NAMES = {"bel1": {"Beerschot": "Beerschot VA"}, "nor": {"Odds Ballklubb": "Odd"},
                     "tur": {"Adana Demirspor": "Ad. Demirspor", "Bodrum FK": "Bodrumspor"}}


def csv_index(league, raw):
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        text = raw.decode("cp1252")
    reader = csv.DictReader(io.StringIO(text, newline=""))
    header = reader.fieldnames or []
    archive = defaultdict(list)
    for row in reader:
        if league == "nor":
            if (row["Country"], row["League"], row["Season"]) != ("Norway", "Eliteserien", "2024"):
                continue
        elif row["Div"] != new_five._CODES[league]:
            continue
        stamp = row["Date"]
        fmt = "%d/%m/%Y" if len(stamp.rsplit("/", 1)[-1]) == 4 else "%d/%m/%y"
        day = datetime.strptime(stamp, fmt).date()
        names = (row.get("HomeTeam") or row["Home"], row.get("AwayTeam") or row["Away"])
        key = day, *(new_five.normalized(league, name) for name in names)
        archive[key].append(row)
    return [field for field in FIELDS if field not in header], archive


def closing_price(row, missing_columns):
    if missing_columns:
        return None, "missing_closing_columns"
    if any(not (row.get(field) or "").strip() for field in FIELDS):
        return None, "empty_closing_quote"
    odds = benchmarks.closing_odds(row, FIELDS)
    return (odds, "matched") if odds else (None, "invalid_closing_quote")


def match_price(key, rows, score, missing_columns):
    matches = rows.get(key, ())
    if not matches:
        return None, "date_or_team_unmatched"
    if len(matches) != 1:
        return None, "ambiguous"
    row = matches[0]
    try:
        from_csv = [int(row.get("FTHG") or row["HG"]), int(row.get("FTAG") or row["AG"])]
    except (KeyError, TypeError, ValueError):
        return None, "score_mismatch"
    if from_csv != score:
        return None, "score_mismatch"
    return closing_price(row, missing_columns)


def extract_league(league, originals, *, updated_names=False):
    stages = []
    for season in sources.seasons(league):
        raw, received = originals[new_five.calendar_name(league, season)]
        stages.append(export_league_games(raw, received, league, season))
    prior, current = stages
    if max(g["kickoff"] for g in prior["games"]) >= min(g["kickoff"] for g in current["games"]):
        raise ValueError("Warmup season overlaps the development season")
    # Bind human-readable names to the verified IDs of the same calendar row.
    names = {str(row["id"]): (row["home"]["name"], row["away"]["name"])
             for row in json.loads(raw)["fixtures"]["allMatches"]}
    csv_raw, _ = originals["csv-" + new_five._CODES[league]]
    missing, quotes = csv_index(league, csv_raw)
    aliases = DEVELOPMENT_NAMES.get(league, {}) if updated_names else {}
    keys = {}
    for game in current["games"]:
        day = datetime.fromisoformat(game["kickoff"]).date()
        keys[game["fixture_id"]] = day, *(new_five.normalized(league, aliases.get(team, team))
                                         for team in names[game["fixture_id"]])
    cardinality = Counter(keys.values())
    counts = Counter(dict.fromkeys(COUNTS, 0))
    for game in current["games"]:
        key = keys[game["fixture_id"]]
        if cardinality[key] > 1:
            odds, reason = None, "ambiguous"
        else:
            odds, reason = match_price(key, quotes, game["score"], missing)
        game["bet365_decimal"] = odds
        game["closing_quote_status"] = reason
        counts[reason] += 1
    csv_odds = Counter(closing_price(row, missing)[1] for group in quotes.values() for row in group)
    nonempty = {field: sum(bool((row.get(field) or "").strip()) for group in quotes.values() for row in group)
                for field in FIELDS}
    coverage = {"prior_90min_fixtures": len(prior["games"]),
                "development_90min_fixtures": len(current["games"]),
                "csv_season_rows": sum(map(len, quotes.values())), "missing_closing_columns": missing,
                "csv_nonempty_rows_per_closing_column": nonempty,
                "csv_quote_counts": dict(sorted(csv_odds.items())),
                "outcomes": dict(sorted(counts.items()))}
    if updated_names:
        last_date = max((key[0] for key in quotes), default=None)
        coverage["csv_last_fixture_date"] = last_date.isoformat() if last_date else None
        coverage["csv_rows_with_average_closing_triple"] = sum(
            benchmarks.closing_odds(row, ("AvgCH", "AvgCD", "AvgCA")) is not None
            for group in quotes.values() for row in group
        )
        coverage["unmatched_fixtures"] = [
            {"fixture_id": g["fixture_id"], "kickoff_utc": g["kickoff"],
             "home": names[g["fixture_id"]][0], "away": names[g["fixture_id"]][1]}
            for g in current["games"] if g["closing_quote_status"] == "date_or_team_unmatched"
        ]
    return {"warmup": prior, "development": current}, coverage


def extract(root, *, updated_names=False, reader=None, leagues=None):
    source_bytes = (sources.REGISTER / "sources.json").read_bytes()
    manifest = json.loads(source_bytes)
    existing = sources.previous_sources()
    if any(manifest.get(key) != entry for key, entry in existing.items()) or (
        manifest.keys() != existing.keys() | {"csv-" + code for code in sources.URLS}
    ):
        raise ValueError("Development manifest differs from registered identities")
    if any(manifest["csv-" + code]["url"] != url for code, url in sources.URLS.items()):
        raise ValueError("Development odds point to an unregistered file")
    requested = set(new_five.LEAGUES if leagues is None else leagues)
    if not requested or not requested.issubset(new_five.LEAGUES):
        raise ValueError("Unknown or empty development league selection")
    selected = [league for league in new_five.LEAGUES if league in requested]
    if reader is not None and "nor" in selected:
        raise ValueError("The registered Norway CSV also contains the held-out season and is absent from this "
                         "center publication. Select the permitted leagues with --league por --league scop "
                         "--league bel1 --league tur, or score the published development corpus with strategy_tables.")
    csv_keys = ["csv-" + new_five._CODES[league] for league in selected]
    calendars = [new_five.calendar_name(league, season) for league in selected for season in sources.seasons(league)]
    if reader is not None:
        originals = sources.center_originals(reader, {key: manifest[key] for key in csv_keys},
                                             {key: manifest[key] for key in calendars})
    else:
        with closing(connect_managed(root)) as conn, conn.transaction():
            conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
            originals = {key: sources.read_original(conn, manifest[key]) for key in csv_keys + calendars}
    parts, coverage = {}, {}
    for league in selected:
        parts[league], coverage[league] = extract_league(league, originals, updated_names=updated_names)
    schema = "opt15-development-v2" if updated_names else "opt15-development-v1"
    if requested != set(new_five.LEAGUES):
        schema += "-subset"
    document = {"schema": schema, "source_manifest_sha256": sha256(source_bytes).hexdigest(), "leagues": parts}
    return document, coverage


def packed(document):
    output = io.BytesIO()
    with gzip.GzipFile(filename="", mode="wb", fileobj=output, compresslevel=9, mtime=0) as stream:
        stream.write(new_five.canon(document) + b"\n")
    return output.getvalue()


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("action", choices=["replay", "source-register"])
    p.add_argument("research_checkout", type=Path, nargs="?",
                   help="Explicit original study checkout; omit for a center-only replay")
    p.add_argument("--corpus", type=Path, help="Write the reproducible portable development extract")
    p.add_argument("--updated-names", action="store_true", help="Use the four preregistered development-season aliases")
    p.add_argument("--source", "--csv-source", dest="csv_source", choices=("center", "study"),
                   help="Read registered odds, calendars and their receipts from the center (default) or origin")
    p.add_argument("--league", action="append", choices=new_five.LEAGUES,
                   help="Rebuild only the named development league(s); partial corpora receive a separate schema")
    args = p.parse_args()
    if (args.action == "source-register" or args.csv_source == "study") and not args.research_checkout:
        p.error("Specify the original research checkout for this source")
    if args.action == "source-register":
        if args.corpus or args.updated_names or args.csv_source or args.league:
            p.error("--corpus, --updated-names, --csv-source and --league are only valid for replay")
        sys.stdout.buffer.write(encoded(sources.collect(args.research_checkout)))
    else:
        source = args.csv_source or ("study" if args.research_checkout is not None else "center")
        reader = epl_scores.HistoryReader() if source == "center" else None
        data, report = extract(args.research_checkout, updated_names=args.updated_names, reader=reader, leagues=args.league)
        compressed = packed(data)
        if args.corpus:
            args.corpus.write_bytes(compressed)
        sys.stdout.buffer.write(encoded({"leagues": report, "schema": data["schema"],
                                        "corpus_sha256": sha256(compressed).hexdigest(),
                                        "source_manifest_sha256": data["source_manifest_sha256"]}))
