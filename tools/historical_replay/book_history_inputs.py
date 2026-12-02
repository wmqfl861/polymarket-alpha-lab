"""Read the registered CLOB responses for historical replay, retaining each receipt and wire batch."""

from datetime import datetime
from functools import lru_cache
from hashlib import sha256
from itertools import batched
import json

from polymarket_alpha_lab.papersim import sports_focus_archive as archive
from tools.historical_replay.shared_history_reader import HistoryReader


RUNTIME = ("alpha-runtime-orderbook-responses", "20261201T234000Z",
           "b13aa75a0773097464fa472a943e25595dee13571c40245b8e83e63a54f67919")
STUDY = ("alpha-research-polymarket", "20261201T234000Z-r2",
         "d5186f69224415b5dedeff79dad33e15c3eb9d6ce5fa43181b6faf95a1d652a9")


class RuntimeBooks:
    def __init__(self, reader=None):
        self.reader = reader or HistoryReader()
        self.manifest = self.reader.manifest(*RUNTIME)

    def fill(self, entries, end, consume):
        periods = [(datetime.fromisoformat(row["opened_at"]), datetime.fromisoformat(row["kickoff"]), row)
                   for row in entries]
        for _, _, row in periods:
            row["operating_raw_batches_checked"] = 0
        selected = []
        for member in self.manifest["files"]:
            digest = member["sha256"]
            if (member["path"] != f"clob-response/{digest}.json" or member["receipt_id"] != "runtime/orderbook/" + digest):
                raise ValueError("Unexpected identity in the runtime book publication")
            received = datetime.fromisoformat(member["publisher_received_at"])
            targets = [row for opened, kickoff, row in periods if opened < received < kickoff and received <= end]
            if targets:
                selected.append((received, member, targets))
        # A single retrieval can serve several held positions; marking still examines
        # each whole original independently for its own token, condition and time.
        for group in batched(sorted(selected, key=lambda item: (item[0], item[1]["sha256"])), 32):
            bodies = self.reader.read(self.manifest, [member for _, member, _ in group])
            for received, member, targets in group:
                raw = bodies[member["path"]]
                if sha256(raw).hexdigest() != member["sha256"]:
                    raise ValueError("Operating original body digest mismatch")
                for row in targets:
                    row["operating_raw_batches_checked"] += 1
                    consume(row, raw, received, member["sha256"])


class StudyPolymarketOriginals(archive.Originals):
    """Local query indexes and provider results with pinned Polymarket receipt and response bytes."""

    def __init__(self, connection, reader=None):
        super().__init__(connection)
        self.reader = reader or HistoryReader()
        self.manifest = self.reader.manifest(*STUDY)
        self.paths = {row["path"]: row for row in self.manifest["files"]}
        self.by_digest = {row["sha256"]: row for row in self.paths.values()
                          if row["path"].startswith(("http-receipt/", "http-body/"))}
        self.prefetched = {}
        self.body_receipts = {}
        self.center_wire = lru_cache(maxsize=24)(self._wire)

    def prefetch_windows(self, windows):
        requested = set()
        for doc in windows:
            book_sha = doc.get("book_sha256")
            if book_sha is None:
                continue
            for ref in doc.get("references", ()):
                key = ref["receipt_sha256"]
                requested.update((f"http-receipt/{key}.json", f"http-body/{key}.bin"))
                if ref["sha256"] == book_sha:
                    break
            for digest in doc.get("gamma_and_book_sha256s", ()):
                member = self.by_digest.get(digest)
                if member is not None:
                    requested.add(member["path"])
            if "references" not in doc:
                for key, receipt in self.body_at(archive.stamp(doc["received_at"])):
                    if receipt["body_sha256"] == book_sha and receipt["request"]["method"] == "POST":
                        requested.update((f"http-receipt/{key}.json", f"http-body/{key}.bin"))
        selected = [self.paths[path] for path in sorted(requested) if path in self.paths]
        self.prefetched = self.reader.read(self.manifest, selected)

    def _wire(self, path):
        member = self.paths[path]
        body = self.prefetched[path] if path in self.prefetched else self.reader.read(self.manifest, [member])[path]
        if sha256(body).hexdigest() != member["sha256"]:
            raise ValueError("Study original body digest mismatch")
        return body

    def _raw(self, digest):
        if digest in self.body_receipts:
            return self.center_wire(self.body_receipts[digest])
        member = self.by_digest.get(digest)
        return self.center_wire(member["path"]) if member is not None else super()._raw(digest)

    @staticmethod
    def _polymarket(receipt):
        return receipt["request"]["url"].startswith(
            (archive.operating.pm.GAMMA_BASE_URL + "/", archive.operating.pm.CLOB_BASE_URL + "/"))

    def receipt(self, ref):
        receipt = super().receipt(ref)
        if self._polymarket(receipt):
            key = ref["receipt_sha256"]
            received = archive.stamp(ref["received_at"])
            for path, identity, sha in (
                (f"http-receipt/{key}.json", "research/receipt/" + key, key),
                (f"http-body/{key}.bin", "research/response/" + key, ref["sha256"]),
            ):
                row = self.paths.get(path)
                if (not row or row["receipt_id"] != identity or row["sha256"] != sha
                        or archive.stamp(row["publisher_received_at"]) != received):
                    raise ValueError("Center lacks this exact Polymarket acquisition and response")
            self.body_receipts[ref["sha256"]] = f"http-body/{key}.bin"
        return receipt

    def response(self, ref):
        receipt = self.receipt(ref)
        if self._polymarket(receipt):
            body = self.center_wire(f"http-body/{ref['receipt_sha256']}.bin")
            return receipt, json.loads(body)
        return receipt, self.body(ref["sha256"])
