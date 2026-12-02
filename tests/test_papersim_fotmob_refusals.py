from email.message import Message
from io import BytesIO
from unittest.mock import Mock
from urllib.error import HTTPError, URLError
from urllib.response import addinfourl

import pytest

from polymarket_alpha_lab import public_http
from polymarket_alpha_lab.papersim import fotmob
from polymarket_alpha_lab.papersim.adapters.contracts import BudgetExhaustedError, FetchBudget


CALENDAR = f"https://{fotmob.HOST}/api/data/leagues?id=47"


@pytest.fixture
def opener(monkeypatch):
    opener = Mock()
    monkeypatch.setattr(fotmob.urllib.request, "urlopen", opener)
    monkeypatch.setattr(fotmob, "_last_fetch_monotonic", None)
    monkeypatch.setattr(fotmob.time, "sleep", lambda seconds: None)
    return opener


def response(body, media_type="application/json", status=200):
    headers = Message()
    headers["Content-Type"] = media_type
    headers["Content-Length"] = str(len(body))
    return addinfourl(BytesIO(body), headers, CALENDAR, status)


@pytest.mark.parametrize("status", [401, 403, 429])
def test_http_refusal_stops_after_first_request(opener, status):
    body = BytesIO(b"private refusal page")
    headers = Message()
    headers["X-Diagnostic"] = "private header value"
    opener.side_effect = HTTPError(CALENDAR, status, "private status text", headers, body)
    sink = Mock()
    budget = FetchBudget(max_requests=2)

    with pytest.raises(fotmob.FotMobSourceRefusal) as raised:
        fotmob.fetch_fotmob_league(47, allow_public_fetch=True, budget=budget, response_sink=sink)

    assert (raised.value.category, raised.value.http_status) == ("http_refused", status)
    assert raised.value.args == ("http_refused", status)
    assert raised.value.__context__ is None
    assert body.closed
    assert opener.call_count == budget.requests_used == 1
    assert budget.response_bytes_used == 0
    sink.assert_not_called()


@pytest.mark.parametrize(("media_type", "body", "read_body"), [
    ("text/html; charset=utf-8", b"<h1>denied</h1>", False),
    ("application/xhtml+xml", b"<html></html>", False),
    ("application/json", b"\xef\xbb\xbf  <!-- notice -->\n<!DOCTYPE HTML><html></html>", True),
    ("application/json", b'<?xml version="1.0"?>\n<!-- first --><!-- second --><HTML lang="en">', True),
    ("application/json", b"<h1>Access denied</h1>", True),
])
def test_html_refusal_never_reaches_the_sink(opener, media_type, body, read_body):
    opener.return_value = response(body, media_type)
    sink = Mock()
    budget = FetchBudget(max_requests=2)

    with pytest.raises(fotmob.FotMobSourceRefusal) as raised:
        fotmob.fetch_fotmob_league(47, allow_public_fetch=True, budget=budget, response_sink=sink)

    assert (raised.value.category, raised.value.http_status) == ("html_instead_of_calendar", 200)
    assert opener.call_count == budget.requests_used == 1
    assert budget.response_bytes_used == (len(body) if read_body else 0)
    assert opener.return_value.closed
    sink.assert_not_called()


def test_transient_http_failure_recovers_with_original_json_bytes(opener):
    body = b' \n{ "label": "<html> inside a JSON string" }\n'
    opener.side_effect = [HTTPError(CALENDAR, 503, "temporarily unavailable", Message(), None), response(body)]
    sink = Mock()
    budget = FetchBudget(max_requests=2)

    result = fotmob.fetch_fotmob_league(47, allow_public_fetch=True, budget=budget, response_sink=sink)

    assert result == {"label": "<html> inside a JSON string"}
    assert opener.call_count == budget.requests_used == 2
    assert budget.response_bytes_used == len(body)
    sink.assert_called_once_with(CALENDAR, body)


@pytest.mark.parametrize(("max_requests", "outer"), [(2, BudgetExhaustedError), (4, fotmob.FotMobError)])
@pytest.mark.parametrize("last_kind", ["http", "timeout", "connection"])
def test_retry_limit_keeps_only_the_last_redacted_cause(opener, max_requests, outer, last_kind):
    private = "private details from upstream"
    if last_kind == "http":
        headers = Message()
        headers["X-Diagnostic"] = private
        last = HTTPError(CALENDAR, 503, private, headers, BytesIO(private.encode()))
    elif last_kind == "timeout":
        last = URLError(TimeoutError(private))
    else:
        last = OSError(private)
    opener.side_effect = [ConnectionError(private)] * (max_requests - 1) + [last]
    budget = FetchBudget(max_requests=max_requests)
    sink = Mock()

    with pytest.raises(outer) as raised:
        fotmob.fetch_fotmob_league(47, allow_public_fetch=True, budget=budget, response_sink=sink)

    assert type(raised.value) is outer
    cause = raised.value.__cause__
    if last_kind == "http":
        assert isinstance(cause, HTTPError) and cause.code == 503
        assert not cause.geturl() and not cause.headers and cause.read() == b""
        assert last.closed
    elif last_kind == "timeout":
        assert type(cause) is TimeoutError
    else:
        assert type(cause) is ConnectionError
    assert cause.__context__ is None and cause.__cause__ is None
    for error in (raised.value, cause):
        assert private not in str(error) and CALENDAR not in str(error)
    assert opener.call_count == budget.requests_used == max_requests
    assert budget.response_bytes_used == 0
    sink.assert_not_called()


def test_mislabeled_response_still_obeys_byte_limit(opener):
    opener.return_value = response(b"<html>over budget</html>")
    budget = FetchBudget(max_response_bytes=8)
    sink = Mock()

    with pytest.raises(public_http.PublicBodyError, match="public_response_too_large"):
        fotmob.fetch_fotmob_league(47, allow_public_fetch=True, budget=budget, response_sink=sink)

    assert opener.call_count == budget.requests_used == 1
    assert budget.response_bytes_used == 0
    sink.assert_not_called()


@pytest.mark.parametrize(("max_requests", "expected_sleeps"), [(1, []), (2, [5.0])])
def test_no_backoff_after_last_budgeted_http_attempt(opener, monkeypatch, max_requests, expected_sleeps):
    sleeps = []
    monkeypatch.setattr(fotmob.time, "monotonic", lambda: sum(sleeps))
    monkeypatch.setattr(fotmob.time, "sleep", sleeps.append)
    opener.side_effect = [HTTPError(CALENDAR, 503, "unavailable", Message(), None) for _ in range(max_requests)]
    budget = FetchBudget(max_requests=max_requests)

    with pytest.raises(BudgetExhaustedError) as raised:
        fotmob.fetch_fotmob_league(47, allow_public_fetch=True, budget=budget)

    assert sleeps == expected_sleeps
    assert opener.call_count == budget.requests_used == max_requests
    assert isinstance(raised.value.__cause__, HTTPError) and raised.value.__cause__.code == 503
