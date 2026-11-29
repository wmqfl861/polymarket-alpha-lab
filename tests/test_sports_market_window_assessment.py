from datetime import UTC, date, datetime, time, timedelta
import json
from types import SimpleNamespace

import pytest

from polymarket_alpha_lab.papersim import euro_soccer_sources, operating_sports_capture
from tools.sports_market_windows import assess


FIRST = date(2026, 11, 30)
SECOND = FIRST + timedelta(weeks=1)
AS_OF = datetime(2026, 12, 16, tzinfo=UTC)


def archive(week, *, nba=(10, 9), por=(0, 0)):
    close = datetime.combine(week + timedelta(weeks=1), time(), tzinfo=UTC)
    reports = {}
    for league in operating_sports_capture.SCOPE.union(euro_soccer_sources.LEAGUES):
        scheduled, complete = {"nba": nba, "por": por}.get(league, (0, 0))
        reports[league] = {
            "week_start_utc": week.isoformat(), "as_of_utc": close.isoformat(),
            "leagues": {league: {"scheduled": scheduled, "all_three_complete": complete}},
        }
    return {"week_start_utc": week.isoformat(), "sealed_at_utc": (close + timedelta(minutes=1)).isoformat(),
            "first_collection_week_partial": False, "leagues": reports}


def test_exact_boundary_and_known_empty_league_week():
    result = assess.assess(FIRST, [archive(FIRST), archive(SECOND, nba=(11, 10))], as_of=AS_OF)
    assert result["status"] == "PASSED"
    assert result["target_fraction"] == "9/10"
    assert [r["status"] for r in result["weeks"]] == ["PASSED", "PASSED"]
    assert result["weeks"][0]["leagues"]["por"] == {
        "status": "NO_GAMES", "scheduled": 0, "all_three_complete": 0}
    assert result["weeks"][0]["leagues"]["nba"] == {
        "status": "PASSED", "scheduled": 10, "all_three_complete": 9}


def test_cannot_pool_leagues_or_weeks_round_the_rate_or_add_the_three_slots():
    first = archive(FIRST, nba=(1001, 900), por=(10000, 10000))
    actual = first["leagues"]["nba"]["leagues"]["nba"]
    actual["same_batch_complete"] = dict(lineup=1001, forward=1001, closing=1001)
    actual["three_window_rate"] = 0.9
    second = archive(SECOND, nba=(10000, 10000))
    result = assess.assess(FIRST, [first, second], as_of=AS_OF)
    assert result["status"] == result["weeks"][0]["leagues"]["nba"]["status"] == "BELOW_TARGET"
    assert result["weeks"][1]["leagues"]["nba"]["status"] == "PASSED"


def test_unknown_denominator_and_zero_week_never_supply_positive_evidence():
    first = archive(FIRST)
    first["leagues"]["por"]["leagues"]["por"] = {
        "scheduled": None, "schedule_gap": "independent_calendar_unavailable",
        "operating_inventory_only": {"scheduled": 1000, "all_three_complete": 1000}}
    second = archive(SECOND, nba=(0, 0))
    result = assess.assess(FIRST, [first, second], as_of=AS_OF)
    assert result["status"] == "INSUFFICIENT_EVIDENCE"
    assert [w["status"] for w in result["weeks"]] == ["INSUFFICIENT_EVIDENCE"] * 2
    assert result["weeks"][0]["leagues"]["por"]["scheduled"] is None
    assert result["weeks"][0]["leagues"]["por"]["reason"] == "independent_schedule_unavailable"
    assert {r["status"] for r in result["weeks"][1]["leagues"].values()} == {"NO_GAMES"}


@pytest.mark.parametrize(("dates", "reason"), [
    ((FIRST, None), "archive_missing"),
    ((FIRST, SECOND + timedelta(weeks=1)), "archive_week_mismatch"),
    ((FIRST, FIRST), "archive_week_mismatch"),
])
def test_missing_duplicate_or_nonconsecutive_archive(dates, reason):
    result = assess.assess(FIRST, [archive(w) if w else None for w in dates], as_of=AS_OF)
    assert result["status"] == "INSUFFICIENT_EVIDENCE"
    assert result["weeks"][1]["reason"] == reason


def test_initial_partial_week_premature_archive_and_unclosed_week_cannot_pass():
    partial = FIRST - timedelta(weeks=1)
    r = assess.assess(partial, [archive(partial), archive(FIRST)], as_of=AS_OF)
    assert r["weeks"][0]["reason"] == "not_a_full_collection_week"
    flag = archive(FIRST)
    flag["first_collection_week_partial"] = True
    r = assess.assess(FIRST, [flag, archive(SECOND)], as_of=AS_OF)
    assert r["weeks"][0]["reason"] == "archive_not_marked_full"
    early = archive(FIRST)
    early["sealed_at_utc"] = "2026-12-06T23:59:59Z"
    r = assess.assess(FIRST, [early, archive(SECOND)], as_of=datetime(2026, 12, 8, tzinfo=UTC))
    assert r["weeks"][0]["reason"] == "invalid_sealing_time"
    assert r["weeks"][1]["reason"] == "utc_week_not_closed"


def test_inconsistent_or_out_of_scope_archive_rejected():
    first, second = archive(FIRST), archive(SECOND)
    del first["leagues"]["nba"]
    second["leagues"]["new_league"] = {}
    r = assess.assess(FIRST, [first, second], as_of=AS_OF)
    assert r["status"] == "INSUFFICIENT_EVIDENCE"
    assert [w["reason"] for w in r["weeks"]] == ["registered_league_set_mismatch"] * 2
    first, second = archive(FIRST), archive(SECOND)
    first["leagues"]["nba"]["week_start_utc"] = SECOND.isoformat()
    second["leagues"]["nba"]["leagues"] = {"por": {"scheduled": 10, "all_three_complete": 10}}
    r = assess.assess(FIRST, [first, second], as_of=AS_OF)
    assert r["weeks"][0]["leagues"]["nba"]["reason"] == "league_week_mismatch"
    assert r["weeks"][1]["leagues"]["nba"]["reason"] == "league_report_mismatch"


@pytest.mark.parametrize(("expected", "complete", "reason"), [
    (True, 1, "invalid_denominator"), (10, True, "invalid_three_window_count"),
    (0, 1, "invalid_three_window_count"), (10, None, "invalid_three_window_count"),
    (10, 11, "invalid_three_window_count"), (-1, -1, "invalid_denominator"),
])
def test_impossible_or_missing_counts_cannot_pass(expected, complete, reason):
    r = assess.assess(FIRST, [archive(FIRST, nba=(expected, complete)), archive(SECOND)], as_of=AS_OF)
    assert r["status"] == "INSUFFICIENT_EVIDENCE"
    assert r["weeks"][0]["leagues"]["nba"]["reason"] == reason


def test_cli_archives_and_read_only_store_use_the_same_original_fields(tmp_path, monkeypatch, capsys):
    class Frozen(datetime):
        @classmethod
        def now(cls, tz=None):
            return AS_OF

    monkeypatch.setattr(assess, "datetime", Frozen)
    documents = {assess.WEEKLY_PREFIX + w.isoformat(): archive(w) for w in (FIRST, SECOND)}
    files = []
    for document in documents.values():
        path = tmp_path / (document["week_start_utc"] + ".json")
        path.write_text(json.dumps(document))
        files.append(str(path))
    assert assess.main(["--first-week", FIRST.isoformat(), "--archives", *files]) == 0
    exported = json.loads(capsys.readouterr().out)
    assert assess.main(["--first-week", FIRST.isoformat(), "--archives", files[0], str(tmp_path / "absent")]) == 1
    assert json.loads(capsys.readouterr().out)["weeks"][1]["reason"] == "archive_missing"
    reads = []
    connection = SimpleNamespace(read_only=False, close=lambda: None)

    def load(key):
        assert connection.read_only
        reads.append(key)
        return documents.get(key)

    monkeypatch.setattr(assess, "connect_managed", lambda root: connection)
    monkeypatch.setattr(assess.operating_sports_capture, "MarketStore", lambda conn: SimpleNamespace(latest=load))
    assert assess.main(["--first-week", FIRST.isoformat(), "--study-root", str(tmp_path)]) == 0
    assert json.loads(capsys.readouterr().out) == exported
    assert reads == list(documents)
    del documents[reads[1]]
    assert assess.main(["--first-week", FIRST.isoformat(), "--study-root", str(tmp_path)]) == 1
    assert json.loads(capsys.readouterr().out)["weeks"][1]["reason"] == "archive_missing"
