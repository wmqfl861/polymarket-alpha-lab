"""Store bounded public CLOB response bytes before decoding paper quotes."""

from __future__ import annotations

from hashlib import sha256
import json

import football_store


SCHEMA = """
CREATE TABLE IF NOT EXISTS football_notify.paper_book_response (
    response_sha256 text PRIMARY KEY CHECK (response_sha256 ~ '^[0-9a-f]{64}$'),
    raw_body bytea NOT NULL,
    first_received_at timestamptz NOT NULL,
    CHECK (encode(sha256(raw_body), 'hex') = response_sha256)
);
"""


class RetainedBook(dict):
    """The reference lives outside the upstream object's keys and its canonical digest."""

    def __init__(self, book, digest, index):
        super().__init__(book)
        self.response_reference = {
            "book_response_sha256": digest,
            "book_response_index": index,
        }


def retain(raw, received_at, decode):
    """Commit raw bytes first, then attach their reference to each decoded order book."""
    digest = sha256(raw).hexdigest()
    with football_store.connect() as db, db.transaction():
        db.execute("""
            INSERT INTO football_notify.paper_book_response (response_sha256, raw_body, first_received_at)
            VALUES (%s, %s, %s) ON CONFLICT (response_sha256) DO NOTHING
        """, (digest, raw, received_at))
    data = decode(raw)
    if isinstance(data, dict):
        return RetainedBook(data, digest, -1)
    if isinstance(data, list):
        return [RetainedBook(book, digest, i) if isinstance(book, dict) else book
                for i, book in enumerate(data)]
    return data


def readback(db, evidence, decode):
    """Verify wire SHA, selected book SHA and identity against the stored evidence."""
    response_sha = evidence["book_response_sha256"]
    index = evidence["book_response_index"]
    row = db.execute("""
        SELECT raw_body FROM football_notify.paper_book_response WHERE response_sha256 = %s
    """, (response_sha,)).fetchone()
    if row is None:
        raise ValueError("paper_book_archive_missing")
    raw = bytes(row["raw_body"])
    content = decode(raw)
    if index == -1 and isinstance(content, dict):
        book = content
    elif type(index) is int and isinstance(content, list) and 0 <= index < len(content):
        book = content[index]
    else:
        raise ValueError("paper_book_archive_index_invalid")
    canonical = json.dumps(book, sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
    if (sha256(raw).hexdigest() != response_sha or not isinstance(book, dict)
            or book.get("asset_id") != evidence["book_token_id"] or book.get("market") != evidence["book_condition_id"]
            or sha256(canonical.encode("utf-8")).hexdigest() != evidence["book_snapshot_sha256"]):
        raise ValueError("paper_book_archive_digest_mismatch")
    return book, len(raw)
