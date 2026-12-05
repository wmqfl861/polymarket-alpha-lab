from contextlib import nullcontext
from datetime import timedelta
from time import monotonic
from unittest.mock import Mock

import pytest

import basketball_focus
import focus_preference
import football_daily
import football_focus
import sports_focus
import sports_runtime
from tools.sports_paper_handoff.recommendation_quality.tests.test_paired_focus_books import (
    NOW, basketball_candidate, book, market, batch,
)


@pytest.mark.parametrize(("fault", "expected"), [
    ("timeout", "public_timeout"), ("denied", "public_http_rejected"), ("unexpected_body", "unexpected_book_response"),
    ("malformed", "malformed_book_member"), ("partial", "missing_book_members"), ("duplicate", "duplicate_book_member"),
    ("invalid_price", "malformed_book_member"), ("invalid_clock", "malformed_book_member"),
    ("unexpected_token", "unexpected_book_member"), ("wrong_condition", "book_condition_mismatch"),
])
def test_missing_or_damaged_batch_keeps_another_contract_and_returns_controlled_error(monkeypatch, fault, expected):
    a = market(1, ("101", "102"))
    b = market(2, ("201", "202"))

    def body(_url, _budget, _clock, request):
        broken = "201" in request.tokens
        contract = b if broken else a
        payload = [book(contract, o.token_id, .48, .52) for o in contract.options]
        if broken:
            if fault == "timeout":
                raise TimeoutError("private diagnostic detail")
            if fault == "denied":
                raise ValueError("public_http_rejected")
            if fault == "unexpected_body":
                return {"error": "upstream"}, NOW
            if fault == "malformed":
                del payload[1]["asks"]
            if fault == "invalid_price":
                payload[1]["asks"][0]["price"] = "broken"
            if fault == "invalid_clock":
                payload[1]["timestamp"] = "broken"
            if fault == "partial":
                payload.pop()
            if fault == "duplicate":
                payload.append(payload[0])
            if fault == "unexpected_token":
                payload.append(book(a, "999", .48, .52))
            if fault == "wrong_condition":
                payload[1]["market"] = a.condition_id
        return payload, NOW

    monkeypatch.setattr(focus_preference.feed, "_public", body)
    diag = {}
    found = focus_preference.read_paired_books([b, a], lambda: NOW, monotonic() + 10, 2, diagnostics=diag)
    assert a.condition_id in found
    assert (b.condition_id in found) == (fault == "unexpected_token")
    assert diag["requested_batches"] == diag["attempted_batches"] == diag["requested_contracts"] == 2
    problem, = diag["incomplete_batches"]
    assert problem["batch"] == 2 and expected in problem["errors"]
    assert len(problem["request_sha256"]) == 64
    if fault == "timeout":
        assert focus_preference.feed._book_batch(["201", "202"], lambda: NOW, monotonic() + 10) == {}
        assert "private" not in repr(diag)


@pytest.mark.parametrize(("mode", "expected"), [
    ("both_timeout", "source_incomplete"), ("missing_token", "source_incomplete"), ("partial", "pending"),
    ("no_contracts", "no_contracts_to_price"), ("empty_books", "no_two_sided_liquidity"),
    ("zero_depth", "no_two_sided_liquidity"), ("normal", "no_focus"),
    ("stale", "no_usable_order_books"), ("crossed", "no_usable_order_books"),
    ("noncomplementary", "no_usable_order_books"), ("conflicting_tokens", "no_usable_order_books"),
])
def test_scheduler_publish_distinguishes_acquisition_failure_and_preserves_a_qualified_quote(monkeypatch, mode, expected):
    db = Mock()
    db.execute.return_value.fetchall.return_value = []
    monkeypatch.setattr(sports_runtime, "task_lock", lambda *_: nullcontext(True))
    monkeypatch.setattr(sports_focus.store, "connect", lambda **_: nullcontext(db))
    monkeypatch.setattr(sports_focus.store, "db_now", lambda _: NOW)
    monkeypatch.setattr(sports_focus.portfolio, "_installed", lambda _: False)
    queued = Mock(return_value={"state": "pending"})
    monkeypatch.setattr(football_daily, "enqueue_focus", queued)
    first, second = market(1, ("101", "102")), market(2, ("201", "202"))
    contracts = {t.token_id: m for m in (first, second) for t in m.options}

    def body(_url, _budget, _clock, request):
        if mode == "both_timeout" or mode == "partial" and "201" in request.tokens:
            raise TimeoutError
        items = []
        for token in request.tokens:
            if mode == "missing_token" and token.endswith("2"):
                continue
            m = contracts[token]
            bid, ask = (.54, .56) if token.endswith("1") else (.44, .46)
            member = book(m, token, bid, ask)
            if mode == "empty_books":
                member["asks"] = []
            if mode == "zero_depth":
                member["bids"][0]["size"] = "0"
            if mode == "stale":
                member["timestamp"] = str(int((NOW - timedelta(days=1)).timestamp() * 1000))
            if mode == "crossed":
                member["bids"][0]["price"] = ".80"
            if mode == "noncomplementary":
                member["bids"][0]["price"] = ".52"
                member["asks"][0]["price"] = ".56"
            items.append(member)
        retained, _ = batch(items)
        return [v[0] for v in retained.values()], NOW

    def sport_read(selection, can_pick, db, now, end, *, book_diagnostics):
        pairs = focus_preference.read_paired_books(selection, lambda: now, monotonic() + 10, 2, diagnostics=book_diagnostics)
        if can_pick and mode == "partial" and first.condition_id in pairs:
            return [basketball_candidate(first, pairs[first.condition_id])]
        return []

    monkeypatch.setattr(focus_preference.feed, "_public", body)
    basketball = [] if mode == "no_contracts" else [first, second]
    if mode == "conflicting_tokens":
        basketball = [first, market(1, ("101", "999"))]
    football = [second] if mode in {"both_timeout", "missing_token"} else []
    monkeypatch.setattr(basketball_focus, "candidates", lambda *a, **k: sport_read(basketball, True, *a, **k))
    monkeypatch.setattr(football_focus, "candidates", lambda *a, **k: sport_read(football, False, *a, **k))
    result = sports_focus.publish(db)
    assert result["state"] == expected
    if mode in {"both_timeout", "missing_token"}:
        assert set(result["source_errors"]) == {"football", "basketball"}
        reason = "public_timeout" if mode == "both_timeout" else "missing_book_members"
        assert all(reason in v["incomplete_batches"][0]["errors"] for v in result["source_errors"].values())
    elif mode == "partial":
        assert result["source_errors"]["basketball"]["complete_contracts"] == 1
        assert result["entries"][0]["token_id"] == "101" and result["entries"][0]["market_probability"] == pytest.approx(.55)
        queued.assert_called_once()
    elif expected == "no_usable_order_books":
        issue = result["source_errors"]["basketball"]
        assert issue["reason"] == "unusable_order_books" and not issue["incomplete_batches"]
        assert issue["usable_contracts"] == 0
        if mode == "conflicting_tokens":
            assert issue["conflicting_contracts"] == 1
        else:
            assert issue["complete_contracts"] == 2 and issue["attempted_batches"] == 2
            expected_reason = {"stale": "stale_quote", "crossed": "crossed_or_invalid_quote",
                               "noncomplementary": "noncomplementary_quotes"}[mode]
            assert issue["quote_rejections"] == {expected_reason: 2}
    else:
        assert not result["source_errors"]
        queued.assert_not_called()


def test_expired_budget_has_a_receipt_without_opening_a_request(monkeypatch):
    monkeypatch.setattr(focus_preference.feed, "_public", lambda *_: pytest.fail("request after its deadline"))
    coverage = {}
    assert focus_preference.read_paired_books([market()], lambda: NOW, 0, 60, diagnostics=coverage) == {}
    assert coverage["incomplete_batches"][0]["errors"] == ["book_deadline_exhausted"]
    assert coverage["attempted_batches"] == 0
