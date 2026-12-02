import gzip
from hashlib import sha256
import json
from pathlib import Path

import pytest

from tools.historical_replay import retained_fotmob as cache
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


def test_missing_inventory_uses_the_match_reader_without_writing_and_existing_corruption_is_fatal(tmp_path, monkeypatch):
    dataset, version, pin = RELEASES[36]
    path = "tools/fotmob_cache/md/77.json"
    body = b'{"id":77}'
    member = {"path": path, "sha256": sha256(body).hexdigest(), "bytes": len(body), "receipt_id": "fixture-77"}
    item = {"source_path": path, "sha256": member["sha256"], "bytes": len(body),
            "center": {"batch_id": 36, "dataset_id": dataset, "version": version, "manifest_sha256": pin,
                       "member_path": path, "receipt_id": member["receipt_id"]}}
    original = (json.dumps(item) + "\n").encode()
    packed = gzip.compress(original, mtime=0)
    inventory = tmp_path / "absent.jsonl"
    monkeypatch.setattr(cache, "INVENTORY", inventory)
    monkeypatch.setattr(cache, "INVENTORY_BYTES", len(original))
    monkeypatch.setattr(cache, "INVENTORY_SHA256", sha256(original).hexdigest())
    monkeypatch.setattr(cache, "INVENTORY_GZIP_BYTES", len(packed))
    monkeypatch.setattr(cache, "INVENTORY_GZIP_SHA256", sha256(packed).hexdigest())
    metadata = {"path": cache.INVENTORY_MEMBER, "sha256": cache.INVENTORY_GZIP_SHA256, "bytes": len(packed)}
    calls = []

    class Reader:
        def manifest(self, *release):
            calls.append(release)
            assert release in (cache.INVENTORY_RELEASE, RELEASES[36])
            return {"files": [metadata] if release == cache.INVENTORY_RELEASE else [member]}

        def read(self, manifest, selected):
            assert selected == manifest["files"]
            name = selected[0]["path"]
            calls.append(name)
            return {name: packed if name == cache.INVENTORY_MEMBER else body}

    reader = Reader()
    monkeypatch.setattr(cache, "_installed_reader", lambda command: reader)
    directory = (tmp_path / path).parent
    consumer = RetainedMatches(directory, [{"id": 77}], source_root=tmp_path)
    assert consumer.read(tmp_path / path) == body
    assert cache.registration(reader) == {path: item}
    assert calls == [cache.INVENTORY_RELEASE, cache.INVENTORY_MEMBER, RELEASES[36], path]
    assert not list(tmp_path.iterdir())
    inventory.write_bytes(b"corrupt")
    with pytest.raises(ValueError, match="registered SHA-256"):
        cache.registration(reader)
    assert len(calls) == 4


@pytest.mark.parametrize("fault", ["unavailable", "member digest", "compressed digest", "decompressed digest",
                                    "oversize", "trailing member"])
def test_cold_registration_integrity_and_scope_fail_closed(tmp_path, monkeypatch, fault):
    data = b"a" * 16
    packed = gzip.compress(data, mtime=0)
    if fault == "trailing member":
        packed += gzip.compress(b"", mtime=0)
    monkeypatch.setattr(cache, "INVENTORY", tmp_path / "missing")
    monkeypatch.setattr(cache, "INVENTORY_BYTES", len(data) - (fault == "oversize"))
    monkeypatch.setattr(cache, "INVENTORY_SHA256", "0" * 64)
    monkeypatch.setattr(cache, "INVENTORY_GZIP_BYTES", len(packed))
    monkeypatch.setattr(cache, "INVENTORY_GZIP_SHA256", sha256(packed).hexdigest())

    class Reader:
        def manifest(self, *release):
            assert release == cache.INVENTORY_RELEASE
            if fault == "unavailable":
                raise RuntimeError("center unavailable")
            return {"files": [{"path": cache.INVENTORY_MEMBER, "bytes": len(packed),
                              "sha256": "0" * 64 if fault == "member digest" else cache.INVENTORY_GZIP_SHA256}]}

        def read(self, manifest, selected):
            assert fault != "member digest"
            return {cache.INVENTORY_MEMBER: bytes(len(packed)) if fault == "compressed digest" else packed}

    with pytest.raises(RuntimeError if fault == "unavailable" else ValueError):
        cache.registration(Reader())
    assert not list(tmp_path.iterdir())
