"""Keep NCAA contract availability distinct from model, schedule, book and ranking outcomes."""

from collections import Counter
from datetime import timedelta
from types import SimpleNamespace

import pytest

import basketball_focus as focus
from tools.sports_paper_handoff.tests.test_basketball_prices import TIP, _market_fixture


NOW = TIP - timedelta(hours=1)


@pytest.mark.parametrize("case,reason", [
    ("good", None),
    ("missing_identity", "fixture_market_identity_missing"),
    ("lookup_failed", "direct_market_lookup_failed"),
    ("empty", "direct_winner_market_absent_from_response"),
    ("null_response", "direct_winner_market_absent_from_response"),
    ("late", "direct_market_response_after_cutoff"),
    ("malformed", "direct_market_response_unverified"),
    ("duplicate_event", "direct_market_event_binding_unverified"),
    ("postponed", "direct_market_event_identity_or_status_unverified"),
    ("missing_terms", "winner_contract_unverified"),
    ("no_explicit_overtime", "winner_overtime_rule_unverified"),
])
def test_reason_uses_the_same_single_direct_market_response(monkeypatch, case, reason):
    info, raw = _market_fixture(TIP, "cwbb")
    row, received = {"id": info["id"], "kickoff": TIP, "info": info}, NOW
    if case == "missing_identity":
        info["root_event_id"] = ""
    elif case == "lookup_failed":
        raw, received = None, None
    elif case == "null_response":
        raw = None
    elif case == "empty":
        raw = {}
    elif case == "malformed":
        raw = ["bad field"]
    elif case == "late":
        received = TIP
    elif case == "duplicate_event":
        raw["events"] *= 2
    elif case == "postponed":
        raw["events"][0]["startTime"] = (TIP+timedelta(hours=1)).isoformat()
    elif case == "missing_terms":
        raw["description"] = "If the game is canceled, this market will resolve 50-50."
    elif case == "no_explicit_overtime":
        raw["description"] = raw["description"].split("The result will be determined")[0]
    called = []
    def lookup(url, deadline, clock):
        called.append(url)
        return raw, received
    monkeypatch.setattr(focus.basketball, "_get_safe", lookup)
    evidence = {}
    result = focus._college_market(row, lambda: NOW, 0, set(), evidence)
    assert (result is not None) == (case == "good")
    assert evidence.get("reason") == reason
    assert len(called) == (0 if case == "missing_identity" else 1)


def test_42_matched_with_no_winner_contracts_preserves_another_leagues_verified_market(monkeypatch):
    rows = []
    for code, count in (("cwbb", 42), ("cbb", 3)):
        for i in range(count):
            ident = f"{code}-{i}"
            rows.append({"id": ident, "official_id": ident, "kickoff": TIP, "info": {"league": code}})
    context = {"coverage_issues": Counter(), "league_coverage": {
        "cwbb": {"fresh": 42, "priced_market_fixtures": 0}, "cbb": {"fresh": 3, "priced_market_fixtures": 0}}}
    monkeypatch.setattr(focus, "_fixtures", lambda *_: rows)
    monkeypatch.setattr(focus.college_source, "board", lambda *_: {})
    monkeypatch.setattr(focus.college_source, "_event_day", lambda *_: ({
        r["id"]: ({}, {"url": "offline-scoreboard"}) for r in rows}, True))
    monkeypatch.setattr(focus, "_college_fixture", lambda *_: True)
    checked = []
    market = SimpleNamespace(condition_id="condition", options=())
    def direct(row, clock, deadline, issues, diagnostic):
        checked.append(row["id"])
        if row["id"] == "cbb-0":
            return market
        if row["id"] == "cbb-1":
            raise ValueError("invalid field in one public document")
        if row["id"] != "cwbb-0":
            diagnostic["reason"] = "winner_contract_unverified"
    monkeypatch.setattr(focus, "_college_market", direct)
    requested = []
    def books(items, *args, **kwargs):
        requested.extend(items)
        return {}
    monkeypatch.setattr(focus.focus_preference, "read_paired_books", books)
    monkeypatch.setattr(focus, "_evaluate", lambda *_: None)
    assert focus.candidates(None, NOW, TIP, book_diagnostics=context) == []
    assert len(checked) == len(set(checked)) == 45 and requested == [market]
    women, men = (context["league_coverage"][league] for league in ("cwbb", "cbb"))
    assert women["independently_matched"] == 42 and women["priced_market_fixtures"] == 0
    assert women["winner_contracts"] == {"checked": 42, "verified": 0, "unavailable": 42,
                                         "unavailable_reasons": {"winner_contract_unverified": 41,
                                                                  "winner_contract_unavailable": 1}}
    assert men["winner_contracts"] == {"checked": 3, "verified": 1, "unavailable": 2,
                                       "unavailable_reasons": {"direct_market_response_unverified": 1,
                                                                "winner_contract_unverified": 1}}
    assert not context["coverage_issues"]
