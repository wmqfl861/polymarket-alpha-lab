from contextlib import nullcontext
from datetime import UTC, datetime
import json
from unittest.mock import Mock

import pytest

import football_daily
import sports_focus
import sports_runtime
from tools.sports_paper_handoff.recommendation_quality.tests.test_paired_focus_books import (
    NOW, basketball_candidate, market, quote_pair,
)


@pytest.mark.parametrize(
    ("football_issues", "expected_state"),
    [({}, "no_contracts_to_price"), ({"calendar_source_paused": 3}, "source_incomplete")],
)
def test_scheduled_scan_preserves_registered_leagues_and_reports_missing_inputs(monkeypatch, capsys,
                                                                               football_issues, expected_state):
    observed = datetime(2026, 12, 5, 6, 42, tzinfo=UTC)
    db = Mock()
    db.execute.return_value.fetchall.return_value = []
    monkeypatch.setattr(sports_runtime, "task_lock", lambda *_: nullcontext(True))
    monkeypatch.setattr(sports_focus.store, "db_now", lambda _: observed)
    monkeypatch.setattr(sports_focus.portfolio, "_installed", lambda _: False)

    def source(sport, *_, book_diagnostics):
        book_diagnostics["league_coverage"] = {"bun" if sport == "football" else "nba": {"scheduled": 0}}
        if sport == "football" and football_issues:
            book_diagnostics["league_coverage"]["bun"]["scheduled"] = 3
            book_diagnostics["coverage_issues"] = football_issues
        return []

    monkeypatch.setattr(sports_focus, "_source", source)
    result = sports_focus.publish(db)
    journal = json.loads(capsys.readouterr().err)
    assert result["state"] == expected_state
    expected = {sport: report["league_coverage"] for sport, report in result["book_coverage"].items()}
    assert journal["league_recommendation_coverage"] == expected
    assert journal["as_of"] == observed.isoformat()
    if football_issues:
        assert result["source_errors"] == {
            "football": {"reason": "incomplete_league_inputs", "coverage_issues": football_issues}
        }
    else:
        assert result["source_errors"] == {}
    preview = sports_focus.publish(db, preview=True)
    assert preview["book_coverage"] == result["book_coverage"]
    assert capsys.readouterr().err == ""


def test_football_calendar_refusal_preserves_eligible_basketball_pick(monkeypatch, capsys):
    db = Mock()
    db.execute.return_value.fetchall.return_value = []
    monkeypatch.setattr(sports_runtime, "task_lock", lambda *_: nullcontext(True))
    monkeypatch.setattr(sports_focus.store, "db_now", lambda _: NOW)
    monkeypatch.setattr(sports_focus.portfolio, "_installed", lambda _: False)
    queued = Mock(return_value={"state": "queued"})
    monkeypatch.setattr(football_daily, "enqueue_focus", queued)
    contract = market()
    candidate = basketball_candidate(contract, quote_pair(contract)[0])

    def source(sport, *_, book_diagnostics):
        if sport == "football":
            book_diagnostics.update(league_coverage={"bun": {"scheduled": 2}},
                                    coverage_issues={"calendar_source_paused": 2})
            return []
        book_diagnostics["league_coverage"] = {"cbb": {"scheduled": 1}}
        return [candidate]

    monkeypatch.setattr(sports_focus, "_source", source)
    result = sports_focus.publish(db)
    assert result["state"] == "queued"
    assert result["source_errors"]["football"]["coverage_issues"] == {"calendar_source_paused": 2}
    queued.assert_called_once()
    assert queued.call_args.kwargs["evidence"][0]["market_probability_basis"] == "same_batch_midpoint"
    assert "cbb" in json.loads(capsys.readouterr().err)["league_recommendation_coverage"]["basketball"]
