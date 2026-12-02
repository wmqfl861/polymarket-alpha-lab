from hashlib import sha256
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
