"""Archive fixed-scope public Polymarket history responses before parsing them."""

from __future__ import annotations

from datetime import UTC, datetime
from datetime import date
from hashlib import sha256
from http.client import HTTPException
import json
import re
from urllib.error import HTTPError
from urllib.parse import urlencode, urlsplit, parse_qsl
from urllib.request import ProxyHandler, Request, build_opener

from polymarket_alpha_lab.papersim import snapshots
from polymarket_alpha_lab.papersim.adapters import contracts, polymarket as pm
from polymarket_alpha_lab.papersim.snapshots import SnapshotRegistration
from polymarket_alpha_lab.public_http import PublicBodyError, read_public_body


NAMESPACE = "phase-zero-public-history-20261130/v1"
RAW_KIND = "public_market_history_response_v1"
RECEIPT_KIND = "public_market_history_receipt_v1"
# Ordinary receipt kinds always refer to a registered, complete original.
BODYLESS_REFUSAL_KIND = "public_market_history_bodyless_refusal_v1"
ROUTE_STOP_KIND = "public_market_history_route_stop_v1"
REGISTRY = pm.GAMMA_BASE_URL + "/sports"
EVENTS = pm.GAMMA_EVENTS_URL
MARKETS = pm.GAMMA_MARKETS_BY_CONDITION_URL
TRANSPORT_KIND = "public_market_history_transport_v1"
PRICES = pm.CLOB_BASE_URL + "/prices-history"
PAGE_SIZE = 20
MARKET_PAGE_SIZE = 100
START = datetime(2025, 7, 1, tzinfo=UTC)
END = datetime(2026, 7, 1, tzinfo=UTC)


def market_page_url(tag, family, offset, first, last):
    """Page settled markets by end date. The cohort itself uses kickoff."""
    if (
        not _number(tag, 12)
        or family not in ("moneyline", "totals")
        or type(offset) is not int
        or offset < 0
        or offset % MARKET_PAGE_SIZE
    ):
        raise PublicHistoryError("invalid_registered_market_page")
    params = {
        "tag_id": tag,
        "sports_market_types": family,
        "closed": "true",
        "order": "id",
        "ascending": "true",
        "limit": MARKET_PAGE_SIZE,
        "offset": offset,
    }
    for key, boundary in (("end_date_min", first), ("end_date_max", last)):
        if boundary is not None:
            day = date.fromisoformat(boundary)
            if not date(2025, 6, 1) <= day <= date(2026, 8, 1) or day.day != 1:
                raise PublicHistoryError("invalid_market_period")
            params[key] = day.isoformat() + "T00:00:00Z"
    if not (first or last) or (first and last and first >= last):
        raise PublicHistoryError("invalid_market_period")
    return MARKETS + "?" + urlencode(params)


class PublicHistoryError(ValueError):
    """A fixed public request failed or its returned document was invalid."""


class Rejected(PublicHistoryError):
    def __init__(self, status, evidence):
        super().__init__(f"public_history_stopped_http_{status}")
        self.status = status
        self.evidence = evidence


def _utc_now() -> datetime:
    return datetime.now(UTC)


def response_stop(status, content_type, body=None):
    if status != 200:
        return "http_status"
    if content_type in ("text/html", "application/xhtml+xml") or (
        body is not None and body.removeprefix(b"\xef\xbb\xbf").lstrip().startswith(b"<")
    ):
        return "unexpected_markup"
    if content_type != "application/json":
        return "unexpected_content_type"
    return None


def _route_marker(url):
    parts = urlsplit(url)
    route = parts.netloc + "/" + parts.path.split("/")[1]
    # Stable bytes make the existing snapshot primary key an indexed stop lookup.
    return (NAMESPACE + "/stopped/" + route).encode("ascii")


def _check_route(connection, marker):
    digest = sha256(marker).hexdigest()
    with connection.transaction():
        row = snapshots.read_snapshot(connection, digest)
        if row is None:
            return
        prefix = NAMESPACE + "/receipts/"
        if row["content"] != marker or row["kind"] != ROUTE_STOP_KIND or not row["source"].startswith(prefix):
            raise PublicHistoryError("invalid_public_history_route_stop")
        receipt_digest = row["source"][len(prefix):]
        receipt = snapshots.read_snapshot(connection, receipt_digest)
        if (receipt is None or sha256(receipt["content"]).hexdigest() != receipt_digest
                or receipt["kind"] not in (RECEIPT_KIND, BODYLESS_REFUSAL_KIND)):
            raise PublicHistoryError("invalid_public_history_refusal_receipt")
        record = json.loads(receipt["content"])
        if not record.get("stop_reason") or _route_marker(record["request"]["url"]) != marker:
            raise PublicHistoryError("invalid_public_history_refusal_receipt")
        raise Rejected(record["status"], {"receipt_sha256": receipt_digest, "stop_reason": record["stop_reason"]})


def _number(text, length):
    return (
        isinstance(text, str)
        and re.fullmatch(rf"[1-9][0-9]{{0,{length - 1}}}", text) is not None
    )


def events_page_url(series, offset, *, season=False, immediate=False):
    if (
        not _number(series, 12)
        or type(offset) is not int
        or offset < 0
        or offset % PAGE_SIZE
    ):
        raise PublicHistoryError("invalid_event_page")
    params = {
        "series_id": series,
        "closed": "true",
        "order": "startTime",
        "ascending": "false",
        "limit": PAGE_SIZE,
        "offset": offset,
        "include_markets": "false",
    }
    if season:
        # Event endDate can be later than kickoff. The final inclusion uses startTime.
        params["end_date_min"] = "2025-07-01T00:00:00Z"
        if immediate:
            params["end_date_max"] = "2026-07-01T00:00:00Z"
    return EVENTS + "?" + urlencode(params)


def series_page_url(series, offset, first, last):
    if (
        not _number(series, 12)
        or type(offset) is not int
        or offset < 0
        or offset % 100
        or not (first or last)
    ):
        raise PublicHistoryError("invalid_registered_series_page")
    params = {
        "series_id": series,
        "closed": "true",
        "order": "id",
        "ascending": "true",
        "limit": 100,
        "offset": offset,
        "include_markets": "false",
    }
    for name, boundary in (("end_date_min", first), ("end_date_max", last)):
        if boundary:
            day = date.fromisoformat(boundary)
            if day.day != 1 or not date(2025, 7, 1) <= day <= date(2026, 7, 1):
                raise PublicHistoryError("invalid_registered_series_period")
            params[name] = day.isoformat() + "T00:00:00Z"
    return EVENTS + "?" + urlencode(params)


def event_url(event):
    if not _number(event, 20):
        raise PublicHistoryError("invalid_event_id")
    return EVENTS + "/" + event


def prices_history_url(token_id, start_ts, end_ts):
    if (
        not _number(token_id, 78)
        or type(start_ts) is not int
        or type(end_ts) is not int
        or not 0 < end_ts - start_ts <= 3600
        or start_ts < 0
    ):
        raise PublicHistoryError("invalid_price_history_request")
    return (
        PRICES
        + "?"
        + urlencode(
            {
                "market": token_id,
                "startTs": start_ts,
                "endTs": end_ts,
                "fidelity": 1,
            }
        )
    )


def _validate_url(url):
    if not isinstance(url, str) or len(url) > 1024:
        raise PublicHistoryError("invalid_public_history_url")
    if url == REGISTRY:
        return
    if re.fullmatch(re.escape(EVENTS) + r"/[1-9][0-9]{0,19}", url):
        return
    parts = urlsplit(url)
    pairs = parse_qsl(parts.query, strict_parsing=True, max_num_fields=15)
    params = dict(pairs)
    try:

        def boundary(name):
            return params[name].removesuffix("T00:00:00Z") if name in params else None

        if (
            url.startswith(EVENTS + "?")
            and params.get("limit") == "100"
            and url
            == series_page_url(
                params["series_id"],
                int(params["offset"]),
                boundary("end_date_min"),
                boundary("end_date_max"),
            )
        ):
            return
        if url.startswith(MARKETS + "?"):
            if url == market_page_url(
                params["tag_id"],
                params["sports_market_types"],
                int(params["offset"]),
                boundary("end_date_min"),
                boundary("end_date_max"),
            ):
                return
        if url.startswith(EVENTS + "?") and url == events_page_url(
            params["series_id"],
            int(params["offset"]),
            season="end_date_min" in params,
            immediate="end_date_max" in params,
        ):
            return
        if url.startswith(PRICES + "?") and url == prices_history_url(
            params["market"], int(params["startTs"]), int(params["endTs"])
        ):
            return
    except (KeyError, ValueError):
        pass
    raise PublicHistoryError("unsupported_public_history_request")


def archive_transport_gap(connection, url, requested_at, reason):
    """A client timeout or disconnect has no HTTP status, headers or response body."""
    _validate_url(url)
    finished = _utc_now()
    evidence = {
        "namespace": NAMESPACE,
        "request": {"method": "GET", "url": url},
        "requested_at": requested_at.isoformat(),
        "finished_at": finished.isoformat(),
        "reason": reason,
    }
    raw = json.dumps(evidence, sort_keys=True, separators=(",", ":")).encode("ascii")
    with connection.transaction():
        return snapshots.register_snapshot(
            connection,
            SnapshotRegistration(
                raw,
                TRANSPORT_KIND,
                NAMESPACE + "/transport/" + sha256(raw).hexdigest(),
                finished,
            ),
        )["content_sha256"]


def fetch_and_archive(connection, url: str, *, opener=None, now=None, on_stop=None) -> dict:
    """Fetch one allowlisted public GET, archive body and receipt, then decode success JSON."""
    _validate_url(url)
    requested_at = (now or _utc_now()).astimezone(UTC)
    request = Request(
        url,
        method="GET",
        headers={
            "Accept": "application/json",
            "Accept-Encoding": "identity",
            "User-Agent": "polymarket-alpha-lab-public-research/1",
        },
    )
    if opener is None:
        opener = build_opener(ProxyHandler({}), pm._NoRedirect())
    marker = _route_marker(url)
    _check_route(connection, marker)
    status = None
    response_headers = {}
    raw = None
    body_error = None
    try:
        response = opener.open(request, timeout=15)
    except HTTPError as error:
        response = error
    try:
        with response:
            status = int(response.status)
            response_headers = {
                "content_type": response.headers.get_content_type(),
                "date": response.headers.get("Date"),
            }
            if not 100 <= status <= 599:
                raise PublicHistoryError("unexpected_public_history_status")
            if getattr(response, "geturl", lambda: url)() != url:
                raise PublicHistoryError("public_history_redirect_refused")
            stop = response_stop(status, response_headers["content_type"])
            if stop and on_stop is not None:
                on_stop()
            try:
                raw = read_public_body(response, contracts.HARD_MAX_RESPONSE_BYTES)
            except (PublicBodyError, OSError, HTTPException) as error:
                if not stop:
                    raise
                body_error = str(error) if isinstance(error, PublicBodyError) else "public_response_unreadable"
            if not stop:
                stop = response_stop(status, response_headers["content_type"], raw)
                if stop and on_stop is not None:
                    on_stop()
    except PublicHistoryError:
        raise
    except Exception as error:
        raise PublicHistoryError("public_history_response_unreadable") from error

    received_at = _utc_now()
    if received_at < requested_at:
        raise PublicHistoryError("public_history_receipt_time_invalid")
    request_record = {"method": "GET", "url": url}
    body_sha256 = sha256(raw).hexdigest() if raw is not None else None
    receipt = {
        "namespace": NAMESPACE,
        "request": request_record,
        "requested_at": requested_at.isoformat(),
        "received_at": received_at.isoformat(),
        "status": status,
        "response_headers": response_headers,
        "body_sha256": body_sha256,
    }
    if stop:
        receipt["stop_reason"] = stop
    if body_error is not None:
        receipt["body_error"] = body_error
    key = sha256(url.encode("ascii")).hexdigest()
    with connection.transaction():
        if raw is not None:
            snapshots.register_snapshot(connection, SnapshotRegistration(
                raw, RAW_KIND, f"{NAMESPACE}/responses/{key}/{body_sha256}", received_at
            ))
        if not stop:
            try:
                payload = json.loads(raw)
                receipt["json_status"] = "valid"
            except (ValueError, RecursionError):
                receipt["json_status"] = "invalid"
        receipt_bytes = json.dumps(
            receipt, sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False
        ).encode("utf-8")
        receipt_source = f"{NAMESPACE}/receipts/{key}/{sha256(receipt_bytes).hexdigest()}"
        receipt_row = snapshots.register_snapshot(
            connection,
            SnapshotRegistration(
                receipt_bytes,
                RECEIPT_KIND if raw is not None else BODYLESS_REFUSAL_KIND,
                receipt_source,
                received_at,
            ),
        )
        if stop:
            snapshots.register_snapshot(connection, SnapshotRegistration(
                marker, ROUTE_STOP_KIND, NAMESPACE + "/receipts/" + receipt_row["content_sha256"], received_at
            ))
    evidence = {
        "status": status,
        "body_sha256": body_sha256,
        "receipt_sha256": receipt_row["content_sha256"],
        "requested_at": requested_at.isoformat(),
        "received_at": received_at.isoformat(),
        "byte_length": len(raw) if raw is not None else (0 if body_error == "public_response_empty" else None),
    }
    if stop:
        raise Rejected(status, {**evidence, "stop_reason": stop})
    if receipt["json_status"] != "valid":
        raise PublicHistoryError(f"public_history_json_invalid; evidence={evidence}")
    evidence["payload"] = payload
    return evidence
