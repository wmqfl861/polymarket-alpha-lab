"""Read archived single-season Understat exports from their original Alpha publication."""
import json
from pathlib import Path

from tools.historical_replay.shared_history_reader import HistoryReader


DATASET = "alpha-legacy-archived-xg-and-ratings"
VERSION = "20261201T234000Z-r2"
MANIFEST_SHA256 = "1fa3de28e16137b79fba7025758330e15b0220bc048bdace451540790d0d1e5b"
BIG_FIVE = ("EPL", "La_liga", "Serie_A", "Bundesliga", "Ligue_1")
ARCHIVED = {
    "round2/raw/xg": BIG_FIVE,
    "round3/raw/xg": BIG_FIVE,
    "soccer/raw/xg": ("EPL", "La_liga"),
}


class LegacyUnderstatInputs:
    def __init__(self, directory, *, root=None, reader=None):
        self.leagues = ARCHIVED[directory]
        self.directory = directory
        self.root = Path(root) if root is not None else Path.home() / "paper-sim"
        self.reader = reader
        self.bodies = {}

    def is_archived(self, league, season):
        return league in self.leagues and str(season) == "2025"

    def load(self, league, season):
        if league not in self.leagues or not str(season).isascii() or not str(season).isdecimal():
            raise ValueError("Unknown legacy league or season")
        relative = f"{self.directory}/{league}_{season}.json"
        if not self.is_archived(league, season):
            return json.loads((self.root / relative).read_bytes())
        if not self.bodies:
            reader = self.reader or HistoryReader()
            manifest = reader.manifest(DATASET, VERSION, MANIFEST_SHA256)
            wanted = {f"{self.directory}/{name}_2025.json" for name in self.leagues}
            members = [row for row in manifest["files"] if row["path"] in wanted]
            if len(members) != len(wanted) or {row["path"] for row in members} != wanted:
                raise ValueError("Prior-season export missing or duplicated in the pinned publication")
            self.bodies = reader.read(manifest, members)
        return json.loads(self.bodies[relative])
