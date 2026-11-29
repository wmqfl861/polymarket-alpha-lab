"""Closed UTC weeks resume by league and keep the first published evidence."""
from datetime import UTC, date, datetime, timedelta
import json
import os
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace

import pytest

from polymarket_alpha_lab.papersim import euro_soccer_coverage as europe
from tests.test_papersim_report_store_native import _managed_test_postgres, repo  # noqa: F401
from tools.sports_market_windows import operating


WEEK = date(2026, 11, 23)
MONDAY = datetime(2026, 11, 30, tzinfo=UTC)
ENTRY = Path(__file__).resolve().parents[1] / "tools/sports_market_windows/operating.py"


def test_earliest_missing_week_only_becomes_due_at_utc_monday():
    closed = {operating.WEEKLY_PREFIX + WEEK.isoformat()}
    assert operating.due_week(set(), MONDAY - timedelta(microseconds=1)) is None
    assert operating.due_week(set(), MONDAY) == WEEK
    assert operating.due_week(closed, MONDAY) is None
    assert operating.due_week(closed, MONDAY + timedelta(weeks=3)) == MONDAY.date()


def test_seal_one_league_per_tick_and_resume_oldest_missing_week(monkeypatch):
    documents = {}
    calls = []
    monkeypatch.setattr(operating.capture, "SCOPE", frozenset({"nba"}))
    monkeypatch.setattr(operating.european_sources, "LEAGUES", {"bel1": object()})
    connection = SimpleNamespace(close=lambda: None)
    monkeypatch.setattr(operating, "connect_managed", lambda root: connection)
    archive = SimpleNamespace(
        keys=lambda prefix: {key for key in documents if key.startswith(prefix)},
        records=lambda prefix: [(key, doc) for key, doc in documents.items() if key.startswith(prefix)],
        save=documents.setdefault,
    )
    monkeypatch.setattr(operating.capture, "MarketStore", lambda conn: archive)
    inventory_calls = []
    def read_inventory(conn, start, end, leagues):
        inventory_calls.append((start, end, leagues))
        return []
    monkeypatch.setattr(operating, "inventory", read_inventory)
    def european(root, week, *, leagues):
        calls.append((week, leagues))
        return {"leagues": {"bel1": {"scheduled": None, "schedule_gap": "independent_calendar_unavailable"}}}
    def domestic(root, infos, week, football, basketball, leagues):
        calls.append((week, leagues))
        return {"leagues": {"nba": {"scheduled": 9}}}
    monkeypatch.setattr(operating, "read_coverage", european)
    monkeypatch.setattr(operating, "weekly", domestic)
    def connect(*, read_only):
        assert read_only
        return connection
    args = (None, SimpleNamespace(connect=connect), None, None)
    assert operating.seal_week(*args, MONDAY - timedelta(microseconds=1)) is None
    assert not documents
    now = MONDAY + timedelta(weeks=1)  # Recovery after the first two weeks have closed.
    for offset in range(2):
        start = WEEK + timedelta(weeks=offset)
        assert operating.seal_week(*args, now) is None
        assert operating.seal_week(*args, now) is None
        assert operating.seal_week(*args, now) == start.isoformat()
        sealed = documents[operating.WEEKLY_PREFIX + start.isoformat()]
        assert sealed["first_collection_week_partial"] is (offset == 0)
        assert "two_week_assessment" not in sealed
        assert sealed["leagues"]["bel1"]["leagues"]["bel1"]["scheduled"] is None
        assert sealed["leagues"]["nba"]["leagues"]["nba"]["scheduled"] == 9
    assert operating.seal_week(*args, now + timedelta(minutes=1)) is None
    assert calls == [(week, {league}) for week in (WEEK, MONDAY.date()) for league in ("bel1", "nba")]
    assert [end - start for start, end, _ in inventory_calls] == [timedelta(days=7)] * 2



@pytest.mark.parametrize(("complete", "expected"), [(9, "PASSED"), (8, "BELOW_TARGET"), (None, "INSUFFICIENT_EVIDENCE")])
def test_existing_weekly_capture_seals_the_registered_two_week_result(monkeypatch, complete, expected):
    first = MONDAY.date()
    second = first + timedelta(weeks=1)
    observed = MONDAY + timedelta(weeks=2, minutes=1)
    monkeypatch.setattr(operating.capture, "SCOPE", frozenset({"nba"}))
    monkeypatch.setattr(operating.european_sources, "LEAGUES", {})

    def part(week, scheduled, count):
        closed = datetime.combine(week + timedelta(weeks=1), MONDAY.time(), tzinfo=UTC)
        return {"week_start_utc": week.isoformat(), "as_of_utc": closed.isoformat(),
                "leagues": {"nba": {"scheduled": scheduled, "all_three_complete": count}}}

    first_report = {"week_start_utc": first.isoformat(), "first_collection_week_partial": False,
                    "sealed_at_utc": (MONDAY + timedelta(weeks=1, minutes=1)).isoformat(),
                    "leagues": {"nba": part(first, 10, 9)}}
    prefix = operating.WEEKLY_PREFIX
    documents = {
        prefix + WEEK.isoformat(): {"first_collection_week_partial": True},
        prefix + first.isoformat(): first_report,
        "sports-market-coverage-league-v1/" + second.isoformat() + "/nba":
            part(second, None if complete is None else 10, complete),
    }
    store = SimpleNamespace(
        keys=lambda prefix: {k for k in documents if k.startswith(prefix)},
        records=lambda prefix: [(k, v) for k, v in documents.items() if k.startswith(prefix)],
        latest=documents.get,
        save=documents.setdefault,
    )
    monkeypatch.setattr(operating, "connect_managed", lambda root: SimpleNamespace(close=lambda: None))
    monkeypatch.setattr(operating.capture, "MarketStore", lambda conn: store)
    assert operating.seal_week(None, None, None, None, observed) == second.isoformat()
    sealed = documents[prefix + second.isoformat()]
    measurement = sealed["two_week_assessment"]
    assert measurement["status"] == expected
    assert measurement == operating.assess(first, [first_report, sealed], as_of=observed)
    assert "two_week_assessment" not in first_report
    assert operating.seal_week(None, None, None, None, observed + timedelta(minutes=1)) is None
    assert documents[prefix + second.isoformat()] is sealed


def test_european_schedule_gap_does_not_hide_other_denominators(monkeypatch):
    connection = SimpleNamespace(close=lambda: None)
    monkeypatch.setattr(europe, "connect_managed", lambda root: connection)
    fixture = SimpleNamespace(phase="regular", league="por", season="2026/2027", fixture_id="a",
                              home_id="h", away_id="v", kickoff=MONDAY - timedelta(days=2))
    monkeypatch.setattr(europe.sources, "parse_calendar", lambda *args, **kwargs: [fixture])
    def fetch(url, **kwargs):
        if url == europe.sources.calendar_url("bel1", "2026/2027"):
            raise ValueError("euro_study_public_response_invalid")
        return SimpleNamespace(raw=b"fixture", sha256="a" * 64, receipt_sha256="b" * 64, received_at=MONDAY)
    study = SimpleNamespace(fetch=fetch, records=lambda prefix: [])
    monkeypatch.setattr(europe, "StudyStore", lambda conn: study)
    report = europe.read_coverage(None, WEEK, leagues={"por", "bel1"})
    assert report["leagues"]["bel1"] == {"scheduled": None, "schedule_gap": "independent_calendar_unavailable"}
    assert report["leagues"]["por"]["scheduled"] == 1
    assert report["calendars"]["por"][0]["receipt_sha256"] == "b" * 64
    def corrupt(*args, **kwargs):
        raise ValueError("euro_study_cached_receipt_invalid")
    study.fetch = corrupt
    with pytest.raises(ValueError, match="cached_receipt_invalid"):
        europe.read_coverage(None, WEEK, leagues={"por"})


def test_archived_week_cli_validates_the_utc_monday_as_a_direct_script():
    result = subprocess.run([sys.executable, str(ENTRY), "archive", "--repo-root", ".",
                             "--week-start", "2026-11-24"], capture_output=True, text=True)
    assert result.returncode == 2
    assert "archived UTC Monday" in result.stderr


@pytest.mark.skipif(os.environ.get("POLYMARKET_ALPHA_LAB_RUN_NATIVE_PROJECT_POSTGRES") != "1",
                    reason="explicit native papersim proof is opt-in")
def test_archive_cli_reads_the_original_seal_from_isolated_postgres(repo, monkeypatch):
    root, _ = repo
    report = {"week_start_utc": WEEK.isoformat(), "first_collection_week_partial": True, "leagues": {}}
    command = [sys.executable, str(ENTRY), "archive", "--repo-root", str(root), "--week-start", WEEK.isoformat()]
    with _managed_test_postgres(root, monkeypatch) as (_, connection):
        absent = subprocess.run(command, capture_output=True, text=True)
        assert absent.returncode == 1 and "week has not been sealed" in absent.stderr
        archive = operating.capture.MarketStore(connection)
        key = operating.WEEKLY_PREFIX + WEEK.isoformat()
        assert archive.save(key, report) == report
        assert archive.save(key, {"changed": True}) == report
        loaded = subprocess.run(command, capture_output=True, text=True)
        assert loaded.returncode == 0
        assert json.loads(loaded.stdout) == report
