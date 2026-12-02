import json

import pytest

from tools.historical_replay.legacy_understat_inputs import (
    DATASET, MANIFEST_SHA256, VERSION, LegacyUnderstatInputs,
)


def test_historical_exports_use_their_original_paths_and_current_season_stays_local(tmp_path):
    directory = "soccer/raw/xg"
    calls = []

    class Reader:
        def manifest(self, dataset, version, pin):
            assert (dataset, version, pin) == (DATASET, VERSION, MANIFEST_SHA256)
            return {"files": [{"path": f"{directory}/{league}_2025.json"} for league in ("EPL", "La_liga")]}

        def read(self, manifest, members):
            calls.append([item["path"] for item in members])
            return {item["path"]: json.dumps(item["path"]).encode() for item in members}

    local = tmp_path / directory
    local.mkdir(parents=True)
    (local / "EPL_2026.json").write_text('"local"')
    (local / "EPL_2025.json").write_text('"outdated mirror"')
    inputs = LegacyUnderstatInputs(directory, root=tmp_path, reader=Reader())
    assert inputs.load("EPL", 2026) == "local"
    assert not calls
    assert inputs.load("EPL", "2025") == f"{directory}/EPL_2025.json"
    assert inputs.load("La_liga", 2025) == f"{directory}/La_liga_2025.json"
    assert len(calls) == 1

    class Broken(Reader):
        def read(self, manifest, members):
            raise RuntimeError("archive unavailable")

    with pytest.raises(RuntimeError, match="unavailable"):
        LegacyUnderstatInputs(directory, root=tmp_path, reader=Broken()).load("EPL", 2025)
