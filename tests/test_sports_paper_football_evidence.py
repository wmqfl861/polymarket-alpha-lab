"""Smoke-test the standalone football evidence command on an empty adopted database."""

from contextlib import contextmanager
import json
from pathlib import Path
import subprocess
import sys

from polymarket_alpha_lab.papersim.football_evidence import __main__ as cli
from tests.test_sports_paper_runtime_adoption import db as db, native as native


def test_command_imports_without_database_driver(tmp_path):
    source = Path(__file__).resolve().parents[1] / "src"
    program = """import sys
sys.path.insert(0, sys.argv[1])
from polymarket_alpha_lab.papersim.football_evidence import __main__ as cli
assert 'psycopg' not in sys.modules
cli.main([])
"""
    result = subprocess.run(
        [sys.executable, "-I", "-S", "-B", "-c", program, str(source)],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        env={"PATH": "/usr/bin:/bin"},
    )
    assert result.returncode == 1
    assert result.stdout == ""
    assert result.stderr.strip() == "football_evidence_failed_StoreError"


def test_read_only_preflight_and_empty_normal_run(db, monkeypatch, capsys):
    connect, _ = db

    @contextmanager
    def open_session(*, read_only):
        with connect() as connection:
            connection.execute("SET search_path = football_notify, pg_catalog")
            if read_only:
                connection.execute("SET default_transaction_read_only=on")
            yield connection

    monkeypatch.setattr(cli.service, "connect", open_session)
    cli.main(["--check-database"])
    assert json.loads(capsys.readouterr().out) == {"state": "ready", "task": "evidence"}
    with open_session(read_only=True) as connection:
        assert connection.execute("SELECT COUNT(*) AS n FROM source_cache").fetchone()["n"] == 0

    cli.main([])
    summary = json.loads(capsys.readouterr().out)
    assert summary == {
        "state": "collected",
        "closing_fixtures": 0,
        "closing_quotes": 0,
        "forecast_fixtures": 0,
        "observations": 0,
        "recommendation_contracts": 0,
        "settling_fixtures": 0,
        "results": 0,
    }
    with open_session(read_only=True) as connection:
        row = connection.execute(
            "SELECT payload FROM source_cache WHERE cache_key = 'football_learning/evidence'"
        ).fetchone()
    cached = row["payload"]
    assert cached.pop("observed_at")
    assert cached == summary


def test_retained_batch_member_uses_the_original_market_and_time(monkeypatch):
    from contextlib import nullcontext
    from datetime import UTC, datetime, timedelta
    from hashlib import sha256

    from polymarket_alpha_lab.papersim.basketball_study import book_archive
    from polymarket_alpha_lab.papersim.football_evidence import collect

    received = datetime(2026, 11, 29, 13, tzinfo=UTC)
    kickoff = received + timedelta(minutes=20)
    earliest = received - collect.feed.BOOK_AGE
    fresh = {"market": "example", "asset_id": "1", "timestamp": str(int(received.timestamp() * 1000)),
             "asks": [{"price": "0.5", "size": "1000"}], "bids": [{"price": "0.4", "size": "10"}]}
    raw = json.dumps([fresh | {"asset_id": "2"}, fresh], indent=2).encode()
    digest = sha256(raw).hexdigest()
    writes = []

    class Archive:
        def transaction(self):
            return nullcontext()

        def execute(self, statement, args):
            writes.append(args)

    monkeypatch.setattr(book_archive.football_store, "connect", lambda: nullcontext(Archive()))
    monkeypatch.setattr(collect.feed.pm, "_fetch_bytes", lambda *args, **kwargs: (raw, received))
    book, at = collect.feed._book_batch(["1", "2"], lambda: received, 1000)["1"]
    assert writes == [(digest, raw, received)]
    assert book.response_reference == {"book_response_sha256": digest, "book_response_index": 1}
    quote = collect._quote("example", "1", book, at, kickoff, earliest)
    assert quote == collect._quote("example", "1", fresh, at, kickoff, earliest)
    assert (quote["ask"], quote["bid"], quote["entry_price"], quote["filled_usd"]) == (0.5, 0.4, 0.5, 250.0)

    assert collect._quote("different", "1", book, at, kickoff, earliest) is None
    assert collect._quote("example", "2", book, at, kickoff, earliest) is None
    assert collect._quote("example", "1", book, at, received, earliest) is None
    assert collect._quote("example", "1", book, at + collect.feed.BOOK_AGE + timedelta(seconds=1), kickoff, earliest) is None
    for bad in ({"timestamp": str(int((at + timedelta(seconds=1)).timestamp() * 1000))},
                {"bids": [{"price": "0.7", "size": "1"}]}, {"asks": [{"price": "0.2"}]}):
        member = book_archive.RetainedBook(fresh | bad, digest, 1)
        assert collect._quote("example", "1", member, at, kickoff, earliest) is None

    class OtherMapping(dict):
        pass

    assert collect._quote("example", "1", OtherMapping(fresh), at, kickoff, earliest) is None
