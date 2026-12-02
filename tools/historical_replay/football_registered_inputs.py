"""Read and verify the five competitions' registered pre-holdout training inputs."""

from dataclasses import dataclass
from datetime import date
from hashlib import sha256
from itertools import chain
import json

from tools.historical_replay.shared_history_reader import HistoryReader


DATASET = "alpha-betexplorer-registered-football-seasons"
PUBLICATION = (
    "20261202-preholdout-r1",
    "e91c79e41cce43d9188751d5b7cf6d82048cc6193b3976372dbc1aa47cabeab6",
)
HOLDOUT = date(2026, 1, 1)
# Independent pre-holdout counts and full source-row hashes from the registered tuning ledger.
TRAINING = {
    "aseanc": ("asean", 48, "305c28578e2000e28ff0c333be4227c4d6ace66c151b722e8590062f6b9baf67"),
    "bra": ("bra", 1520, "2dc1c3c8c8f7ff4ea4419a0d65c2325b3d85673344f67e20d1fbc7f7ac853c49"),
    "col2": ("col", 908, "5ec93a7b518bcbdfddaef4413638cd3dbba23f99affc36668031c65f4e7a173f"),
    "uru1": ("uru", 887, "11fe5ca643adef459ca424fdca83bdd333e4e00af7b246c0b2410ed860f1a1f2"),
    "uzb1": ("uzb", 604, "db1ca3f817f27177d19a369785ad56b73a72f24a4262b0078d2a6177a9a3f007"),
}
SOURCE_ORIGIN = "https://www.betexplorer.com"
COMPLETE_SEASONS = {
    "aseanc": ("2024-2025",),
    "bra": ("2022", "2023", "2024", "2025"),
    "col2": ("2023", "2024", "2025"),
    "uru1": ("2023", "2024", "2025"),
    "uzb1": ("2023", "2024", "2025"),
}
SEASON_PATHS = {
    f"seasons/{league}/{season}.json": (league, season, "complete_registered_season")
    for league, seasons in COMPLETE_SEASONS.items() for season in seasons
}
SEASON_PATHS["seasons/aseanc/2025-2026-preholdout.json"] = ("aseanc", "2025-2026", "preholdout_prefix")


def original_record(row, competition):
    item = dict(row)
    fixture_path = item.pop("fixture_path")
    source_path = item.pop("source_path")
    if not all(path.startswith("/football/") and ".." not in path and "://" not in path
               for path in (fixture_path, source_path)):
        raise ValueError("Unexpected historical source path")
    day = date.fromisoformat(item["day"])
    if day >= HOLDOUT or item["league"] != competition:
        raise ValueError("Match outside the registered training period or competition")
    item.update(date=day, url=SOURCE_ORIGIN + fixture_path, source_url=SOURCE_ORIGIN + source_path)
    return item


@dataclass
class RegisteredTraining:
    games: dict
    receipt: dict

    def model_matches(self, study, league):
        return tuple(study.Match(g["id"], g["date"], study._team(league, g["home"]),
                                 study._team(league, g["away"]), g["hg"], g["ag"])
                     for g in self.games[league])


def history_for_clock(study, archive, league, research, clock, registered_games):
    if registered_games is None:
        return study._history(league, research, clock)[0]
    provider, _ = study._provider_records(league, research, clock)
    later = (game for game in archive.matches[league] if game.day >= HOLDOUT)
    later_provider = (game for game in provider if game.day >= HOLDOUT)
    cutoff = clock.astimezone(study.ARCHIVE_ZONE).date() - study.DAY
    return sorted((game for game in chain(registered_games, later, later_provider) if game.day < cutoff),
                  key=lambda game: (game.day, game.id))


def load(publication=PUBLICATION, *, reader=None):
    version, pin = publication
    reader = reader or HistoryReader()
    manifest = reader.manifest(DATASET, version, pin)
    members = {entry["path"]: entry for entry in manifest["files"]}
    if len(members) != len(manifest["files"]) or set(members) != set(SEASON_PATHS) | {"index.json"}:
        raise ValueError("Incomplete registered training manifest")
    index = json.loads(reader.read(manifest, [members["index.json"]])["index.json"])
    seasons = index["seasons"]
    paths = [item["file"] for item in seasons]
    if (index["format"] != "registered-betexplorer-training-index-v1" or len(seasons) != 15
            or set(paths) | {"index.json"} != set(members) or len(set(paths)) != len(paths)):
        raise ValueError("Unexpected registered training season index")
    for item in seasons:
        identity = (item["league"], item["season"], item["coverage"])
        if SEASON_PATHS[item["file"]] != identity or members[item["file"]]["sha256"] != item["sha256"]:
            raise ValueError("Season registration differs from the manifest")
    bodies = reader.read(manifest, [members[path] for path in paths])
    games = {league: [] for league in TRAINING}
    coverage = []
    for item in seasons:
        league = item["league"]
        season = json.loads(bodies[item["file"]])
        if (season["format"] != "registered-betexplorer-training-season-v1"
                or season["competition"] != league or season["season"] != item["season"]
                or season["coverage"] != item["coverage"] or len(season["rows"]) != item["matches"]):
            raise ValueError("Season contents differ from their registration")
        if any(row["season"] != int(item["season"][:4]) for row in season["rows"]):
            raise ValueError("Match belongs to a different season")
        games[league].extend(original_record(row, TRAINING[league][0]) for row in season["rows"])
        coverage.append({field: item[field] for field in ("league", "season", "coverage", "matches")})
    league_receipts = {}
    for league, rows in games.items():
        rows.sort(key=lambda r: (r["date"], r["id"]))
        lines = [json.dumps(r, ensure_ascii=False, default=str, sort_keys=True) for r in rows]
        digest = sha256("\n".join(lines).encode()).hexdigest()
        _, count, expected = TRAINING[league]
        if len(rows) != count or len({r["id"] for r in rows}) != count or digest != expected:
            raise ValueError("Registered original training digest differs for " + league)
        league_receipts[league] = {"matches": count, "original_training_sha256": digest}
    return RegisteredTraining(games, {"dataset_id": DATASET, "version": version, "manifest_sha256": pin,
                                      "holdout_start": HOLDOUT.isoformat(), "leagues": league_receipts,
                                      "seasons": coverage, "matches": sum(len(g) for g in games.values())})
