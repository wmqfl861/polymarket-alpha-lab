from datetime import UTC, datetime, timedelta
from hashlib import sha256
import json

import pytest

from tools.historical_replay import book_history_inputs as inputs
from tools.historical_replay import entry_closing_marks


class Published:
    def __init__(self, publication):
        self.publication = publication
        self.members = []
        self.bodies = {}
        self.reads = []

    def add(self, raw, path, receipt, time):
        sha = sha256(raw).hexdigest()
        self.members.append({"path": path, "receipt_id": receipt, "bytes": len(raw),
                             "sha256": sha, "publisher_received_at": time.isoformat()})
        self.bodies[path] = raw
        return sha

    def manifest(self, *publication):
        assert publication == self.publication
        return {"files": self.members}

    def read(self, manifest, selected):
        self.reads.extend(row["path"] for row in selected)
        return {row["path"]: self.bodies[row["path"]] for row in selected}


def test_runtime_books_share_fetches_but_preserve_holding_windows_and_response_sha():
    publication = Published(inputs.RUNTIME)
    start = datetime(2026, 11, 30, 12, tzinfo=UTC)
    times = [start + timedelta(minutes=i) for i in range(5)]
    paths = []
    for i, time in enumerate(times):
        book = {"asset_id": "first" if i == 1 else "second", "market": "condition",
                "timestamp": time.isoformat(), "bids": [{"price": "0.4", "size": "1"}],
                "asks": [{"price": "0.6", "size": "1"}]}
        body = json.dumps([book]).encode()
        sha = sha256(body).hexdigest()
        path = f"clob-response/{sha}.json"
        publication.add(body, path, "runtime/orderbook/" + sha, time)
        paths.append(path)
    entries = [{"token": "first", "opened_at": times[0].isoformat(), "kickoff": times[2].isoformat()},
               {"token": "second", "opened_at": times[0].isoformat(), "kickoff": times[4].isoformat()}]
    for entry in entries:
        entry.update(_marks=[], condition_id="condition")
    inputs.RuntimeBooks(publication).fill(entries, times[2], entry_closing_marks.runtime_mark)
    assert publication.reads == paths[1:3]
    assert [r["operating_raw_batches_checked"] for r in entries] == [1, 2]
    assert [r["_marks"][0]["source_sha256"] for r in entries] == [path[14:-5] for path in paths[1:3]]
    assert [r["_marks"][0]["received_at"] for r in entries] == [t.isoformat() for t in times[1:3]]


@pytest.mark.parametrize("prefetch", (False, True))
def test_study_books_keep_original_request_receipt_time_and_batch(prefetch):
    publication = Published(inputs.STUDY)
    when = datetime(2026, 11, 30, 12, tzinfo=UTC)
    body = json.dumps([{"asset_id": "first"}, {"asset_id": "second"}]).encode()
    body_sha = sha256(body).hexdigest()
    request = {"url": inputs.archive.operating.pm.CLOB_BASE_URL + "/books", "method": "POST",
               "body": [{"token_id": "first"}, {"token_id": "second"}]}
    key = inputs.archive._NAMESPACE + "/requests/" + sha256(inputs.archive._encode(request)).hexdigest()
    receipt = {"request": request, "namespace": inputs.archive._NAMESPACE, "request_key": key,
               "requested_at": (when - timedelta(seconds=1)).isoformat(),
               "received_at": when.isoformat(), "body_sha256": body_sha}
    wire = json.dumps(receipt).encode()
    sha = sha256(wire).hexdigest()
    rpath, bpath = f"http-receipt/{sha}.json", f"http-body/{sha}.bin"
    publication.add(wire, rpath, "research/receipt/" + sha, when)
    publication.add(body, bpath, "research/response/" + sha, when)
    # Identical wire bytes under a different receipt must not replace the bound receipt path.
    other_key = "a" * 64
    publication.add(body, f"http-body/{other_key}.bin", "research/response/" + other_key,
                    when + timedelta(seconds=1))
    ref = {"receipt_sha256": sha, "sha256": body_sha, "received_at": when.isoformat()}
    document = {"received_at": when.isoformat(), "book_sha256": body_sha, "references": [ref]}
    archive = inputs.StudyPolymarketOriginals(None, publication)
    if prefetch:
        archive.prefetch_windows([document])
    assert archive.book(document) == (ref, json.loads(body))
    assert sorted(publication.reads) == sorted((rpath, bpath))
    publication.members[1]["publisher_received_at"] = (when + timedelta(seconds=1)).isoformat()
    with pytest.raises(ValueError, match="exact Polymarket acquisition"):
        archive.book(document)
