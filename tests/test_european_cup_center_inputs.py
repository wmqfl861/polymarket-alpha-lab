import json
from hashlib import sha256
from pathlib import Path

import pytest

from tools.historical_replay import european_cup_inputs as inputs
from tools.historical_replay import european_cups as cups


def encoded(value):
    return json.dumps(value, sort_keys=True).encode()


def digest(body):
    return sha256(body).hexdigest()


def test_default_uses_only_registered_sporting_members_and_checks_the_cache(monkeypatch):
    sport = {path: encoded([Path(path).name]) for path in (inputs.CUP_TABLE, inputs.XG_TABLE, *inputs.FOTMOB_TABLES)}
    files = {Path(path).name: inputs.CenterMember(body) for path, body in sport.items()}
    sources = {"2023": "fotmob", "2024": "fotmob", "2025": "understat"}
    key = inputs.cache_key(sources, files)
    reference = encoded({"source_digests": {Path(p).name: digest(b) for p, b in sport.items()},
                         "source_map": sources, "by_season": {}, "pooled_archived_metrics": {},
                         "archived_report_sha256": "a" * 64, "harness_sha256": inputs.ORIGINAL_HARNESS,
                         "cache_config_hash": key})
    cache = encoded({"config_hash": key, "days": {}})
    reference_path = inputs.REFERENCE.relative_to(inputs.registered.ROOT).as_posix()
    datasets = {
        (inputs.registered.DATASET, *inputs.registered.PUBLICATION): {reference_path: reference},
        inputs.CUP_PUBLICATION: {inputs.CUP_TABLE: sport[inputs.CUP_TABLE]},
        inputs.XG_PUBLICATION: {**{p: sport[p] for p in (inputs.XG_TABLE, *inputs.FOTMOB_TABLES)},
                                inputs.DAILY_FITS: cache},
    }
    monkeypatch.setattr(inputs, "REFERENCE_SHA256", digest(reference))
    monkeypatch.setattr(inputs, "DAILY_FITS_SHA256", digest(cache))

    class Reader:
        def __init__(self):
            self.calls = []

        def manifest(self, *publication):
            self.calls.append(publication)
            rows = [{"path": p, "sha256": digest(b)} for p, b in datasets[publication].items()]
            return {"publication": publication, "files": rows + [{"path": "unused", "sha256": "0" * 64}]}

        def read(self, manifest, members):
            data = datasets[manifest["publication"]]
            return {row["path"]: data[row["path"]] for row in members}

    reader = Reader()
    actual = inputs.center_inputs(reader=reader)
    assert reader.calls == list(datasets)
    assert {name: source.read_bytes() for name, source in actual.files.items()} == {
        Path(path).name: body for path, body in sport.items()
    }
    assert actual.cache == {"config_hash": key, "days": {}}
    datasets[inputs.CUP_PUBLICATION] = {}
    with pytest.raises(ValueError, match="registered WP-P5"):
        inputs.center_inputs(reader=reader)


def test_default_propagates_center_failure_without_using_origin_or_creating_output(tmp_path, monkeypatch):
    def offline():
        raise RuntimeError("Center read failed")

    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(inputs, "center_inputs", offline)
    (tmp_path / "two_season_report.json").write_bytes(b"unused")
    with pytest.raises(RuntimeError, match="Center read failed"):
        cups.main(["out.json"])
    assert not (tmp_path / "out.json").exists()


@pytest.mark.parametrize("explicit", (False, True))
def test_both_origin_spellings_validate_the_local_bytes(tmp_path, monkeypatch, explicit):
    archive = tmp_path / "origin"
    archive.mkdir()
    files = {}
    for name in ("ucl_uel_results_3seasons.json", "xg_understat_25.json"):
        path = archive / name
        path.write_bytes(encoded(name))
        files[name] = path
    sources = {"2025": "understat"}
    key = inputs.cache_key(sources, files)
    label = f"frozen+haircut_{round(cups.AWAY_HAIRCUT * 100):03d}"
    stats = {"label": label, "n_eval": 0}
    reference = {"inputs": {name: {"sha256": digest(p.read_bytes())} for name, p in files.items()},
                 "protocol": {"season_source_map": sources}, "pooled": {label: stats},
                 "seasons": {s: {"variants": {"corrector_grid": {label: stats}}} for s in cups.replay.EVAL_SEASONS},
                 "counts": {s: {"n_eval": 0} for s in cups.replay.EVAL_SEASONS}}
    (archive / "two_season_report.json").write_bytes(encoded(reference))
    (archive / f"day_cache_{key[:16]}.json").write_bytes(encoded({"config_hash": key}))
    monkeypatch.setattr(cups, "rescore", lambda data: {"source": data.cache["config_hash"]})
    monkeypatch.chdir(tmp_path)
    arguments = ["--origin", str(archive)] if explicit else [str(archive)]
    cups.main([*arguments, "out.json"])
    assert json.loads((tmp_path / "out.json").read_bytes()) == {"source": key}
    files["xg_understat_25.json"].write_bytes(b"changed")
    with pytest.raises(ValueError, match="archived input missing or changed"):
        cups.main([*arguments, "other.json"])
    assert not (tmp_path / "other.json").exists()
