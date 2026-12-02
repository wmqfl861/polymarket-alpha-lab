"""Reconstruct and verify the historical basketball CSV prefixes from their pinned publications."""

import argparse
from collections import defaultdict
import csv
from hashlib import sha256
import heapq
from io import BytesIO
import json
import re

from tools.historical_replay.shared_history_reader import HistoryReader


VERSION = "20261202-preholdout-prefix-r1"
PUBLICATIONS = {
    "games": ("alpha-kaggle-europe-club-basketball-results",
              "2baeaaf5aeed990ade28bb6385609de184711da050fc265a663db6503c08454f"),
    "prices": ("alpha-kaggle-europe-club-basketball-price-history",
               "6a2a2ff83df1ba67adf230df541a4f9160fafcb9f339ccf056239a94ece37b56"),
}
REGISTER = "provenance/source-register.json"


def _records(body):
    raw = bytearray()

    def physical_lines():
        for line in BytesIO(body):
            raw.extend(line)
            yield line.decode("utf-8")

    for row in csv.reader(physical_lines(), strict=True):
        yield row, bytes(raw)
        raw.clear()


def _group_rows(parts, bodies, header):
    for number, part in enumerate(sorted(parts, key=lambda item: item["part"]), 1):
        if part["part"] != number or part["parts"] != len(parts):
            raise ValueError("incomplete or repeated historical shard part")
        records = _records(bodies[part["path"]])
        columns, original = next(records, ([], b""))
        if original != header or columns[:1] != ["game_id"]:
            raise ValueError("historical shard headers differ")
        count = 0
        for fields, raw in records:
            if len(fields) != len(columns) or not fields[0].isascii() or not fields[0].isdecimal():
                raise ValueError("invalid historical CSV record")
            if part["table"] == "games" and fields[1:3] != [part["league"], part["season"]]:
                raise ValueError("game is filed under a different league or season")
            count += 1
            yield int(fields[0]), raw
        if count != part["rows"]:
            raise ValueError("historical shard row count differs")


def _reconstruct(register, read_members):
    by_table = defaultdict(list)
    for entry in register["members"]:
        name = entry["table"] + ".csv"
        if name not in register["tables"]:
            raise ValueError("shard belongs to an unregistered table")
        by_table[name].append(entry)
    report = {}
    for name, details in register["tables"].items():
        members = by_table[name]
        expected_rows = details.get("game_count", details.get("rows"))
        if not members:
            if expected_rows != 0:
                raise ValueError("nonempty historical source lacks published shards")
            # These tables published no header/body. Only the source boundary is attested.
            stop = details.get("stop")
            report[name] = {"eligible_rows": 0, "first_unproved_id": stop["game_id"] if stop else None,
                            "stored_body_files": 0}
            continue
        bodies = read_members(members)
        groups = defaultdict(list)
        for entry in members:
            body = bodies[entry["path"]]
            if len(body) != entry["bytes"] or sha256(body).hexdigest() != entry["sha256"]:
                raise ValueError("historical shard differs from its registered length or SHA-256")
            groups[entry["league"], entry["season"]].append(entry)
        _, header = next(_records(bodies[members[0]["path"]]), ([], b""))
        checksum, size, count = sha256(header), len(header), 0
        previous_id = -1
        streams = (_group_rows(parts, bodies, header) for parts in groups.values())
        # Equal-ID quotes stay in their original order within a game's season and parts.
        for game_id, raw in heapq.merge(*streams, key=lambda item: item[0]):
            if game_id < previous_id or (game_id == previous_id and name == "games.csv"):
                raise ValueError("invalid original game ID order")
            previous_id = game_id
            checksum.update(raw)
            size += len(raw)
            count += 1
        digest = checksum.hexdigest()
        expected_size = details.get("source_prefix_bytes", details.get("source_prefix_bytes_including_header"))
        if (digest, size, count) != (details["source_prefix_sha256"], expected_size, expected_rows):
            raise ValueError("shards do not reconstruct the registered source prefix")
        report[name] = {"verified_source_prefix_sha256": digest, "verified_source_prefix_bytes": size,
                        "eligible_rows": count, "stored_body_files": len(members)}
    return report


def verify(spec, directory):
    """Verify an existing readback spool of blobs named by their registered SHA-256."""
    def blob(digest):
        if not re.fullmatch(r"[0-9a-f]{64}", digest):
            raise ValueError("invalid registered SHA-256")
        return (directory / digest).read_bytes()

    pin = spec["_manifest_registry_sha"]
    raw = blob(pin)
    if sha256(raw).hexdigest() != pin or json.loads(raw) != spec["evidence"]:
        raise ValueError("source register differs from pinned center provenance")
    return _reconstruct(spec["evidence"], lambda entries: {e["path"]: blob(e["sha256"]) for e in entries})


def verify_publication(reader, publication):
    dataset, pin = PUBLICATIONS[publication]
    manifest = reader.manifest(dataset, VERSION, pin)
    files = {entry["path"]: entry for entry in manifest["files"]}
    register = json.loads(reader.read(manifest, [files[REGISTER]])[REGISTER])
    members = register["members"]
    if (len(files) != len(manifest["files"]) or len(files) != len(members) + 1
            or files.keys() != {REGISTER, *(item["path"] for item in members)}):
        raise ValueError("source register does not identify the complete pinned publication")
    for entry in members:
        pinned = files[entry["path"]]
        if any(entry[key] != pinned[key] for key in ("sha256", "bytes", "receipt_id")):
            raise ValueError("source register disagrees with a pinned member")
    return _reconstruct(register, lambda entries: reader.read(manifest, [files[e["path"]] for e in entries]))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("publication", choices=PUBLICATIONS)
    args = parser.parse_args()
    print(json.dumps(verify_publication(HistoryReader(), args.publication), sort_keys=True))


if __name__ == "__main__":
    main()
