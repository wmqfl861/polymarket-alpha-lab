"""Exercise the installed or staged NCAA focus adapter without fetching prices or sending messages."""
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
import json
import subprocess

import basketball_focus as focus


NOW = datetime(2026, 12, 3, 1, tzinfo=UTC)
TIP = NOW + timedelta(hours=4)


def fixture(key, league):
    return {"id": key, "revision": 3, "kickoff": TIP, "info": {"id": key, "league": league}}


def projection(row):
    return {"model_version": focus.college.VERSION, "revision": row["revision"], "kickoff": TIP.isoformat(),
            "model_observed_at": NOW.isoformat(), "ratings_through": "2026-11-30", "official_id": "9",
            "home_id": "19", "away_id": "28", "neutral": False, "home_probability": 0.61, "source_url": None}


class Connection:
    info = SimpleNamespace(dbname="fixture_test", user="fixture_test_role")

    def __init__(self, fixtures, nba=()):
        self.fixtures = fixtures
        self.nba = list(nba)

    def execute(self, sql, args=()):
        if "to_regclass" in sql:
            return SimpleNamespace(fetchone=lambda: {"ready": True})
        if "info->>'league'='nba'" in sql:
            return SimpleNamespace(fetchall=lambda: self.nba)
        assert "last_seen BETWEEN" in sql and "missing_scans<2" in sql and "fixture_state='scheduled'" in sql
        return SimpleNamespace(fetchall=lambda: self.fixtures)


def test_focus_reads_same_revision_and_applies_existing_limit_after_verified_forecast(monkeypatch):
    men = [fixture(f"male-{i}", "cbb") for i in range(5)]
    women = [fixture("female", "cwbb")]
    regular = {"id": "nba", "info": {"league": "nba"}}
    db = Connection(men + women, [regular])
    forecasts = {row["id"]: projection(row) for row in men[1:] + women}
    forecasts[men[1]["id"]]["revision"] -= 1
    forecasts[men[2]["id"]]["model_observed_at"] = (NOW + timedelta(seconds=1)).isoformat()
    monkeypatch.setattr(focus, "COLLEGE_FIXTURES_PER_LEAGUE", 1)

    def child(command, **kwargs):
        assert command[1:4] == ["-I", "-B", "-m"] and command[-1].endswith("basketball_scan.focus_input_reader")
        assert kwargs["env"] == {"PAL_PG_DATABASE": "fixture_test", "PAL_PG_ROLE": "fixture_test_role"}
        requested = json.loads(kwargs["input"])
        assert requested["as_of"] == NOW.isoformat()
        assert requested["fixtures"] == [[r["id"], 3, TIP.isoformat()] for r in men + women]
        return SimpleNamespace(stdout=json.dumps({"state": "complete", "forecasts": forecasts}).encode())

    monkeypatch.setattr(focus.subprocess, "run", child)
    chosen = focus._fixtures(db, NOW, TIP)
    assert [row["id"] for row in chosen] == ["nba", "male-3", "female"]
    assert chosen[1]["model_observed_at"] == NOW and chosen[2]["home_probability"] == 0.61


def test_unavailable_reader_only_uses_old_eligible_rows_and_reports_fallback(monkeypatch, capsys):
    source = fixture("first-frozen", "cbb")
    regular = {"id": "nba", "info": {"league": "nba"}}
    db = Connection([source], [regular])

    def timed_out(*args, **kwargs):
        raise subprocess.TimeoutExpired("local reader", 8)

    monkeypatch.setattr(focus.subprocess, "run", timed_out)
    monkeypatch.setattr(focus, "_frozen_college_rows", lambda conn, args, moment: [source])
    assert focus._fixtures(db, NOW, TIP) == [regular, source]
    summary = json.loads(capsys.readouterr().err)["ncaa_focus"]
    assert summary == {"stage": "current_reader_unavailable_frozen_inputs", "leagues": {"cbb": 1, "cwbb": 0}}


def test_new_focus_input_still_requires_live_official_match_and_uses_its_scoreboard(monkeypatch):
    eligible = fixture("eligible", "cbb") | projection(fixture("eligible", "cbb")) | {"kickoff": TIP}
    wrong_id = eligible | {"id": "rejected", "official_id": "10"}
    source = "https://example.invalid/registered-scoreboard"
    board = {"url": source}
    offered = []
    monkeypatch.setattr(focus, "_fixtures", lambda *args: [eligible, wrong_id])
    monkeypatch.setattr(focus.college_source, "board", lambda *args: board)
    monkeypatch.setattr(focus.college_source, "_event_day", lambda *args: ({"9": ({}, board)}, True))
    monkeypatch.setattr(focus.college_source, "_matching_fixture", lambda *args, **kwargs: {
        "id": "9", "home_id": "19", "away_id": "28", "neutral": False})
    monkeypatch.setattr(focus, "_college_market", lambda row, *args: offered.append(row))
    assert focus.candidates(None, NOW, TIP) == []
    assert [(row["id"], row["source_url"]) for row in offered] == [("eligible", source)]
