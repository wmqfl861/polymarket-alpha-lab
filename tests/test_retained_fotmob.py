from hashlib import sha256
from pathlib import Path

import pytest

from tools.historical_replay.retained_fotmob import RELEASES, RetainedMatches, rebuild_entries


def test_registered_members_share_a_read_and_an_unregistered_match_uses_legacy_handling(tmp_path):
    directory = tmp_path / "tools/fotmob_cache/md"
    paths = ["tools/fotmob_cache/md/11.json", "tools/fotmob_cache/md/12.json"]
    bodies = {path: path.encode() for path in paths}
    members = [{"path": path, "receipt_id": f"receipt-{i}", "bytes": len(bodies[path]),
                "sha256": sha256(bodies[path]).hexdigest()} for i, path in enumerate(paths)]
    registered = {r["path"]: r | {"center": {"batch_id": 36, "receipt_id": r["receipt_id"]}} for r in members}
    calls = []

    class Reader:
        def manifest(self, *release):
            assert release == RELEASES[36]
            return {"files": members}

        def read(self, manifest, selected):
            calls.append([entry["path"] for entry in selected])
            return dict(bodies)

    fixtures = [{"id": i} for i in (11, 99, 12)]
    held = RetainedMatches(directory, fixtures, reader=Reader(), source_root=tmp_path, registered=registered)
    assert held.read(directory / "99.json") is None
    assert held.read(directory / "11.json") == bodies[paths[0]]
    assert held.read(directory / "12.json") == bodies[paths[1]]
    assert calls == [paths]
    assert not directory.exists()

    class Offline:
        def manifest(self, *release):
            raise RuntimeError("center unavailable")

    unavailable = RetainedMatches(directory, fixtures, reader=Offline(), source_root=tmp_path, registered=registered)
    with pytest.raises(RuntimeError, match="center unavailable"):
        unavailable.read(directory / "11.json")
    custom = RetainedMatches(tmp_path / "explicit-other-cache", fixtures, reader=Offline(), source_root=tmp_path)
    assert custom.read(tmp_path / "explicit-other-cache" / Path(paths[0]).name) is None


def test_frozen_commit_and_checked_patch_rebuild_all_six_legacy_entrypoints(tmp_path):
    destination = tmp_path / "operational-readers"
    rebuild_entries(destination)
    assert len(list(destination.rglob("*.py"))) == 6
    with pytest.raises(ValueError, match="new reconstruction directory"):
        rebuild_entries(destination)
