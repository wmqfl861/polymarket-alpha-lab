"""The ordinary football study keeps its registered inputs and controls on an established study day."""

from datetime import UTC, datetime, timedelta
import os
from pathlib import Path
import subprocess
import sys

from polymarket_alpha_lab.papersim.football_study import domestic, research, service
from tests.test_sports_paper_runtime_adoption import db, native


def test_registered_artifacts_and_business_day():
    assert len(research.COMPETITIONS) == 5
    assert len(research._ARCHIVE_HASHES) == 5
    for artifact in research._ARCHIVE_HASHES:
        research._verified_file(artifact)
    assert domestic._protocol().__name__.endswith(".wp_p4_walkforward")
    before = datetime(2026, 11, 28, 21, 59, 59, tzinfo=UTC)
    after = before + timedelta(seconds=1)
    assert str((before.astimezone(service.BEIJING) - timedelta(hours=6)).date()) == "2026-11-28"
    assert str((after.astimezone(service.BEIJING) - timedelta(hours=6)).date()) == "2026-11-29"


def test_missing_database_binding_fails_safely_without_driver(tmp_path):
    root = Path(__file__).resolve().parents[1]
    code = """import sys
sys.path.insert(0, sys.argv[1])
from polymarket_alpha_lab.papersim.football_study import __main__
assert 'psycopg' not in sys.modules
__main__.main([])
"""
    completed = subprocess.run(
        [sys.executable, "-I", "-S", "-B", "-c", code, str(root / "src")],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        env={"PATH": os.defpath, "HOME": str(tmp_path)},
    )
    assert completed.returncode == 1
    assert completed.stdout == ""
    assert completed.stderr.strip() == "football_study_failed_StoreError"


def test_existing_day_and_registry_skip_both_studies(db, monkeypatch):
    from psycopg.types.json import Jsonb

    connect, _ = db
    clock = datetime(2026, 11, 29, 0, 0, tzinfo=UTC)
    day = clock.date()
    monkeypatch.setattr(service.store, "db_now", lambda conn: clock)

    def unexpected(*args, **kwargs):
        raise AssertionError("a completed study must use its retained reports")

    monkeypatch.setattr(research, "optimize", unexpected)
    monkeypatch.setattr(domestic, "run_daily", unexpected)
    with connect() as connection:
        connection.execute("SET search_path = football_notify, pg_catalog")
        connection.execute(
            "INSERT INTO football_learning_study VALUES (%s,%s,%s,%s)",
            (day, clock, clock, Jsonb({"completed": True})),
        )
        connection.execute(
            "INSERT INTO football_domestic_study VALUES (%s,%s,%s)", (day, clock, Jsonb({"completed": True}))
        )
        connection.execute(
            "INSERT INTO source_cache VALUES (%s,%s)",
            ("research/1", Jsonb({"research": {"model_registry": {}}})),
        )
        first = service.models(connection, study=True)
        assert first == {
            "state": "complete",
            "scope_fixtures": 0,
            "fixtures": 0,
            "study": "already_recorded",
            "domestic_study": "already_recorded",
        }
        assert service.models(connection, study=True) == first
        assert connection.execute("SELECT count(*) AS n FROM source_cache").fetchone()["n"] == 2
        assert connection.execute("SELECT count(*) AS n FROM job").fetchone()["n"] == 0
