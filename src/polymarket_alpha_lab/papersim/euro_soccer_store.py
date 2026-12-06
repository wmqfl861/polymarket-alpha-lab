"""Managed PostgreSQL evidence and immutable observation slots for European football."""

from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from http.client import HTTPException
import json
import re
from threading import Lock
from urllib.error import HTTPError
from urllib.parse import parse_qsl, urlsplit
from urllib.request import ProxyHandler, Request, build_opener
from uuid import uuid4

from polymarket_alpha_lab.public_http import read_public_body
from . import euro_soccer_markets as markets
from . import euro_soccer_sources as sources
from . import fotmob, snapshots
from .adapters import contracts, polymarket as pm


_NAMESPACE = "papersim/euro-soccer-study/v1"
_RAW = "euro_soccer_public_body_v1"
_RECEIPT = "euro_soccer_public_receipt_v1"
_DOCUMENT = "euro_soccer_study_document_v1"
_SOURCE_PREFIX = _NAMESPACE + "/documents/"
_SCAN_LOCK = _NAMESPACE + "/scan"
_CALENDAR_PAUSE = "calendar-source/fotmob/paused"
CALENDAR_PAUSE_CATEGORIES = frozenset(("http_refused", "html_instead_of_calendar"))
_FOTMOB_LEAGUES = {str(spec.fotmob_id): league for league, spec in sources.LEAGUES.items()}
_GAMMA_PARAMS = frozenset(("tag_id", "sports_market_types", "closed", "active", "limit", "order",
                           "ascending", "end_date_min", "end_date_max", "offset"))


@dataclass(frozen=True)
class ArchivedResponse(markets.PublicResponse):
    raw: bytes
    receipt_sha256: str


class PublicFetchError(ValueError):
    def __init__(self, reason, category, http_status=None):
        super().__init__(reason)
        self.category = category
        self.http_status = http_status


class CalendarUnavailable(ValueError):
    def __init__(self, record):
        super().__init__("euro_study_calendar_unavailable")
        self.record = record


def _utc_now() -> datetime:
    return datetime.now(UTC)


def _encode(value: object) -> bytes:
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"),
                      allow_nan=False).encode("utf-8")


def _request(url, body):
    """Accept only the fixed public study endpoints and the read-only books POST."""
    if not isinstance(url, str) or len(url) > 4096 or any(not 32 < ord(ch) < 127 for ch in url):
        raise ValueError("euro_study_public_request_invalid")
    split = urlsplit(url)
    if split.scheme != "https" or split.fragment or "\\" in url:
        raise ValueError("euro_study_public_request_invalid")
    endpoint = f"{split.scheme}://{split.netloc}{split.path}"
    pairs = parse_qsl(split.query, strict_parsing=True, keep_blank_values=True, max_num_fields=12)
    query = dict(pairs)
    if len(query) != len(pairs):
        raise ValueError("euro_study_public_query_invalid")

    if body is not None:
        if (url != pm.CLOB_BASE_URL + "/books" or not isinstance(body, list) or not 1 <= len(body) <= 8
                or not all(isinstance(row, dict) and row.keys() == {"token_id"}
                           and isinstance(row["token_id"], str)
                           and re.fullmatch(r"[1-9][0-9]{0,77}", row["token_id"]) for row in body)):
            raise ValueError("euro_study_books_request_invalid")
        body = [{"token_id": row["token_id"]} for row in body]
    elif split.netloc == fotmob.HOST:
        if split.path == "/api/data/leagues" and query.keys() == {"id", "season"} and query["id"] in _FOTMOB_LEAGUES:
            expected = sources.calendar_url(_FOTMOB_LEAGUES[query["id"]], query["season"])
        elif split.path == "/api/data/matchDetails" and query.keys() == {"matchId"}:
            expected = sources.match_url(query["matchId"])
        else:
            raise ValueError("euro_study_fixture_request_invalid")
        if url != expected:
            raise ValueError("euro_study_fixture_request_invalid")
    elif endpoint in (pm.GAMMA_MARKETS_BY_CONDITION_URL, pm.GAMMA_EVENTS_URL):
        if (query.get("tag_id") not in markets.LEAGUE_TAGS.values() or not query.keys() <= _GAMMA_PARAMS
                or not all(re.fullmatch(r"[A-Za-z0-9.:+-]{1,48}", value) for value in query.values())):
            raise ValueError("euro_study_gamma_request_invalid")
    else:
        raise ValueError("euro_study_public_request_invalid")
    return {"method": "GET" if body is None else "POST", "url": url, "body": body}


def _download(request) -> bytes:
    data = _encode(request["body"]) if request["body"] is not None else None
    media_type = request.get("response_media_type", "application/json")
    headers = {"Accept": media_type, "Accept-Encoding": "identity", "User-Agent": fotmob.USER_AGENT}
    if data is not None:
        headers["Content-Type"] = "application/json"
    message = Request(request["url"], method=request["method"], data=data, headers=headers)
    opener = build_opener(ProxyHandler({}), pm._NoRedirect())
    try:
        with opener.open(message, timeout=contracts.DEFAULT_REQUEST_TIMEOUT_SECONDS) as response:
            status = getattr(response, "status", None)
            if type(status) is int and status != 200 and response.geturl() == request["url"]:
                category = "http_refused" if status in (401, 403, 429) else "http_error"
                raise PublicFetchError("euro_study_http_rejected", category, status)
            endpoint = urlsplit(request["url"])
            gamma_event = re.fullmatch(re.escape(pm.GAMMA_EVENTS_URL) + r"/[1-9][0-9]*", request["url"])
            market_html = ("html_instead_of_event" if gamma_event else
                           "html_instead_of_book" if request["url"] == pm.CLOB_BASE_URL + "/books" else None)
            if (response.geturl() == request["url"] and status == 200
                    and getattr(response, "headers", None) is not None
                    and response.headers.get_content_type() in {"text/html", "application/xhtml+xml"}):
                if endpoint.netloc == fotmob.HOST and endpoint.path == "/api/data/leagues":
                    raise PublicFetchError("euro_study_calendar_html", "html_instead_of_calendar", status)
                if market_html:
                    raise PublicFetchError("public_market_html", market_html, status)
            if media_type == "application/json":
                pm._verify_public_response(response, request["url"])
            elif (response.status != 200 or response.geturl() != request["url"]
                  or response.headers.get_content_type() != media_type):
                raise ValueError("euro_study_public_response_invalid")
            raw = read_public_body(response, contracts.HARD_MAX_RESPONSE_BYTES)
            if market_html and raw.removeprefix(b"\xef\xbb\xbf").lstrip().startswith(b"<"):
                raise PublicFetchError("public_market_html", market_html, status)
            return raw
    except HTTPError as exc:
        exc.close()
        refused = exc.code in (401, 403, 429)
        raise PublicFetchError("euro_study_http_rejected", "http_refused" if refused else "http_error", exc.code) from None
    except PublicFetchError:
        raise
    except OSError:
        raise PublicFetchError("euro_study_connection_failed", "connection_error") from None
    except (HTTPException, ValueError, pm._PublicReadError):
        raise PublicFetchError("euro_study_public_response_invalid", "invalid_response") from None


def _document_source(key: str, *, prefix=False) -> str:
    if (not isinstance(key, str) or (not key and not prefix) or len(key) > 1024
            or any(ord(ch) < 32 for ch in key)):
        raise ValueError("euro_study_key_invalid")
    return _SOURCE_PREFIX + key


def document_bytes(key, document):
    """Canonical envelope whose SHA-256 identifies a sealed study document."""
    return _encode({"namespace": _NAMESPACE, "key": key, "document": document})


def _document(key, raw):
    envelope = json.loads(bytes(raw))
    if (envelope.get("namespace") != _NAMESPACE or envelope.get("key") != key
            or not isinstance(envelope.get("document"), dict)):
        raise ValueError("euro_study_document_binding_invalid")
    return envelope["document"]


def source_state(store, first_key, *, as_of=None):
    """Follow one source's immutable first refusal and its digest-bound releases."""
    namespace = "calendar-source/fotmob" if first_key == _CALENDAR_PAUSE else first_key
    pause_key = first_key
    recovery = None
    while (pause := store.latest(pause_key)) is not None:
        pause_id = sha256(document_bytes(pause_key, pause)).hexdigest()
        recovery_key = f"{namespace}/recovered/{pause_id}"
        next_recovery = store.latest(recovery_key)
        if next_recovery is None:
            return pause_key, pause, recovery_key, recovery
        if next_recovery.get("pause_sha256") != pause_id:
            raise ValueError("calendar_recovery_binding_invalid")
        if as_of is not None and datetime.fromisoformat(next_recovery["recovered_utc"]) > as_of:
            return pause_key, pause, recovery_key, recovery
        recovery = next_recovery
        pause_key = f"{namespace}/paused-after/{pause_id}"
    return pause_key, None, None, recovery


def calendar_state(store):
    return source_state(store, _CALENDAR_PAUSE)


def calendar_status(store):
    key, pause, _, recovery = calendar_state(store)
    if pause is None:
        return {"status": "active", "last_recovery": recovery}
    return {"status": "paused", "since_utc": pause["failed_utc"], "category": pause["category"],
            "http_status": pause["http_status"], "pause_sha256": sha256(document_bytes(key, pause)).hexdigest()}


def recover_source(store, first_key, pause_id, basis):
    """Called under the collector's lock, against the exact active pause."""
    key, pause, recovery_key, last = source_state(store, first_key)
    if not basis or not basis.strip() or len(basis) > 500 or not basis.isprintable():
        raise ValueError("calendar_recovery_basis_required")
    if pause is None:
        if last and last["pause_sha256"] == pause_id and last["basis"] == basis:
            return last
        raise ValueError("calendar_not_paused")
    if sha256(document_bytes(key, pause)).hexdigest() != pause_id:
        raise ValueError("calendar_pause_reference_mismatch")
    return store.save(recovery_key, {"pause_sha256": pause_id, "basis": basis,
                                    "recovered_utc": _utc_now().isoformat()})


def recover_calendar(store, pause_id, basis):
    return recover_source(store, _CALENDAR_PAUSE, pause_id, basis)


def source_status(store, first_key):
    key, pause, _, recovery = source_state(store, first_key)
    if pause is None:
        return {"state": "active", "last_recovery": recovery}
    return {"state": "paused", "pause": pause, "pause_sha256": sha256(document_bytes(key, pause)).hexdigest()}


class StudyStore:
    """One verified application connection. Each database block finishes before network I/O."""

    validate_request = staticmethod(_request)

    def __init__(self, conn):
        if getattr(conn, "_papersim_managed_root", None) is None:
            raise ValueError("euro_study_managed_connection_required")
        self.conn = conn
        # PostgreSQL session locks are reentrant. Two users of the same session
        # must report busy too, including two StudyStore wrappers for one connection.
        self._session_guard = vars(conn).setdefault("_euro_soccer_study_guard", Lock())

    def _require_idle(self):
        if self.conn.info.transaction_status.name != "IDLE":
            raise ValueError("euro_study_connection_not_idle")

    @contextmanager
    def scan_lock(self):
        if not self._session_guard.acquire(blocking=False):
            yield False
            return
        acquired = False
        try:
            self._require_idle()
            with self.conn.transaction():
                acquired = self.conn.execute(
                    "SELECT pg_try_advisory_lock(hashtextextended(%s, 0))", (_SCAN_LOCK,)).fetchone()[0]
            yield acquired
        finally:
            try:
                if acquired and not self.conn.closed:
                    self._require_idle()
                    with self.conn.transaction():
                        released = self.conn.execute(
                            "SELECT pg_advisory_unlock(hashtextextended(%s, 0))", (_SCAN_LOCK,)).fetchone()[0]
                        if not released:
                            raise RuntimeError("euro_study_session_lock_lost")
            except BaseException:
                self.conn.close()
                raise
            finally:
                self._session_guard.release()

    def _register(self, content, kind, source, fetched_at):
        return snapshots.register_snapshot(self.conn, snapshots.SnapshotRegistration(content, kind, source, fetched_at))

    def _seal_response(self, request, raw, requested_at, received_at):
        """Archive a validated public request and its exact response bytes atomically."""
        source = _NAMESPACE + "/requests/" + sha256(_encode(request)).hexdigest()
        with self.conn.transaction():
            digest = self._register(raw, _RAW, source, received_at)["content_sha256"]
            receipt = {"namespace": _NAMESPACE, "request_key": source, "receipt_id": str(uuid4()),
                       "request": request, "requested_at": requested_at.isoformat(),
                       "received_at": received_at.isoformat(), "body_sha256": digest}
            registered = self._register(_encode(receipt), _RECEIPT, source, received_at)
            if registered["kind"] != _RECEIPT or registered["source"] != source:
                raise ValueError("euro_study_receipt_binding_invalid")
        return digest, registered["content_sha256"]

    def _cached(self, source, now, max_age):
        with self.conn.transaction():
            row = self.conn.execute(
                "SELECT content, fetched_at FROM papersim.snapshots "
                "WHERE kind = %s AND source = %s AND fetched_at BETWEEN %s AND %s "
                "ORDER BY fetched_at DESC, content_sha256 DESC LIMIT 1",
                (_RECEIPT, source, now - max_age, now)).fetchone()
            if row is None:
                return None
            receipt = json.loads(bytes(row[0]))
            digest = receipt["body_sha256"]
            registered = snapshots.read_snapshot(self.conn, digest)
            if (receipt["namespace"] != _NAMESPACE or receipt["request_key"] != source
                    or datetime.fromisoformat(receipt["received_at"]) != row[1] or registered is None
                    or datetime.fromisoformat(receipt["requested_at"]) > row[1]
                    or sha256(registered["content"]).hexdigest() != digest):
                raise ValueError("euro_study_cached_receipt_invalid")
            return registered["content"], row[1], digest, sha256(bytes(row[0])).hexdigest()

    def fetch(self, url, body=None, *, max_age: timedelta | None = None, decode_calendar=None) -> ArchivedResponse:
        """Seal accepted calendar bytes and the distinct receipt before returning fixtures."""
        self._require_idle()
        request = self.validate_request(url, body)
        source = _NAMESPACE + "/requests/" + sha256(_encode(request)).hexdigest()
        requested_at = _utc_now()
        if max_age is not None and (not isinstance(max_age, timedelta) or max_age < timedelta(0)):
            raise ValueError("euro_study_cache_age_invalid")
        archive = None if max_age is None else self._cached(source, requested_at, max_age)
        if archive is None:
            raw = _download(request)
            received_at = _utc_now()
            if decode_calendar is not None:
                payload = decode_calendar(raw, received_at)
            digest, receipt_digest = self._seal_response(request, raw, requested_at, received_at)
            if received_at < requested_at:
                raise ValueError("euro_study_receipt_time_invalid")
        else:
            raw, received_at, digest, receipt_digest = archive
            if decode_calendar is not None:
                payload = decode_calendar(raw, received_at)
        if decode_calendar is None:
            payload = json.loads(raw) if request.get("response_media_type", "application/json") == "application/json" else None
        return ArchivedResponse(payload, received_at, digest, raw, receipt_digest)

    def _last_calendar_attempt(self, prefix):
        with self.conn.transaction():
            row = self.conn.execute(
                "SELECT source, content FROM papersim.snapshots WHERE kind = %s AND starts_with(source, %s) "
                "ORDER BY fetched_at DESC, content_sha256 DESC LIMIT 1",
                (_DOCUMENT, _document_source(prefix))).fetchone()
        return _document(row[0].removeprefix(_SOURCE_PREFIX), row[1]) if row else {}

    def fetch_calendar(self, league, season, max_age):
        """Both scans share the validated calendar and the durable source failure policy."""
        url = sources.calendar_url(league, season)
        prefix = f"calendar-source/{league}/{season}/"
        pause_key, pause, _, recovery = calendar_state(self)
        if pause:
            raise CalendarUnavailable(pause)
        last = self._last_calendar_attempt(prefix)
        attempt = last.get("consecutive_failures", 0)
        now = _utc_now()
        if attempt and now < datetime.fromisoformat(last["retry_after_utc"]):
            raise CalendarUnavailable(last)

        def decode(raw, received):
            # Some interception pages are labelled JSON. Never retain the response body.
            prefix = raw[:4096].removeprefix(b"\xef\xbb\xbf").lstrip()
            if re.match(rb"(?:<!--.*?-->\s*|<\?xml[^>]*>\s*)*<(?:!doctype\s+html|html|head|body)\b",
                        prefix, flags=re.DOTALL | re.I):
                raise PublicFetchError("euro_study_calendar_html", "html_instead_of_calendar", 200)
            try:
                return sources.parse_calendar(league, season, raw, observed_at=received)
            except (ValueError, KeyError, TypeError, AttributeError, IndexError, OverflowError):
                raise PublicFetchError("euro_study_calendar_invalid", "invalid_response") from None

        try:
            # A pre-recovery cached response cannot establish that collection resumed.
            if recovery is not None and max_age is not None:
                since_recovery = now - datetime.fromisoformat(recovery["recovered_utc"])
                max_age = max(timedelta(0), min(max_age, since_recovery))
            response = self.fetch(url, max_age=max_age, decode_calendar=decode)
        except PublicFetchError as error:
            at = _utc_now()
            minutes = min(60, 5 * 2 ** min(attempt, 4))
            record = {"league": league, "season": season, "category": error.category,
                      "http_status": error.http_status, "failed_utc": at.isoformat(),
                      "consecutive_failures": attempt + 1, "retry_after_utc": None}
            if error.category in CALENDAR_PAUSE_CATEGORIES:
                record = self.save(pause_key, record)
            else:
                record["retry_after_utc"] = (at + timedelta(minutes=minutes)).isoformat()
                self.save(prefix + at.isoformat(), record)
            raise CalendarUnavailable(record) from None
        if attempt:
            self.save(prefix + now.isoformat(), {"consecutive_failures": 0, "recovered_utc": now.isoformat()})
        return response

    def _latest(self, key, source):
        row = self.conn.execute(
            "SELECT content FROM papersim.snapshots WHERE kind = %s AND source = %s",
            (_DOCUMENT, source)).fetchone()
        return _document(key, row[0]) if row is not None else None

    def latest(self, key: str) -> dict | None:
        self._require_idle()
        source = _document_source(key)
        with self.conn.transaction():
            return self._latest(key, source)

    def save(self, key: str, document: dict) -> dict:
        """Seal a slot once and return the original document to any later callers."""
        self._require_idle()
        source = _document_source(key)
        if not isinstance(document, dict):
            raise ValueError("euro_study_document_invalid")
        raw = document_bytes(key, document)
        return self._seal_once(key, source, lambda: raw)

    def save_at_decision(self, key, decide):
        """Decide under the slot lock using the database clock. None declines the slot."""
        self._require_idle()
        def current():
            at, = self.conn.execute("SELECT clock_timestamp()").fetchone()
            document = decide(at)
            if document is None:
                return None
            if not isinstance(document, dict):
                raise ValueError("euro_study_document_invalid")
            return document_bytes(key, document)
        return self._seal_once(key, _document_source(key), current)

    def _seal_once(self, key, source, build):
        with self.conn.transaction():
            self.conn.execute("SET TRANSACTION ISOLATION LEVEL READ COMMITTED")
            self.conn.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))", (source,))
            existing = self._latest(key, source)
            if existing is not None:
                return existing
            raw = build()
            if raw is None:
                return None
            registered = self._register(raw, _DOCUMENT, source, _utc_now())
            if registered["kind"] != _DOCUMENT or registered["source"] != source:
                raise ValueError("euro_study_document_binding_invalid")
            return _document(key, raw)

    def keys(self, prefix: str) -> set[str]:
        self._require_idle()
        source_prefix = _document_source(prefix, prefix=True)
        with self.conn.transaction():
            rows = self.conn.execute(
                "SELECT source FROM papersim.snapshots WHERE kind = %s AND starts_with(source, %s)",
                (_DOCUMENT, source_prefix)).fetchall()
        return {source.removeprefix(_SOURCE_PREFIX) for source, in rows}

    def records(self, prefix: str, *, with_sha256=False) -> list:
        """Return sealed documents, optionally with the verified digest of their stored envelope."""
        self._require_idle()
        source_prefix = _document_source(prefix, prefix=True)
        with self.conn.transaction():
            rows = self.conn.execute(
                "SELECT source, content, content_sha256 FROM papersim.snapshots WHERE kind = %s AND starts_with(source, %s) "
                "ORDER BY source", (_DOCUMENT, source_prefix)).fetchall()
        records = []
        for source, raw, digest in rows:
            key = source.removeprefix(_SOURCE_PREFIX)
            document = _document(key, raw)
            if with_sha256:
                if sha256(raw).hexdigest() != digest:
                    raise ValueError("euro_study_document_digest_mismatch")
                records.append((key, document, digest))
            else:
                records.append((key, document))
        return records
