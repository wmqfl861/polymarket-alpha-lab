"""Boundary and transport recovery regressions for the finite archive publisher."""
from hashlib import sha256
import json
import os
from random import Random
import struct
import subprocess

from tools.shared_history import bulk_publish as bulk


def test_groups_visit_each_path_once_with_reuse_and_exact_byte_and_item_limits(monkeypatch):
    monkeypatch.setattr(bulk, "GROUP", 10)
    monkeypatch.setattr(bulk, "ITEMS", 3)
    specs = [("a", 6), ("a", 6), ("b", 4), ("c", 11), ("d", 1),
             ("known", 1000), ("d", 1), ("e", 9), ("b", 4)]
    rows = [dict(path=str(i), sha256=digest, bytes=size) for i, (digest, size) in enumerate(specs)]
    proved = {"known"}
    groups = []
    for group in bulk.groups(rows, proved):
        groups.append(group)
        proved.update(row["sha256"] for row in group)
    assert [[row["path"] for row in group] for group in groups] == [
        ["0", "1", "2"], ["3"], ["4", "5", "6"], ["7", "8"],
    ]
    assert [row for group in groups for row in group] == rows
    assert list(bulk.groups([], proved)) == []


def frame_indexes(data):
    size = struct.unpack_from(">I", data)[0]
    pos = 4 + size
    frames = []
    while pos < len(data):
        index, compressed = struct.unpack_from(">II", data, pos)
        pos += 8 + compressed
        frames.append((index, pos))
    assert pos == len(data)
    return frames


class LocalTransport:
    """Run the deployed receiver against a disposable local directory and truncate one push."""

    REMOTE = "C:/archive/client.cjs"

    def __init__(self, tmp_path, *, interrupt=True):
        self.environment = {"LOCALAPPDATA": str(tmp_path), "PATH": os.defpath}
        self.interrupt = interrupt
        self.attempts = []
        self.part_requests = []
        self.states = []

    def run_ssh(self, command, body, timeout=30):
        if command.startswith("node -e"):
            assert body == bulk.SERVER.read_bytes()
            return sha256(body).hexdigest().encode()
        action, group = command.rsplit(" ", 2)[-2:]
        if action == "push":
            indexes = frame_indexes(body)
            self.attempts.append([index for index, _ in indexes])
            if self.interrupt and len(self.attempts) == 1:
                # End while receiving the next frame. Part zero has already been fsynced.
                body = body[:indexes[0][1] + 3]
        elif action == "put":
            self.part_requests.append([index for index, _ in frame_indexes(body)])
        result = subprocess.run(["node", str(bulk.SERVER), action, group], input=body,
                                env=self.environment, capture_output=True, timeout=timeout)
        if result.returncode:
            raise RuntimeError("local transport interruption")
        if action == "status":
            self.states.append(json.loads(result.stdout)["missing"])
        return result.stdout


def test_sender_resumes_interrupted_multichunk_source_and_cleans_only_after_use(tmp_path, monkeypatch):
    monkeypatch.setattr(bulk.time, "sleep", lambda _: None)
    original = tmp_path / "source"
    original.write_bytes(b"a" * bulk.CHUNK + b"b" * bulk.CHUNK + b"sealed source tail")
    length = original.stat().st_size
    digest = sha256(original.read_bytes()).hexdigest()
    transport = LocalTransport(tmp_path)
    gateway = bulk.Gateway(transport, 15)
    staged = tmp_path / "pm-shared-history-bulk-v1" / digest
    with gateway.stage([(original, digest, length)]) as group:
        assert group == digest
        assert (staged / "body.bin").read_bytes() == original.read_bytes()
        assert transport.states == [[0, 1, 2], [1, 2]]
        assert transport.attempts == [[0, 1, 2], [1, 2]]
    assert not staged.exists()
    assert original.stat().st_size == length


def test_receiver_rejects_wrong_digest_and_can_resume_from_the_confirmed_part(tmp_path):
    first, second = b"first", b"second"
    digest = sha256(first + second).hexdigest()
    parts = [{"bytes": len(part), "sha256": sha256(part).hexdigest()} for part in (first, second)]
    header = bulk.json_bytes({"group": digest, "parts": parts})
    prefix = struct.pack(">I", len(header)) + header

    def frame(index, body):
        packed = subprocess.run(["zstd", "-q", "-c"], input=body, capture_output=True, check=True).stdout
        return struct.pack(">II", index, len(packed)) + packed

    def receiver(action, data):
        return subprocess.run(["node", str(bulk.SERVER), action, digest], input=data, capture_output=True,
                              env={"LOCALAPPDATA": str(tmp_path), "PATH": os.defpath}, timeout=20)

    invalid = receiver("push", prefix + frame(0, first) + frame(1, b"wrong!"))
    assert invalid.returncode != 0
    assert json.loads(receiver("status", prefix).stdout) == {"ready": False, "missing": [1]}
    result = receiver("push", prefix + frame(1, second))
    assert result.returncode == 0
    assert json.loads(result.stdout) == {"ready": True, "bytes": len(first + second), "sha256": digest}
    assert json.loads(receiver("status", prefix).stdout) == {"ready": True, "missing": []}
    assert json.loads(receiver("clean", b"").stdout) == {"clean": True}


def test_independent_ssh_stages_cover_the_missing_frames_once_and_assemble_original(tmp_path, monkeypatch):
    monkeypatch.setattr(bulk, "CHUNK", 384 * 1024)
    source = tmp_path / "original"
    source.write_bytes(Random(195).randbytes(6 * bulk.CHUNK))
    digest = sha256(source.read_bytes()).hexdigest()
    transport = LocalTransport(tmp_path, interrupt=False)
    gateway = bulk.Gateway(transport, 15, streams=3)
    with gateway.stage([(source, digest, source.stat().st_size)]) as group:
        staged = tmp_path / "pm-shared-history-bulk-v1" / group / "body.bin"
        assert staged.read_bytes() == source.read_bytes()
    assert gateway.measured
    assert len(transport.part_requests[0]) == 1
    first = transport.part_requests[0][0]
    assert transport.states == [list(range(6)), [i for i in range(6) if i != first]]
    assert sorted(i for indexes in transport.part_requests for i in indexes) == list(range(6))
    assert transport.attempts == [[]]  # Only the final assembly uses push.
