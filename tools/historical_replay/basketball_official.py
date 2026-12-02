"""Replay the frozen EuroLeague and EuroCup baseline on official pre-holdout seasons."""

from collections import defaultdict
from hashlib import sha256
import importlib.util
import json
from pathlib import Path
import sys
import tarfile

from polymarket_alpha_lab.papersim.basketball_study.models import eurocl_fixture, stamp
from tools.historical_replay.shared_history_reader import HistoryReader


ARCHIVE = Path(__file__).resolve().parents[2] / "docs/paper-sim/research/league-admission-20261119/europe-basketball"
DATASET = "alpha-repository-official-basketball"
PUBLICATION = ("20261201T234000Z-r3", "e6c70b195e6bbf95ce50f6ea3609fc88d0ac8c28ad84a895d09c65c351494840")
LEAGUES = {"E": "EuroLeague", "U": "EuroCup"}
SEASONS = range(2018, 2025)
SOURCE_MANIFEST = "3bdaa4e5ae77da6281f09c83fdc12e3a95077a68a60453c117482191316c7dff"
MODEL_FILES = {
    "backtest.py": "b77accec139e6f680176bd675e23616f85db124b0ae80d7c8d3efde475bbd15f",
    "fetch_sources.py": "fa9776e0869165812105528b5428fff218a5be0cb73cc99bf8e5e602db729a7e",
}


def season_bodies(publication=PUBLICATION, *, reader=None, archive=ARCHIVE, manifest_sha256=SOURCE_MANIFEST):
    wire = (archive / "source_manifest.json").read_bytes()
    if sha256(wire).hexdigest() != manifest_sha256:
        raise ValueError("Unexpected original basketball manifest")
    frozen = json.loads(wire)
    names = [f"{code}{year}.json" for code in LEAGUES for year in SEASONS]
    expected = {name: frozen["files"][name] for name in names}
    if publication is None:
        with tarfile.open(archive / "frozen_inputs.tar.gz", "r:gz") as source:
            bodies = {}
            for member in source:
                if member.name in expected:
                    if not member.isfile() or member.name in bodies or member.size != expected[member.name]["bytes"]:
                        raise ValueError("Invalid frozen basketball member")
                    bodies[member.name] = source.extractfile(member).read()
    else:
        reader = reader or HistoryReader()
        manifest = reader.manifest(DATASET, *publication)
        by_path = {entry["path"]: entry for entry in manifest["files"]}
        members = []
        for name, original in expected.items():
            entry = by_path.get("europe-basketball/" + name)
            if not entry or (entry["sha256"], entry["bytes"]) != (original["sha256"], original["bytes"]):
                raise ValueError(f"Center lacks the registered basketball original {name}")
            members.append(entry)
        bodies = {path.rsplit("/", 1)[1]: raw for path, raw in reader.read(manifest, members).items()}
    if set(bodies) != set(expected):
        raise ValueError("Incomplete pre-holdout basketball seasons")
    for name, body in bodies.items():
        receipt = expected[name]
        if len(body) != receipt["bytes"] or sha256(body).hexdigest() != receipt["sha256"]:
            raise ValueError(f"Basketball original differs from its frozen manifest: {name}")
        yield name, body, receipt


def frozen_backtest():
    # The published program imports its sibling fetch_sources for date and provider
    # constants. Importing it issues no requests.
    for name, expected in MODEL_FILES.items():
        if sha256((ARCHIVE / name).read_bytes()).hexdigest() != expected:
            raise ValueError("Frozen basketball replay code differs from its published version")
    sys.path.insert(0, str(ARCHIVE))
    try:
        spec = importlib.util.spec_from_file_location("official_basketball_frozen_backtest", ARCHIVE / "backtest.py")
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
    finally:
        sys.path.remove(str(ARCHIVE))
    if module.EARLIEST_YEAR != SEASONS.start or module.HOLDOUT_START != SEASONS.stop:
        raise ValueError("The frozen training and holdout season boundary changed")
    return module


def official_games(program, name, body, receipt):
    season = name.removesuffix(".json")
    league, year = LEAGUES[season[0]], int(season[1:])
    url = f"{program.EURO_API}/{season[0]}/seasons/{season}/games"
    payload = json.loads(body)
    if receipt["source"] != url or payload["total"] != len(payload["data"]):
        raise ValueError("Incomplete official basketball schedule or unexpected source")
    for raw in payload["data"]:
        if raw["season"]["code"] != season or raw["season"]["year"] != year:
            raise ValueError("Basketball schedule contains another competition or season")
        game = eurocl_fixture(raw)
        if not game or game["state"] != "final":
            continue
        home, away = game["home_score"], game["away_score"]
        if min(home, away) < 30 or max(home, away) > 200:
            continue  # The frozen backtest excludes invalid and forfeited scores.
        tip = stamp(game["kickoff"])
        yield program.Game(league, game["id"], year, tip.date(), tip, game["home_code"], game["away_code"],
                           raw["local"]["club"]["name"], raw["road"]["club"]["name"], raw["phaseType"]["code"],
                           game["neutral"], home, away, game["overtime"], None, None, url)


def replay(publication=PUBLICATION, *, reader=None, archive=ARCHIVE):
    program = frozen_backtest()
    games = defaultdict(list)
    originals = {}
    for name, body, receipt in season_bodies(publication, reader=reader, archive=archive):
        originals[name] = receipt
        games[LEAGUES[name[0]]].extend(official_games(program, name, body, receipt))
    results = {}
    for league, group in sorted(games.items()):
        group.sort(key=lambda g: (g.day, g.tip, g.key))
        if not group or len({g.key for g in group}) != len(group):
            raise ValueError("Missing basketball results or duplicate official fixture identity")
        elo, totals, _, _, latest, _ = program.features(group)
        probabilities = program.logistic(elo[:, 0] * program.ELO_CONVERSION)
        scores = {}
        for year in SEASONS[1:]:
            indices = [i for i, game in enumerate(group) if game.season == year]
            if not indices or any(latest[i] is None or latest[i] > group[i].cutoff for i in indices):
                raise ValueError("No eligible results or a post-cutoff basketball input")
            scores[str(year)] = {
                "games": len(indices),
                "winner_baseline": program.bi_outcomes(probabilities[indices], [group[i].home_win for i in indices]),
                "totals_baseline": program.points_outcomes(totals[indices], [group[i].total for i in indices]),
            }
        results[league] = {"finals_including_warmup": len(group), "seasons": scores}
    return {"format": "official-europe-basketball-baseline-v1", "warmup_season": SEASONS.start,
            "originals": originals, "leagues": results}
