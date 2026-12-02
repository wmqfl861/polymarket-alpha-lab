from hashlib import sha256
import json
import stat

import pytest

from tools.historical_replay import restore_legacy_source as recovery


def test_restore_requires_original_receipt_and_preserves_existing_output(monkeypatch, tmp_path):
    data = b"archived\r\n"
    digest = sha256(data).hexdigest()
    path = "season/stats.json"
    mode, mtime = 0o640, 1700000000123456789
    record = (("dataset", "version", "pin"), "first-receipt", digest, len(data), mode, mtime)
    monkeypatch.setattr(recovery, "recovery_record", lambda reader, name: record)

    class Reader:
        def __init__(self, receipt):
            self.entry = {"path": path, "receipt_id": receipt, "sha256": digest, "bytes": len(data)}

        def manifest(self, *key):
            assert key == record[0]
            return {"files": [self.entry]}

        def read(self, manifest, selected):
            assert selected == [self.entry]
            return {path: data}

    output = tmp_path / "recovered"
    with pytest.raises(ValueError, match="receipt"):
        recovery.restore(Reader("other-receipt"), path, output)
    assert not output.exists()
    result = recovery.restore(Reader("first-receipt"), path, output)
    assert result["sha256"] == digest and output.read_bytes() == data
    assert (stat.S_IMODE(output.stat().st_mode), output.stat().st_mtime_ns) == (mode, mtime)
    with pytest.raises(FileExistsError):
        recovery.restore(Reader("first-receipt"), path, output)


def test_basketball_working_copy_uses_its_registered_alias_and_receipt(tmp_path):
    body = b"historical games\r\n"
    key = "europe-basketball/E2018.json"
    meta = dict(path=key, receipt_id="origin", sha256=sha256(body).hexdigest(), bytes=len(body))
    source_pin = ("alpha-basketball", "registered", "pin")
    first = dict(meta, dataset_id=source_pin[0], version=source_pin[1], manifest_sha256=source_pin[2],
                 working_copy_class="research-replay-extraction", relative_path="E2018.json",
                 mode=0o600, mtime_ns=1700000000000000001)
    second = dict(first, working_copy_class="delivery-replay-extraction", mode=0o640,
                  mtime_ns=1700000000000000002)
    record = {"format": "alpha-old-basketball-working-copy-restore-v1", "files": [first, second]}

    class Reader:
        def manifest(self, *pin):
            if pin == recovery.BASKETBALL_REGISTRATION:
                return {"files": [{"path": recovery.BASKETBALL_FILES}]}
            assert pin == source_pin
            return {"files": [meta]}

        def read(self, manifest, selected):
            assert selected == manifest["files"]
            if selected[0]["path"] == recovery.BASKETBALL_FILES:
                return {recovery.BASKETBALL_FILES: json.dumps(record).encode()}
            return {key: body}

    target = tmp_path / "copy"
    reader = Reader()
    with pytest.raises(ValueError, match="No unique"):
        recovery.restore(reader, "E2018.json", target, copy_class="discovery-probe-alias")
    second["receipt_id"] = "other-observation"
    with pytest.raises(ValueError, match="receipt"):
        recovery.restore(reader, "E2018.json", target, copy_class="delivery-replay-extraction")
    assert not target.exists()
    second["receipt_id"] = meta["receipt_id"]
    recovery.restore(reader, "E2018.json", target, copy_class="delivery-replay-extraction")
    assert target.read_bytes() == body
    assert (stat.S_IMODE(target.stat().st_mode), target.stat().st_mtime_ns) == (second["mode"], second["mtime_ns"])
