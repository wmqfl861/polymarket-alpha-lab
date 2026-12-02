"""Read a pinned publication from the shared sports archive via a project-bound command.

The command receives one UTF-8 JSON document on stdin and returns one on stdout.
Its database identity is selected by the operator when installing the command.
"""

import argparse
import base64
from collections import deque
import hashlib
from io import BytesIO
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import shutil


def digest(body):
    return hashlib.sha256(body).hexdigest()


CHUNK_SIZE = 4 << 20


class HistoryReader:
    def __init__(self, command=None):
        self.command = command or os.environ.get("PM_HISTORY_READER") or str(
            Path.home() / ".local/bin/pm-history-read"
        )

    def request(self, operation, **fields):
        payload = json.dumps({"op": operation, **fields}, allow_nan=False).encode()
        reply = subprocess.run(
            [self.command], input=payload, capture_output=True, timeout=240,
        )
        if reply.returncode:
            raise RuntimeError(f"Center {operation} failed (exit {reply.returncode})")
        return json.loads(reply.stdout)

    def manifest(self, dataset, version, expected, *, as_of=None):
        if not re.fullmatch(r"[0-9a-f]{64}", expected):
            raise ValueError("A pinned manifest SHA-256 is required")
        request = {"dataset_id": dataset, "version": version}
        if as_of is not None:
            request["as_of"] = as_of
        response = self.request("manifest", **request)
        raw = base64.b64decode(response["manifest_b64"], validate=True)
        if digest(raw) != expected:
            raise ValueError("Center manifest differs from the pinned bytes")
        manifest = json.loads(raw)
        if (manifest["dataset_id"], manifest["version"], manifest["format"]) != (
            dataset, version, "shared-history-v1",
        ):
            raise ValueError("Wrong center publication")
        return manifest

    def copy_large(self, manifest, entry, destination, *, as_of=None):
        if entry not in manifest["files"]:
            raise ValueError("Requested member does not belong to this publication")
        check = hashlib.sha256()
        # Verify every chunk and the complete original before exposing output to the caller.
        with tempfile.TemporaryFile() as buffered:
            for offset in range(0, entry["bytes"], CHUNK_SIZE):
                length = min(CHUNK_SIZE, entry["bytes"] - offset)
                fields = {"dataset_id": manifest["dataset_id"], "version": manifest["version"],
                          "path": entry["path"], "offset": offset, "length": length}
                if as_of is not None:
                    fields["as_of"] = as_of
                row = self.request("range", **fields)
                chunk = base64.b64decode(row["body_b64"], validate=True)
                if (row["path"], row["sha256"], row["bytes"], row["byte_offset"], len(chunk)) != (
                        entry["path"], entry["sha256"], entry["bytes"], offset, length):
                    raise ValueError("Center range disagrees with pinned member")
                buffered.write(chunk)
                check.update(chunk)
            if check.hexdigest() != entry["sha256"]:
                raise ValueError("Center original differs from the pinned member")
            buffered.seek(0)
            shutil.copyfileobj(buffered, destination)

    def read(self, manifest, members, *, as_of=None):
        selected = {entry["path"]: entry for entry in members}
        registered = {entry["path"]: entry for entry in manifest["files"]}
        if any(registered.get(path) != entry for path, entry in selected.items()):
            raise ValueError("Requested member does not belong to this publication")
        output = {}
        items = deque(selected.values())
        # Bound each result by source bytes as well as row count.
        while items:
            if items[0]["bytes"] > CHUNK_SIZE:
                entry = items.popleft()
                target = BytesIO()
                self.copy_large(manifest, entry, target, as_of=as_of)
                output[entry["path"]] = target.getvalue()
                continue
            group = []
            total = 0
            while items and len(group) < 128 and (not group or total + items[0]["bytes"] <= CHUNK_SIZE):
                entry = items.popleft()
                group.append(entry)
                total += entry["bytes"]
            fields = {"dataset_id": manifest["dataset_id"], "version": manifest["version"],
                      "paths": [item["path"] for item in group]}
            if as_of is not None:
                fields["as_of"] = as_of
            result = self.request("read", **fields)["entries"]
            if sorted(item["path"] for item in result) != sorted(fields["paths"]):
                raise ValueError("Center returned missing, repeated or unexpected members")
            for row in result:
                body = base64.b64decode(row["body_b64"], validate=True)
                expected = selected[row["path"]]
                if len(body) != expected["bytes"] or digest(body) != expected["sha256"]:
                    raise ValueError("Center original differs from the pinned member")
                output[row["path"]] = body
        return output


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("operation", choices=("list", "manifest", "read"))
    parser.add_argument("--dataset")
    parser.add_argument("--version")
    parser.add_argument("--manifest-sha256")
    parser.add_argument("--path", help="exact member path, writes original bytes to stdout")
    parser.add_argument("--as-of", help="center publication cutoff, with explicit UTC offset")
    args = parser.parse_args()
    reader = HistoryReader()
    if args.operation == "list":
        print(json.dumps(reader.request("list", **({"as_of": args.as_of} if args.as_of else {}))))
        return
    if not all((args.dataset, args.version, args.manifest_sha256)):
        parser.error("pinned reads require --dataset, --version and --manifest-sha256")
    manifest = reader.manifest(args.dataset, args.version, args.manifest_sha256, as_of=args.as_of)
    if args.operation == "manifest":
        print(json.dumps(manifest, ensure_ascii=False))
        return
    members = [entry for entry in manifest["files"] if entry["path"] == args.path]
    if len(members) != 1:
        parser.error("read requires an exact, unique --path in the manifest")
    if members[0]["bytes"] > CHUNK_SIZE:
        reader.copy_large(manifest, members[0], sys.stdout.buffer, as_of=args.as_of)
    else:
        sys.stdout.buffer.write(reader.read(manifest, members, as_of=args.as_of)[args.path])


if __name__ == "__main__":
    main()
