"""Recover one retired Alpha source into a specified new file using the ordinary center reader."""
import argparse
from gzip import GzipFile
from hashlib import sha256
from io import BytesIO
import json
import os
from pathlib import Path
import tempfile

from tools.historical_replay.shared_history_reader import HistoryReader


REGISTRATION = (
    "alpha-legacy-retention-metadata", "20261202-season-release-r1",
    "ecf5d93afe5bf47efe3a9d15e8741b3d63d93bc2158694c3a82f10f3e7f731cb",
)
SEASON_FILES = ("retention/candidate-files.jsonl.gz", 8096498,
                "ca26654b1c3b52bc99f8547b6fb078352c675c50c621aea7c65cfbbf25629c08")
DATED_FILES = ("retention/dated-sources-restoration.json.gz", 9394,
               "fdf5a7faca9b649d90f9d14bc5c525afea8c071c984fbdced45d0e3e4e118c41")
BASKETBALL_REGISTRATION = (
    "alpha-basketball-working-copy-retention", "20261202-old-workcopies-r1",
    "1c2d77e2da7dc34136a432057317632ba29e31f98f92f3dee2ebab1d9fe51bf4",
)
BASKETBALL_FILES = "recovery/ordinary-season-files.json"


def member(manifest, path):
    matches = [row for row in manifest["files"] if row["path"] == path]
    if len(matches) != 1:
        raise ValueError(f"Expected one registered member for {path}")
    return matches[0]


def recovery_record(reader, path):
    dated = path.startswith("round47/probe/")
    name, size, checksum = DATED_FILES if dated else SEASON_FILES
    manifest = reader.manifest(*REGISTRATION)
    packed = reader.read(manifest, [member(manifest, name)])[name]
    with GzipFile(fileobj=BytesIO(packed)) as compressed:
        raw = compressed.read(size + 1)
    if len(raw) != size or sha256(raw).hexdigest() != checksum:
        raise ValueError("The recovery registration differs from its pinned original")
    records = json.loads(raw)["files"] if dated else map(json.loads, raw.splitlines())
    matches = [row for row in records if row["source_path"] == path]
    if len(matches) != 1:
        raise ValueError("No unique recovery registration for the requested source path")
    row = matches[0]
    if dated:
        release = row
        mode = row["mode"]
    else:
        release, = row["center_releases"]
        mode = int(row["mode"], 8)
    return ((release["dataset_id"], release["version"], release["manifest_sha256"]),
            release["receipt_id"], row["sha256"], row["bytes"], mode, row["mtime_ns"])


def basketball_record(reader, copy_class, path):
    manifest = reader.manifest(*BASKETBALL_REGISTRATION)
    raw = reader.read(manifest, [member(manifest, BASKETBALL_FILES)])[BASKETBALL_FILES]
    index = json.loads(raw)
    if index["format"] != "alpha-old-basketball-working-copy-restore-v1":
        raise ValueError("Unknown basketball recovery registration")
    matches = [row for row in index["files"]
               if (row["working_copy_class"], row["relative_path"]) == (copy_class, path)]
    if len(matches) != 1:
        raise ValueError("No unique basketball working copy for this class and path")
    row = matches[0]
    pin = row["dataset_id"], row["version"], row["manifest_sha256"]
    metadata = (pin, row["receipt_id"], row["sha256"], row["bytes"], row["mode"], row["mtime_ns"])
    return row["path"], metadata


def restore(reader, path, output, *, copy_class=None):
    output = Path(output)
    if os.path.lexists(output):
        raise FileExistsError(output)
    if copy_class is None:
        source_path = path
        metadata = recovery_record(reader, path)
    else:
        source_path, metadata = basketball_record(reader, copy_class, path)
    pin, receipt, checksum, length, mode, mtime = metadata
    manifest = reader.manifest(*pin)
    row = member(manifest, source_path)
    if (row["receipt_id"], row["sha256"], row["bytes"]) != (receipt, checksum, length):
        raise ValueError("Source registration and published receipt disagree")
    # Finish verification and apply the original metadata before making the name visible.
    with tempfile.NamedTemporaryFile(dir=output.parent) as stage:
        body = reader.read(manifest, [row])[source_path]
        stage.write(body)
        stage.flush()
        os.fchmod(stage.fileno(), mode & 0o777)
        os.utime(stage.fileno(), ns=(mtime, mtime))
        os.fsync(stage.fileno())
        os.link(stage.name, output)
    directory = os.open(output.parent, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(directory)
    finally:
        os.close(directory)
    return {"path": path, "sha256": checksum, "bytes": length}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--path", required=True, help="Original path relative to the sports archive or copy class")
    parser.add_argument("--copy-class", choices=(
        "research-replay-extraction", "delivery-replay-extraction", "discovery-probe-alias",
    ), help="Select a retired basketball working copy by its class and relative path")
    parser.add_argument("--output", type=Path, required=True, help="New file in an existing directory")
    args = parser.parse_args()
    print(json.dumps(restore(HistoryReader(), args.path, args.output, copy_class=args.copy_class)))


if __name__ == "__main__":
    main()
