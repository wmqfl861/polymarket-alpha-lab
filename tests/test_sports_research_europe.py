from contextlib import nullcontext
from datetime import timedelta
from hashlib import sha256

import pytest

from tools.analysis import sports_research_europe as europe


AT = europe.REGISTERED + timedelta(days=1)


class StudyRead:
    def __init__(self, windows=(), events=None):
        self.conn = self
        self.windows = windows
        self.events = events or {}

    def transaction(self):
        return nullcontext()

    def execute(self, sql, parameters):
        assert sql.startswith("SELECT") and parameters[-1].endswith("/" + europe.NAMESPACE)
        return self

    def fetchall(self):
        return self.windows

    def latest(self, key):
        return self.events.get(key)


def sealed(*, received=AT, key_league="por", book=True):
    kickoff = (received + timedelta(minutes=24)).isoformat()
    body = "a" * 64 if book else None
    window = {"league": "por", "fixture_id": "10", "home_id": "3", "away_id": "7", "kickoff": kickoff,
              "slot": "forward", "received_at": received.isoformat(), "book_sha256": body,
              "gamma_and_book_sha256s": [body] if body else []}
    key = f"{europe.NAMESPACE}{key_league}/10/3-7/{kickoff}/forward"
    raw = europe.archive.document_bytes(key, window)
    return europe.archive._document_source(key), raw, sha256(raw).hexdigest()


def test_separate_five_league_model_gap_and_bound_window_without_network():
    last = sealed()
    db = StudyRead([sealed(received=AT - timedelta(minutes=5)), last], {
        europe.archive._CALENDAR_PAUSE: {"category": "http_refused", "failed_utc": AT.isoformat(), "http_status": 401}})
    read = europe.league_status(db, AT)
    assert set(read["leagues"]) == {"bel1", "nor", "por", "scop", "tur"}
    assert read["calendar"]["status"] == "paused" and read["calendar"]["http_status"] == 401
    assert all(r["winner_simulation_gap"] == "registered_winner_variants_missing" for r in read["leagues"].values())
    assert [r["window_sha256"] for r in read["leagues"]["por"]["fresh_windows"]] == [last[-1]]
    assert all(not r["fresh_windows"] for k, r in read["leagues"].items() if k != "por")
    assert europe.league_status(StudyRead(events=db.events), AT - timedelta(seconds=1))["calendar"] == {"status": "active"}


def test_incomplete_window_has_no_invented_book_and_forged_binding_fails():
    incomplete = sealed(book=False)
    row, = europe.league_status(StudyRead([incomplete]), AT)["leagues"]["por"]["fresh_windows"]
    assert row["book_sha256"] is None
    with pytest.raises(ValueError, match="identity_mismatch"):
        europe.league_status(StudyRead([sealed(key_league="nor")]), AT)
    with pytest.raises(ValueError, match="digest_mismatch"):
        europe.league_status(StudyRead([(*incomplete[:2], "0" * 64)]), AT)
