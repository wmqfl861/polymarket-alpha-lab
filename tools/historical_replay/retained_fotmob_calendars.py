"""Read a registered historical FotMob calendar at its former local cache path."""
import argparse
from functools import lru_cache
from hashlib import sha256
import os
from pathlib import Path
import stat
import subprocess
from tempfile import TemporaryDirectory

from tools.historical_replay.restore_legacy_source import REGISTRATION, SEASON_FILES, member, recovery_record
from tools.historical_replay.retained_fotmob import SOURCE_ROOT, rebuild_entries
from tools.historical_replay.shared_history_reader import HistoryReader


BIG_FIVE = "fotmob_backfill/cache/fixtures"
OTHER_LEAGUES = "tools/fotmob_cache/fixtures"
BIG_FIVE_LEAGUES = (47, 53, 54, 55, 87)
CENTER_ONLY = {f"{BIG_FIVE}/leagues_{league}_2023.json" for league in BIG_FIVE_LEAGUES}
CALENDARS = CENTER_ONLY | {
    f"{BIG_FIVE}/leagues_{league}_{year}.json"
    for league in BIG_FIVE_LEAGUES
    for year in (2024, 2025)
} | {f"{OTHER_LEAGUES}/leagues_{league}_2025.json" for league in (48, 57)}
BACKFILL = "fotmob_backfill/fotmob_big5_season_backfill.py"
BACKFILL_BEFORE = "b45500ab1736b9b0b6d92c9541ae9cc45130b127eb079644bc0dcb9de387feda"
BACKFILL_AFTER = "603e27e6b336e9b116864afc8378dd448b28aca1096d59f53f902d4618b4ccf8"
PATCH_SHA256 = "77b151c12e67adfc3417bb480c07dac2df7df99a76a9d38015f7319bba80305f"


class _CalendarIndex:
    """Reuse the recovery catalog and pinned manifests across successive fixture calendar reads."""

    def __init__(self, reader):
        self.reader = reader
        self.manifests = {}
        self.catalog = None

    def manifest(self, *release):
        if release not in self.manifests:
            self.manifests[release] = self.reader.manifest(*release)
        return self.manifests[release]

    def read(self, manifest, members):
        # recovery_record requests this catalog only. Game and calendar bodies bypass the cache.
        if manifest is not self.manifest(*REGISTRATION) or [row["path"] for row in members] != [SEASON_FILES[0]]:
            raise ValueError("unexpected FotMob calendar registration")
        if self.catalog is None:
            self.catalog = self.reader.read(manifest, members)
        return self.catalog

    def calendar(self, path):
        release, receipt, checksum, length, _, _ = recovery_record(self, path)
        manifest = self.manifest(*release)
        registered = member(manifest, path)
        if (registered["receipt_id"], registered["sha256"], registered["bytes"]) != (receipt, checksum, length):
            raise ValueError("retired FotMob calendar disagrees with the origin registration")
        body = self.reader.read(manifest, [registered])[path]
        if len(body) != length or sha256(body).hexdigest() != checksum:
            raise ValueError("retired FotMob calendar body differs from its recorded bytes")
        return body


@lru_cache(maxsize=1)
def _ordinary_index(command):
    return _CalendarIndex(HistoryReader(command))


def calendar_bytes(path, *, reader=None, source_root=None):
    """Read retired official paths from the pinned origin. A relative path may name another source root."""
    path = Path(path)
    if source_root is not None:
        path = Path(source_root) / path
    absolute = path.parent.resolve() / path.name
    root = SOURCE_ROOT.resolve()
    relative = absolute.relative_to(root).as_posix() if absolute.is_relative_to(root) else None
    if relative not in CENTER_ONLY:
        try:
            return path.read_bytes()
        except FileNotFoundError:
            if os.path.lexists(path):
                raise
        if relative not in CALENDARS:
            return None
    index = _ordinary_index(os.environ.get("PM_HISTORY_READER")) if reader is None else _CalendarIndex(reader)
    return index.calendar(relative)


def rebuild_backfill(output):
    """Rebuild the exact installed historical Big Five entrypoint into a new file."""
    output = Path(output).absolute()
    if os.path.lexists(output):
        raise FileExistsError(output)
    patch = Path(__file__).with_name("legacy_fotmob_calendar_read.patch").read_bytes()
    if sha256(patch).hexdigest() != PATCH_SHA256:
        raise ValueError("FotMob calendar reader installation patch differs")
    with TemporaryDirectory(dir=output.parent) as temp:
        tree = Path(temp) / "previous"
        rebuild_entries(tree)
        entry = tree / BACKFILL
        if sha256(entry.read_bytes()).hexdigest() != BACKFILL_BEFORE:
            raise ValueError("previous installed FotMob producer differs")
        mode = stat.S_IMODE(entry.stat().st_mode)
        subprocess.run(["git", "apply", "--unidiff-zero", "--whitespace=error", "-"], input=patch,
                       cwd=tree, check=True, env={**os.environ, "GIT_CEILING_DIRECTORIES": temp})
        if sha256(entry.read_bytes()).hexdigest() != BACKFILL_AFTER:
            raise ValueError("reconstructed FotMob calendar reader differs")
        entry.chmod(mode)
        os.link(entry, output)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=rebuild_backfill.__doc__)
    parser.add_argument("output", type=Path)
    rebuild_backfill(parser.parse_args().output)
