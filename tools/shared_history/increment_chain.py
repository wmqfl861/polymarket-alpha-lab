"""Verify Alpha's increment against the coverage published on the ordinary read channel."""

import json
from datetime import datetime


COVERAGE = "alpha-history-increment-coverage"
SOURCES = ("study_cumulative", "runtime_cumulative")


def incremental_dataset(name):
    return (name == COVERAGE or name == "alpha-runtime-orderbook-responses-increments"
            or name.startswith("alpha-research-") and name.endswith("-increments"))


def published_predecessor(reader, after, *, current=None):
    versions = reader.request("list")["entries"]
    coverage = sorted((v for v in versions if v["dataset_id"] == COVERAGE), key=lambda v: v["batch_id"])
    if current is not None:
        # A retry of a fully published immutable catalog may follow later increments.
        found = next((v for v in coverage if v["version"] == current["version"]), None)
        if found:
            if found["manifest_sha256"] != current["manifest_sha256"]:
                raise ValueError("increment version already has a different coverage manifest")
            coverage = [v for v in coverage if v["batch_id"] < found["batch_id"]]
    if not coverage:
        raise ValueError("no published predecessor coverage for this increment")
    last = coverage[-1]
    identity = {k: last[k] for k in ("batch_id", "version", "manifest_sha256")}
    manifest = reader.manifest(COVERAGE, last["version"], last["manifest_sha256"])
    summaries = [f for f in manifest["files"] if f["path"] == "summary.json"]
    if len(summaries) != 1:
        raise ValueError("expected one published coverage summary")
    summary = json.loads(reader.read(manifest, summaries)["summary.json"])
    if datetime.fromisoformat(summary["through_inclusive_utc"]) != after:
        raise ValueError("increment must start at the published predecessor's closing time")
    return identity, summary


def check_lower(source, previous, lower):
    upper = previous[source]["upper"]
    for field in ("rows", "bytes", "inventory_sha256"):
        if field == "inventory_sha256" and field not in upper:
            continue  # The two published v1 windows retained counts and bytes only.
        if lower.get(field) != upper[field]:
            raise ValueError(f"{source} predecessor boundary differs in {field}; reconcile old digests before publishing")
