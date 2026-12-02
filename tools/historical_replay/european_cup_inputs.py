"""Resolve the fixed WP-P5 UEFA replay inputs, including its precomputed daily fits."""
from dataclasses import dataclass
from hashlib import sha256
import json
from pathlib import Path

from tools.historical_replay import legacy_understat_inputs as xg
from tools.historical_replay import registered_strategy_inputs as registered
from tools.historical_replay.shared_history_reader import HistoryReader


ORIGINAL_HARNESS = "e94a782dbdb9d2b765180b41145486b4d26c956cd0954fd6d99274476979011c"
REFERENCE = registered.RESEARCH / "sports-historical-20261128/european-cups.json"
REFERENCE_SHA256 = "5a6fccdef3dd7454969e51381533443e645781b1dfb9b3f7fb74f7dfd6d89b7e"
CUP_PUBLICATION = ("alpha-espn-uefa-club-source-originals", "2023-2026-sweep-originals-r1",
                   "93d5301f64fff50c69588a972c413aebe14bdb0768ae8d280a470ba1ffbf2c15")
XG_PUBLICATION = (xg.DATASET, xg.VERSION, xg.MANIFEST_SHA256)
CUP_TABLE = "football/uefa/archive/ucl_uel_results_3seasons.json"
XG_TABLE = "round25/raw/xg_understat_25.json"
FOTMOB_TABLES = ("fotmob_backfill/big5_2023.json", "fotmob_backfill/big5_2024.json")
DAILY_FITS = "review/wp_p5/two_season/day_cache_f7395bf7dd250748.json"
DAILY_FITS_SHA256 = "fac5910ca27e6ed7a65a636e3571d32cbdf0fc55a6381a995154c77a3e086295"


@dataclass(frozen=True)
class CenterMember:
    """The frozen replay mathematics consumes objects with Path.read_bytes()."""

    body: bytes

    def read_bytes(self):
        return self.body


@dataclass
class CupInputs:
    files: dict[str, Path | CenterMember]
    digests: dict
    sources: dict
    cache: dict
    archived_report_sha256: str
    expected_seasons: dict
    expected_pooled: dict


def cache_key(sources, files):
    identity = {"sources": sources, "extra": "full", "harness": ORIGINAL_HARNESS}
    hasher = sha256(json.dumps(identity, sort_keys=True).encode())
    names = ["ucl_uel_results_3seasons.json", "xg_understat_25.json"]
    names.extend(f"big5_{year}.json" for year in ("2023", "2024", "2025") if sources.get(year) == "fotmob")
    for name in names:
        hasher.update(sha256(files[name].read_bytes()).hexdigest().encode())
    return hasher.hexdigest()


def read_members(reader, publication, expected):
    manifest = reader.manifest(*publication)
    selected = [row for row in manifest["files"] if row["path"] in expected]
    if (len(selected) != len(expected)
            or {row["path"]: row["sha256"] for row in selected} != expected):
        raise ValueError("Center manifest lacks the registered WP-P5 inputs")
    return reader.read(manifest, selected)


def center_inputs(*, reader=None):
    reader = reader or HistoryReader()
    reference = json.loads(registered.registered_file(REFERENCE, REFERENCE_SHA256, registered.PUBLICATION,
                                                     reader=reader))
    digests = reference["source_digests"]
    cups = read_members(reader, CUP_PUBLICATION, {CUP_TABLE: digests[Path(CUP_TABLE).name]})
    sources = {p: digests[Path(p).name] for p in (XG_TABLE, *FOTMOB_TABLES)}
    histories = read_members(reader, XG_PUBLICATION, {**sources, DAILY_FITS: DAILY_FITS_SHA256})
    cache = json.loads(histories.pop(DAILY_FITS))
    files = {Path(path).name: CenterMember(body) for path, body in (cups | histories).items()}
    key = cache_key(reference["source_map"], files)
    if (key != reference["cache_config_hash"] or key != cache["config_hash"]
            or reference["harness_sha256"] != ORIGINAL_HARNESS):
        raise ValueError("WP-P5 fit cache identity mismatch")
    return CupInputs(files, digests, reference["source_map"], cache, reference["archived_report_sha256"],
                     {season: row["archive_metrics"] for season, row in reference["by_season"].items()},
                     reference["pooled_archived_metrics"])


def origin_inputs(archive, mirror, label, seasons):
    raw = (archive / "two_season_report.json").read_bytes()
    archived = json.loads(raw)
    files, digests = {}, {}
    for original, receipt in archived["inputs"].items():
        name = Path(original).name
        paths = (archive / name, mirror / name, Path(original))
        source = next((p for p in paths if p.is_file() and sha256(p.read_bytes()).hexdigest() == receipt["sha256"]), None)
        if source is None:
            raise ValueError("WP-P5 archived input missing or changed: " + name)
        files[name], digests[name] = source, receipt["sha256"]
    sources = archived["protocol"]["season_source_map"]
    key = cache_key(sources, files)
    cache = json.loads((archive / f"day_cache_{key[:16]}.json").read_bytes())
    if cache["config_hash"] != key:
        raise ValueError("WP-P5 fit cache identity mismatch")
    expected = {season: archived["seasons"][season]["variants"]["corrector_grid"][label] for season in seasons}
    if any(stats["n_eval"] != archived["counts"][season]["n_eval"] for season, stats in expected.items()):
        raise ValueError("Changed archived evaluation fixture count")
    return CupInputs(files, digests, sources, cache, sha256(raw).hexdigest(), expected, archived["pooled"][label])
