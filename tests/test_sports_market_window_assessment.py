from datetime import UTC, date, datetime, timedelta
import json
from types import SimpleNamespace

import pytest

from tests.sports_window_archive_sample import archive, seal_sample
from tools.sports_market_windows import assess


FIRST = date(2026, 11, 30)
SECOND = FIRST + timedelta(weeks=1)
AS_OF = datetime(2026, 12, 16, tzinfo=UTC)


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
    assert actual["same_batch_complete"] == dict(lineup=1001, forward=1001, closing=900)
    actual["three_window_rate"] = 0.9
    seal_sample(first)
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


@pytest.mark.parametrize("slot_counts", [(0, 10, 10), (10, 10, 10)])
def test_impossible_intersection_from_single_windows_cannot_pass(slot_counts):
    first = archive(FIRST)
    row = first["leagues"]["nba"]["leagues"]["nba"]
    row["same_batch_complete"] = dict(zip(("lineup", "forward", "closing"), slot_counts, strict=True))
    row["books_received"] = dict.fromkeys(("lineup", "forward", "closing"), 10)
    result = assess.assess(FIRST, [first, archive(SECOND)], as_of=AS_OF)
    assert result["status"] == "INSUFFICIENT_EVIDENCE"
    assert result["weeks"][0]["leagues"]["nba"]["reason"] == "inconsistent_window_counts"


def test_missing_historical_fixture_index_preserves_known_zero_and_refuses_positive_evidence():
    first = archive(FIRST)
    for part in first["leagues"].values():
        next(iter(part["leagues"].values())).pop("fixture_receipts")
    seal_sample(first)
    result = assess.assess(FIRST, [first, archive(SECOND)], as_of=AS_OF)
    assert result["weeks"][0]["leagues"]["nba"]["reason"] == "fixture_receipts_missing_or_inconsistent"
    assert result["weeks"][0]["leagues"]["por"]["status"] == "NO_GAMES"
    assert result["status"] == "INSUFFICIENT_EVIDENCE"


@pytest.mark.parametrize("change", ["missing", "wrong_league", "body_is_receipt", "future", "duplicate", "no_hash"])
def test_calendar_witness_required_even_for_registered_zero(change):
    first = archive(FIRST)
    part = first["leagues"]["por"]
    refs = part["calendars"]["por"]
    if change == "missing":
        refs.clear()
    elif change == "wrong_league":
        part["calendars"] = {"nba": refs}
    elif change == "body_is_receipt":
        refs[0]["sha256"] = refs[0]["receipt_sha256"]
    elif change == "future":
        refs[0]["received_at"] = AS_OF.isoformat()
    elif change == "duplicate":
        refs.append(refs[0])
    else:
        refs[0]["receipt_sha256"] = "missing"
    result = assess.assess(FIRST, [first, archive(SECOND)], as_of=AS_OF)
    assert result["weeks"][0]["leagues"]["por"]["reason"] == "calendar_receipts_missing_or_invalid"
    assert result["status"] == "INSUFFICIENT_EVIDENCE"


@pytest.mark.parametrize("change", ["no_game", "duplicate_game", "wrong_week", "wrong_slot", "no_receipt", "no_book",
                                    "no_lineup", "reused_receipt", "missing_window", "moved_closing"])
def test_counts_reconstructed_from_distinct_fixtures_and_their_original_windows(change):
    first = archive(FIRST)
    row = first["leagues"]["nba"]["leagues"]["nba"]
    fixtures = row["fixture_receipts"]
    sample = fixtures[0]["windows"]["lineup"]
    if change == "no_game":
        fixtures.pop()
    elif change == "duplicate_game":
        fixtures[1]["fixture_id"] = fixtures[0]["fixture_id"]
    elif change == "wrong_week":
        fixtures[0]["kickoff"] = AS_OF.isoformat()
    elif change == "wrong_slot":
        sample["received_at"] = fixtures[0]["windows"]["forward"]["received_at"]
    elif change == "no_receipt":
        sample.pop("slot_record_sha256")
    elif change == "no_book":
        sample["book_sha256"] = None
    elif change == "no_lineup":
        sample["lineup_sha256"] = None
    elif change == "reused_receipt":
        fixtures[1]["windows"]["lineup"]["slot_record_sha256"] = sample["slot_record_sha256"]
    elif change == "missing_window":
        fixtures[0]["windows"].pop("closing")
    else:
        # Preserve each window's total while distributing qualifying slots across different matches.
        fixtures[-1]["windows"]["closing"] = fixtures[0]["windows"].pop("closing")
        fixtures[-1]["windows"].pop("lineup")
        row["books_received"]["lineup"] -= 1
        row["same_batch_complete"]["lineup"] -= 1
    result = assess.assess(FIRST, [first, archive(SECOND)], as_of=AS_OF)
    assert result["weeks"][0]["leagues"]["nba"]["reason"] == "fixture_receipts_missing_or_inconsistent"
    assert result["status"] == "INSUFFICIENT_EVIDENCE"


def test_two_week_cohort_is_the_published_roster_even_when_operational_scope_changes(monkeypatch):
    from polymarket_alpha_lab.papersim import euro_soccer_sources, operating_sports_capture

    first, second = archive(FIRST), archive(SECOND)
    expected = set(first["leagues"])
    assert len(expected) == 31
    monkeypatch.setattr(operating_sports_capture, "SCOPE", {"nba"})
    monkeypatch.setattr(euro_soccer_sources, "LEAGUES", {})
    for report in (first, second):
        report["leagues"] = {"nba": report["leagues"]["nba"]}
    result = assess.assess(FIRST, [first, second], as_of=AS_OF)
    assert result["registered_leagues"] == sorted(expected)
    assert all(week["reason"] == "registered_league_set_mismatch" for week in result["weeks"])
    assert result["status"] == "INSUFFICIENT_EVIDENCE"


def test_scheduled_fixture_without_a_quote_stays_in_independent_denominator():
    first = archive(FIRST, nba=(10, 0))
    row = first["leagues"]["nba"]["leagues"]["nba"]
    for fixture in row["fixture_receipts"]:
        fixture["windows"] = {}
    row["books_received"] = dict.fromkeys(("lineup", "forward", "closing"), 0)
    row["same_batch_complete"] = row["books_received"].copy()
    seal_sample(first)
    result = assess.assess(FIRST, [first, archive(SECOND)], as_of=AS_OF)
    assert result["weeks"][0]["leagues"]["nba"] == {"scheduled": 10, "all_three_complete": 0, "status": "BELOW_TARGET"}
    assert result["weeks"][0]["leagues"]["por"] == {"scheduled": 0, "all_three_complete": 0, "status": "NO_GAMES"}
    assert result["status"] == "BELOW_TARGET"


@pytest.mark.parametrize("change", ["missing", "stale", "different_league"])
def test_assessment_binds_each_league_to_its_immutable_document(change):
    first = archive(FIRST)
    if change == "missing":
        first["league_report_sha256"].pop("nba")
    elif change == "stale":
        # The index and aggregate still agree after the edit, but the original digest covers their fixture identity.
        row = first["leagues"]["nba"]["leagues"]["nba"]
        row["fixture_receipts"][0]["home_id"] = "edited-team"
    else:
        first["league_report_sha256"]["nba"] = first["league_report_sha256"]["por"]
    result = assess.assess(FIRST, [first, archive(SECOND)], as_of=AS_OF)
    assert result["weeks"][0]["leagues"]["nba"]["reason"] == "sealed_league_report_digest_missing_or_mismatched"
    assert result["status"] == "INSUFFICIENT_EVIDENCE"
