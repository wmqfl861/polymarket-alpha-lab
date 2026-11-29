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
