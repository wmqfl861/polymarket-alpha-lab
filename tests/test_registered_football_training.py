from collections import namedtuple
from datetime import date, datetime, timedelta, timezone
import json
import sys
from types import SimpleNamespace

import pytest

from tools.historical_replay import football
from tools.historical_replay import football_registered_inputs as inputs


def test_training_cli_uses_the_registered_center_without_opening_runtime(monkeypatch, tmp_path):
    seen = []

    def load(publication):
        seen.append(publication)
        return SimpleNamespace(receipt={"matches": 3967})

    monkeypatch.setattr(inputs, "load", load)
    monkeypatch.setattr(sys, "argv", ["football", "registered", "uninstalled-runtime", str(tmp_path), "--training-only"])
    football.main()
    assert seen == [inputs.PUBLICATION]
    assert json.loads((tmp_path / "football-five-registered-training.json").read_bytes()) == {"matches": 3967}


def test_unregistered_member_is_rejected_before_any_body_read():
    manifest = {"files": [{"path": path} for path in inputs.SEASON_PATHS]}
    manifest["files"].extend([{"path": "index.json"}, {"path": "seasons/bra/2026.json"}])
    reader = SimpleNamespace(manifest=lambda *args: manifest)
    with pytest.raises(ValueError, match="manifest"):
        inputs.load(reader=reader)


def test_a_match_on_the_split_day_is_ineligible_regardless_of_member_name():
    row = {"fixture_path": "/football/fixture", "source_path": "/football/results/",
           "league": "bra", "day": "2026-01-01"}
    with pytest.raises(ValueError, match="training period"):
        inputs.original_record(row, "bra")


def test_center_replaces_only_the_archived_training_slice_and_keeps_native_clock():
    game = namedtuple("Game", "id day")
    center = game("training", date(2025, 7, 1))
    after = game("later", date(2026, 1, 2))
    remote = game("provider", date(2026, 1, 3))
    future = game("unavailable", date(2026, 1, 5))
    archive = SimpleNamespace(matches={"bra": [game("old-copy", center.day), after]})
    study = SimpleNamespace(ARCHIVE_ZONE=timezone.utc, DAY=timedelta(days=1),
                            _provider_records=lambda *args: ([game("old-provider", center.day), future, remote], ()),
                            _history=lambda *args: (["untouched origin"], ()))
    clock = datetime(2026, 1, 6, 15, tzinfo=timezone.utc)
    assert inputs.history_for_clock(study, archive, "bra", {}, clock, [center]) == [center, after, remote]
    assert inputs.history_for_clock(study, archive, "bra", {}, clock, None) == ["untouched origin"]
