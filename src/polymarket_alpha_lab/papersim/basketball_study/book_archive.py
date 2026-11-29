"""Daily basketball research routines from the registered paper_book_archive source."""
from __future__ import annotations
from hashlib import sha256
from . import database as football_store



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
