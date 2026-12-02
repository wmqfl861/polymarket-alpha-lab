from collections import Counter
import gzip
from hashlib import sha256
import json
import os
from pathlib import Path
import stat

import pytest

from tools.historical_replay import restore_legacy_source
from tools.historical_replay import retained_fotmob_calendars as calendars
from tools.historical_replay.shared_history_fotmob_cache import verify_producers


BIG_FIVE_CALENDAR = f"{calendars.BIG_FIVE}/leagues_47_2023.json"
ADJACENT_SEASON = f"{calendars.BIG_FIVE}/leagues_47_2024.json"
CHAMPIONSHIP = f"{calendars.OTHER_LEAGUES}/leagues_48_2025.json"
ORIGIN = ("origin", "version", "manifest-digest")
CATALOG = calendars.SEASON_FILES[0]


@pytest.fixture
def center(monkeypatch):
    bodies = {BIG_FIVE_CALENDAR: b'{"league":47}\r\n', ADJACENT_SEASON: b'{"year":2024}\n',
              CHAMPIONSHIP: b'{"league":48}\n'}
    members = {
        path: {"path": path, "receipt_id": f"receipt-{n}", "sha256": sha256(body).hexdigest(), "bytes": len(body)}
        for n, (path, body) in enumerate(bodies.items())
    }
    records = []
    for path, entry in members.items():
        release = dict(zip(("dataset_id", "version", "manifest_sha256"), ORIGIN))
        release["receipt_id"] = entry["receipt_id"]
        records.append(json.dumps({
            "source_path": path, "sha256": entry["sha256"], "bytes": entry["bytes"],
            "mtime_ns": 12345, "mode": "0o644", "center_releases": [release],
        }))
    registration = "\n".join(records).encode()
    pin = CATALOG, len(registration), sha256(registration).hexdigest()
    monkeypatch.setattr(calendars, "SEASON_FILES", pin)
    monkeypatch.setattr(restore_legacy_source, "SEASON_FILES", pin)

    class Reader:
        def __init__(self):
            self.files = {**bodies, CATALOG: gzip.compress(registration)}
            self.members = members
            self.reads = Counter()
            self.manifests = Counter()

        def manifest(self, *key):
            self.manifests[key] += 1
            if key == calendars.REGISTRATION:
                return {"files": [{"path": CATALOG}]}
            assert key == ORIGIN
            return {"files": list(self.members.values())}

        def read(self, manifest, entries):
            entry, = entries
            assert entry in manifest["files"]
            name = entry["path"]
            self.reads[name] += 1
            return {name: self.files[name]}

    return Reader()


def test_registered_paths_reuse_pinned_metadata_and_never_write_bodies(center, tmp_path, monkeypatch):
    monkeypatch.setattr(calendars, "SOURCE_ROOT", tmp_path)
    monkeypatch.setenv("PM_HISTORY_READER", str(tmp_path / "reader"))
    monkeypatch.setattr(calendars, "HistoryReader", lambda command: center)
    for name in (BIG_FIVE_CALENDAR, CHAMPIONSHIP, BIG_FIVE_CALENDAR):
        path = tmp_path / name
        assert calendars.calendar_bytes(path) == center.files[name]
        assert not path.exists()
    assert center.reads == {CATALOG: 1, BIG_FIVE_CALENDAR: 2, CHAMPIONSHIP: 1}
    assert center.manifests == {calendars.REGISTRATION: 1, ORIGIN: 1}


@pytest.mark.parametrize("damage", ["registration", "receipt", "truncated", "body", "unavailable"])
def test_registered_calendar_fails_closed_on_damaged_or_unavailable_center(damage, center, tmp_path, monkeypatch):
    monkeypatch.setattr(calendars, "SOURCE_ROOT", tmp_path)
    if damage == "registration":
        center.files[CATALOG] = gzip.compress(b"wrong registration")
    elif damage == "receipt":
        center.members[BIG_FIVE_CALENDAR]["receipt_id"] = "wrong"
    elif damage == "truncated":
        center.files[BIG_FIVE_CALENDAR] = center.files[BIG_FIVE_CALENDAR][:-1]
    elif damage == "body":
        center.files[BIG_FIVE_CALENDAR] = center.files[BIG_FIVE_CALENDAR].replace(b"47", b"41")
    else:
        def offline(*args):
            raise RuntimeError("reader offline")
        monkeypatch.setattr(center, "manifest", offline)
    path = tmp_path / BIG_FIVE_CALENDAR
    with pytest.raises(RuntimeError if damage == "unavailable" else ValueError):
        calendars.calendar_bytes(path, reader=center)
    assert not path.exists()
    if damage in ("registration", "receipt", "unavailable"):
        assert center.reads[BIG_FIVE_CALENDAR] == 0


def test_local_files_custom_directories_and_current_season_keep_original_behavior(center, tmp_path, monkeypatch):
    root = tmp_path / "archive"
    monkeypatch.setattr(calendars, "SOURCE_ROOT", root)
    historical = root / ADJACENT_SEASON
    historical.parent.mkdir(parents=True)
    historical.write_bytes(b"existing invalid JSON\n")
    assert calendars.calendar_bytes(historical, reader=center) == historical.read_bytes()
    with pytest.raises(ValueError):
        json.loads(calendars.calendar_bytes(historical, reader=center))
    historical.unlink()
    historical.symlink_to("missing-target")
    with pytest.raises(FileNotFoundError):
        calendars.calendar_bytes(historical, reader=center)
    for path in (root / calendars.BIG_FIVE / "leagues_47_2026.json", tmp_path / "elsewhere" / BIG_FIVE_CALENDAR):
        assert calendars.calendar_bytes(path, reader=center) is None
    custom = tmp_path / "elsewhere" / BIG_FIVE_CALENDAR
    custom.parent.mkdir(parents=True)
    custom.write_bytes(b"explicit local copy")
    assert calendars.calendar_bytes(custom, reader=center) == custom.read_bytes()
    assert calendars.calendar_bytes(BIG_FIVE_CALENDAR, reader=center, source_root=tmp_path / "elsewhere") == custom.read_bytes()
    current = root / calendars.OTHER_LEAGUES / "leagues_48_2026.json"
    current.parent.mkdir(parents=True)
    current.write_bytes(b"local current season\n")
    assert calendars.calendar_bytes(current, reader=center) == current.read_bytes()
    assert not center.manifests and not center.reads
    historical.unlink()
    assert calendars.calendar_bytes(historical, reader=center) == center.files[ADJACENT_SEASON]
    assert not historical.exists()
    alias = tmp_path / "alias"
    alias.symlink_to(root, target_is_directory=True)
    assert calendars.calendar_bytes(alias / CHAMPIONSHIP, reader=center) == center.files[CHAMPIONSHIP]


def test_former_big_five_path_ignores_a_stale_copy_even_during_center_outage(center, tmp_path, monkeypatch):
    monkeypatch.setattr(calendars, "SOURCE_ROOT", tmp_path)
    local = tmp_path / BIG_FIVE_CALENDAR
    local.parent.mkdir(parents=True)
    local.write_bytes(b'{"stale":true}')
    assert calendars.calendar_bytes(local, reader=center, source_root=tmp_path / "elsewhere") == center.files[BIG_FIVE_CALENDAR]
    assert center.reads[BIG_FIVE_CALENDAR] == 1

    def offline(*args):
        raise RuntimeError("reader offline")

    monkeypatch.setattr(center, "manifest", offline)
    with pytest.raises(RuntimeError, match="offline"):
        calendars.calendar_bytes(local, reader=center)
    assert local.read_bytes() == b'{"stale":true}'


def test_installed_entry_rebuild_and_producer_verification_are_exact(tmp_path, monkeypatch):
    rebuilt = tmp_path / "entry"
    previous_umask = os.umask(0o077)
    try:
        calendars.rebuild_backfill(rebuilt)
    finally:
        os.umask(previous_umask)
    assert sha256(rebuilt.read_bytes()).hexdigest() == calendars.BACKFILL_AFTER
    assert stat.S_IMODE(rebuilt.stat().st_mode) == 0o755
    with pytest.raises(FileExistsError):
        calendars.rebuild_backfill(rebuilt)
    root = tmp_path / "paper-sim"
    calendars.rebuild_entries(root)
    entry = root / calendars.BACKFILL
    assert sha256(entry.read_bytes()).hexdigest() == calendars.BACKFILL_BEFORE
    rebuilt.replace(entry)
    with pytest.raises(ValueError, match="producer"):
        verify_producers(root)
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    verify_producers(root)
    entry.write_bytes(entry.read_bytes() + b"\n")
    with pytest.raises(ValueError, match="producer"):
        verify_producers(root)
