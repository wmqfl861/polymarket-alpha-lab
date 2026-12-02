import base64
from hashlib import sha256
import json

import pytest

from tools.historical_replay.shared_history_reader import HistoryReader
from tools.shared_history.read_gateway import read_request


def publication():
    body = b'raw season\r\n'
    member = {"path": 'season/matches.csv', "bytes": len(body), "sha256": sha256(body).hexdigest()}
    data = {"dataset_id": "test-history", "version": "r1", "format": "shared-history-v1", "files": [member]}
    return body, data


def test_pinned_read_rejects_corruption_partial_responses_and_unknown_members(monkeypatch):
    reader = HistoryReader()
    raw, manifest = publication()
    member = manifest["files"][0]
    encoded = json.dumps(manifest).encode()
    expected = sha256(encoded).hexdigest()
    response = {"manifest_b64": base64.b64encode(encoded)}
    monkeypatch.setattr(reader, "request", lambda *args, **kwargs: response)
    assert reader.manifest("test-history", "r1", expected) == manifest
    with pytest.raises(ValueError, match="differs"):
        reader.manifest("test-history", "r1", "0" * 64)
    response.clear()
    response["entries"] = [{"path": member["path"], "body_b64": base64.b64encode(raw)}]
    assert reader.read(manifest, [member]) == {member["path"]: raw}
    response["entries"][0]["body_b64"] = base64.b64encode(raw[::-1])
    with pytest.raises(ValueError, match="differs"):
        reader.read(manifest, [member])
    response["entries"].clear()
    with pytest.raises(ValueError, match="missing"):
        reader.read(manifest, [member])
    with pytest.raises(ValueError, match="belong"):
        reader.read(manifest, [dict(member, path="elsewhere")])


def test_only_installed_scope_controls_view_and_center_cutoff_is_explicit():
    queries = []

    def query(sql):
        queries.append(sql)
        return b""

    assert read_request({"op": "list", "as_of": "2026-12-01T23:30:00Z"}, "shared", query) == {"entries": []}
    assert "sports_history_access.shared_versions" in queries[0] and "published_at <=" in queries[0]
    assert "BEGIN TRANSACTION READ ONLY" in queries[0]
    with pytest.raises(ValueError, match="unknown"):
        read_request({"op": "list", "scope": "alpha"}, "shared", query)
    with pytest.raises(ValueError, match="time zone"):
        read_request({"op": "list", "as_of": "2026-12-01T23:30:00"}, "shared", query)
    with pytest.raises(LookupError, match="unavailable"):
        read_request({"op": "read", "dataset_id": "test-history", "version": "r1",
                      "paths": ["not-found'"]}, "shared", query)
    assert "not-found'" not in queries[-1]


def test_large_object_is_read_in_order_and_withheld_on_bad_final_chunk(monkeypatch):
    from io import BytesIO
    from tools.historical_replay import shared_history_reader

    monkeypatch.setattr(shared_history_reader, "CHUNK_SIZE", 4)
    reader = HistoryReader()
    raw, manifest = publication()
    member = manifest["files"][0]
    corrupt = False
    offsets = []

    def get(op, **fields):
        assert op == "range"
        assert fields["as_of"] == "2026-12-01T23:30:00Z"
        offset, length = fields["offset"], fields["length"]
        offsets.append(offset)
        part = raw[offset:offset+length]
        if corrupt and offset:
            part = bytes(length)
        return {"body_b64": base64.b64encode(part), "path": member["path"], "bytes": member["bytes"],
                "sha256": member["sha256"], "byte_offset": offset}

    monkeypatch.setattr(reader, "request", get)
    assert reader.read(manifest, [member], as_of="2026-12-01T23:30:00Z")[member["path"]] == raw
    assert offsets == list(range(0, len(raw), 4))
    corrupt = True
    target = BytesIO()
    with pytest.raises(ValueError, match="differs"):
        reader.copy_large(manifest, member, target, as_of="2026-12-01T23:30:00Z")
    assert target.getvalue() == b""
