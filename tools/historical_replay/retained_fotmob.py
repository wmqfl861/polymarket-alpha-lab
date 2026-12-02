"""Read retired matchDetails from the two pinned Alpha publications in bounded groups."""
import argparse
from collections import defaultdict
from functools import lru_cache
from hashlib import sha256
import json
import os
from pathlib import Path
import subprocess
import tempfile
import zlib

from tools.historical_replay.shared_history_reader import CHUNK_SIZE, HistoryReader


SOURCE_ROOT = Path.home() / "paper-sim"
REPO = Path(__file__).resolve().parents[2]
PRODUCER_MIRROR_COMMIT = "e45c3142eddaf83d59bdda36ffee536e9a25c489"
ENTRY_PATCH_SHA256 = "52d6c4d9bd7b41fe992cccaa3a70f05f8877d9b9fbda7f2a28257f956852174d"
INVENTORY = Path.home() / ".local/share/pm-history-retention/alpha-legacy-source/fotmob-match-originals.jsonl"
INVENTORY_SHA256 = "f811e18c744fee4111d8f42819a66cf5f2a759551242e3df3f863d7cbce7ffb9"
INVENTORY_BYTES = 3_758_070
INVENTORY_RELEASE = ("alpha-legacy-retention-metadata", "20261202-season-release-r1",
                     "ecf5d93afe5bf47efe3a9d15e8741b3d63d93bc2158694c3a82f10f3e7f731cb")
INVENTORY_MEMBER = "retention/fotmob-match-originals.jsonl.gz"
INVENTORY_GZIP_SHA256 = "ff8f8371fe7fbb677b4767c974b55f9a8bea69615476cfe4a96493158ecf4fc7"
INVENTORY_GZIP_BYTES = 565_897
DIRECTORIES = {"fotmob_backfill/cache/md", "tools/fotmob_cache/md"}
RELEASES = {
    36: ("alpha-legacy-fotmob-fixtures", "20261201T234000Z-fotmob-calendar-1",
         "30ef284ac6db7671e7a17c38225d968aed2261714434c4cb4af1314ca59289f2"),
    37: ("alpha-legacy-fotmob-clock-discrepancy", "20261201T234000Z-clock-disagreement-1",
         "c22c6e90850d5e416178a1a9966538d503cdded368e574b381dce1a6dc3405f7"),
}


def _registration_from_center(reader):
    manifest = reader.manifest(*INVENTORY_RELEASE)
    members = [m for m in manifest["files"] if m["path"] == INVENTORY_MEMBER]
    if len(members) != 1 or (members[0]["bytes"], members[0]["sha256"]) != (
            INVENTORY_GZIP_BYTES, INVENTORY_GZIP_SHA256):
        raise ValueError("pinned FotMob registration member differs")
    packed = reader.read(manifest, members)[INVENTORY_MEMBER]
    if len(packed) != INVENTORY_GZIP_BYTES or sha256(packed).hexdigest() != INVENTORY_GZIP_SHA256:
        raise ValueError("compressed FotMob registration differs")
    decoder = zlib.decompressobj(wbits=31)
    content = decoder.decompress(packed, INVENTORY_BYTES + 1)
    if not decoder.eof or decoder.unused_data or len(content) != INVENTORY_BYTES:
        raise ValueError("invalid FotMob registration gzip length or framing")
    return content


@lru_cache(maxsize=1)
def _installed_reader(command):
    return HistoryReader(command)


_cached_center_registration = lru_cache(maxsize=1)(_registration_from_center)


def registration(reader=None):
    try:
        with INVENTORY.open("rb") as stream:
            content = stream.read(INVENTORY_BYTES + 1)
    except FileNotFoundError:
        if os.path.lexists(INVENTORY):
            raise
        installed = _installed_reader(os.environ.get("PM_HISTORY_READER"))
        if reader is None or reader is installed:
            content = _cached_center_registration(installed)
        else:
            content = _registration_from_center(reader)
    return _parse_registration(content)


@lru_cache(maxsize=1)
def _parse_registration(content):
    if len(content) != INVENTORY_BYTES or sha256(content).hexdigest() != INVENTORY_SHA256:
        raise ValueError("retained FotMob inventory differs from its registered SHA-256")
    paths = {}
    for line in content.splitlines():
        row = json.loads(line)
        path = row["source_path"]
        center = row["center"]
        release = RELEASES[center["batch_id"]]
        if (path in paths or path != center["member_path"] or str(Path(path).parent) not in DIRECTORIES
                or (center["dataset_id"], center["version"], center["manifest_sha256"]) != release):
            raise ValueError("invalid retained FotMob member registration")
        paths[path] = row
    return paths


class RetainedMatches:
    """One legacy consumer's bounded in-memory read-ahead for its upcoming fixture IDs."""

    def __init__(self, directory, matches, *, reader=None, source_root=SOURCE_ROOT, registered=None):
        self.directory = Path(directory).resolve()
        self.reader = reader if reader is not None else _installed_reader(os.environ.get("PM_HISTORY_READER"))
        self.manifests = {}
        self.groups = {}
        self.bodies = {}
        self.registered = {}
        if not self.directory.is_relative_to(source_root):
            return
        prefix = self.directory.relative_to(source_root).as_posix()
        if prefix not in DIRECTORIES:
            return
        self.registered = registration(self.reader) if registered is None else registered
        releases = defaultdict(list)
        for fixture_id in dict.fromkeys(str(m["id"]) for m in matches):
            path = prefix + "/" + fixture_id + ".json"
            item = self.registered.get(path)
            if item is not None:
                releases[item["center"]["batch_id"]].append(path)
        for paths in releases.values():
            group = []
            size = 0
            for path in paths:
                n = self.registered[path]["bytes"]
                if group and (size + n > CHUNK_SIZE or len(group) >= 128):
                    group = []
                    size = 0
                group.append(path)
                self.groups[Path(path).name] = path, group
                size += n

    def read(self, cache_path):
        """Return a registered cache file's original bytes, or None for ordinary local handling."""
        path = Path(cache_path)
        if path.parent.resolve() != self.directory:
            raise ValueError("unexpected FotMob cache directory")
        scheduled = self.groups.get(path.name)
        if scheduled is None:
            return None
        name, group = scheduled
        if name not in self.bodies:
            batch = self.registered[name]["center"]["batch_id"]
            if batch not in self.manifests:
                manifest = self.reader.manifest(*RELEASES[batch])
                self.manifests[batch] = manifest, {row["path"]: row for row in manifest["files"]}
            manifest, members = self.manifests[batch]
            selected = []
            for candidate in group:
                row = members[candidate]
                expected = self.registered[candidate]
                if (row["sha256"], row["bytes"], row["receipt_id"]) != (
                        expected["sha256"], expected["bytes"], expected["center"]["receipt_id"]):
                    raise ValueError("pinned FotMob manifest differs from origin registration")
                selected.append(row)
            self.bodies = self.reader.read(manifest, selected)
        return self.bodies.pop(name)


def rebuild_entries(destination):
    """Materialize the six installed readers from immutable original sources without running them."""
    destination = Path(destination).absolute()
    if os.path.lexists(destination):
        raise ValueError("choose a new reconstruction directory")
    receipt = REPO / "docs/paper-sim/research/shared-history-20261202/alpha-fotmob-origin-retention.json"
    evidence = json.loads(receipt.read_bytes())["installed_legacy_entries"]
    patch = evidence["rebuild"]["patch"].encode()
    if sha256(patch).hexdigest() != ENTRY_PATCH_SHA256 or evidence["pins_commit"] != PRODUCER_MIRROR_COMMIT:
        raise ValueError("installed reader reconstruction evidence differs")
    with tempfile.TemporaryDirectory(dir=destination.parent) as temp:
        work = Path(temp) / "entries"
        work.mkdir()
        for row in evidence["source_hashes"]:
            name = Path(row["file"])
            if name.is_absolute() or ".." in name.parts:
                raise ValueError("invalid original producer path")
            ref = f"{PRODUCER_MIRROR_COMMIT}:docs/paper-sim/server-mirror/{name.as_posix()}"
            original = subprocess.check_output(["git", "--no-replace-objects", "cat-file", "blob", ref], cwd=REPO)
            if sha256(original).hexdigest() != row["original_sha256"]:
                raise ValueError("original operational reader digest differs")
            target = work / name
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(original)
        subprocess.run(["git", "apply", "--unidiff-zero", "--whitespace=error", "-"], input=patch,
                       cwd=work, check=True, env={**os.environ, "GIT_CEILING_DIRECTORIES": str(work.parent)})
        for row in evidence["source_hashes"]:
            target = work / row["file"]
            if sha256(target.read_bytes()).hexdigest() != row["installed_sha256"]:
                raise ValueError("reconstructed operational reader digest differs")
            target.chmod(row["installed_mode"])
        work.rename(destination)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=rebuild_entries.__doc__)
    parser.add_argument("destination", type=Path)
    rebuild_entries(parser.parse_args().destination)
