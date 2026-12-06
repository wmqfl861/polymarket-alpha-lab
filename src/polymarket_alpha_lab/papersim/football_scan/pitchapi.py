"""Read and archive PitchAPI football fixtures and shot-level xG."""
from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from hashlib import sha256
import json
import math
import os
from pathlib import Path
import re
import stat
from typing import Callable
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qsl, urlencode, urlsplit
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener
from uuid import uuid4

from .. import snapshots
from ..store import PapersimStoreError
from ..store_psycopg import driver_error_type


BASE_URL = "https://api.pitchapi.dev/v1"
HOST = "api.pitchapi.dev"
MAX_RESPONSE_BYTES = 4 * 1024 * 1024
REQUEST_TIMEOUT_SECONDS = 10
SNAPSHOT_RAW_KIND = "pitchapi_http_response_v1"
SNAPSHOT_RECEIPT_KIND = "pitchapi_http_receipt_v1"
SNAPSHOT_RECOVERY_KIND = "pitchapi_source_recovery_v1"
SNAPSHOT_NAMESPACE = "pitchapi/v1"
REFUSAL_STATUSES = frozenset((401, 403, 429))
_MATCH_ID = re.compile(r"m_[A-Za-z0-9]{6}\Z")
_LEAGUE_ID = re.compile(r"l_[A-Za-z0-9]{6}\Z")
_TEAM_ID = re.compile(r"t_[A-Za-z0-9]{6}\Z")
_YEAR_SEASON = re.compile(r"20[0-9]{2}(?:/20[0-9]{2})?\Z")


class PitchAPIError(ValueError):
    """A fixed, credential-free source error suitable for status records."""

    def __init__(self, code: str, http_status: int | None = None, *, pause_sha256: str | None = None):
        self.code = code
        self.http_status = http_status
        self.pause_sha256 = pause_sha256
        super().__init__(code)


@dataclass(frozen=True)
class ArchivedJSON:
    payload: dict
    raw: bytes
    body_sha256: str
    receipt_sha256: str
    requested_at: datetime
    received_at: datetime
    http_status: int


@dataclass(frozen=True)
class LeagueMatch:
    match_id: str
    league_id: str
    league_name: str
    home_team_id: str
    home_team: str
    away_team_id: str
    away_team: str
    time_utc: datetime | None
    score_home: int | None
    score_away: int | None
    status: str | None


@dataclass(frozen=True)
class League:
    league_id: str
    name: str
    country_code: str


@dataclass(frozen=True)
class ExpectedFixture:
    """A fixture independently matched to a project's registered calendar row."""

    league_id: str
    match_id: str
    home_team_id: str
    away_team_id: str
    home_team: str
    away_team: str
    kickoff: datetime
    score: tuple[int, int]
    league_name: str | None = None
    home_aliases: tuple[str, ...] = ()
    away_aliases: tuple[str, ...] = ()


def league_catalog_url() -> str:
    return f"{BASE_URL}/leagues"


def league_matches_url(league_id: str, season: str, *, status: str = "all") -> str:
    if not isinstance(league_id, str) or not _LEAGUE_ID.fullmatch(league_id):
        raise PitchAPIError("pitchapi_league_id_invalid")
    if not isinstance(season, str) or not _YEAR_SEASON.fullmatch(season):
        raise PitchAPIError("pitchapi_season_invalid")
    if season.count("/") == 1 and int(season[5:]) != int(season[:4]) + 1:
        raise PitchAPIError("pitchapi_season_invalid")
    if status not in {"played", "upcoming", "all"}:
        raise PitchAPIError("pitchapi_status_filter_invalid")
    query = urlencode({"season": season, "status": status})
    return f"{BASE_URL}/leagues/{league_id}/matches?{query}"


def match_url(match_id: str) -> str:
    if not isinstance(match_id, str) or not _MATCH_ID.fullmatch(match_id):
        raise PitchAPIError("pitchapi_match_id_invalid")
    return f"{BASE_URL}/matches/{match_id}"


def shots_url(match_id: str) -> str:
    return match_url(match_id) + "/shots"


def lineups_url(match_id: str) -> str:
    return match_url(match_id) + "/lineups"


def _validate_url(url: str) -> None:
    if not isinstance(url, str) or len(url) > 2048 or any(not 32 < ord(ch) < 127 for ch in url):
        raise PitchAPIError("pitchapi_request_invalid")
    split = urlsplit(url)
    if split.scheme != "https" or split.netloc != HOST or split.fragment or split.username or split.password:
        raise PitchAPIError("pitchapi_request_invalid")
    pairs = parse_qsl(split.query, strict_parsing=True, keep_blank_values=True, max_num_fields=4)
    query = dict(pairs)
    if len(query) != len(pairs):
        raise PitchAPIError("pitchapi_query_invalid")
    if split.path == "/v1/leagues" and not query:
        return
    if split.path == "/v1/leagues" or split.path.startswith("/v1/leagues/"):
        parts = split.path.split("/")
        if (len(parts) != 5 or parts[1:3] != ["v1", "leagues"] or not _LEAGUE_ID.fullmatch(parts[3])
                or parts[4] != "matches" or set(query) != {"season", "status"}
                or not _YEAR_SEASON.fullmatch(query["season"])
                or query["status"] not in {"played", "upcoming", "all"}):
            raise PitchAPIError("pitchapi_request_invalid")
        return
    match = re.fullmatch(r"/v1/matches/(m_[A-Za-z0-9]{6})(?:/(?:shots|lineups))?", split.path)
    if match and not query:
        return
    raise PitchAPIError("pitchapi_request_invalid")


def _canonical_bytes(value: object) -> bytes:
    try:
        return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"),
                          allow_nan=False).encode("utf-8")
    except (TypeError, ValueError):
        raise PitchAPIError("pitchapi_receipt_invalid") from None


def _refusal(status, raw):
    if status in REFUSAL_STATUSES:
        return "pitchapi_http_refused"
    prefix = raw[:1024].removeprefix(b"\xef\xbb\xbf").lstrip().lower()
    if re.match(rb"(?:<\?xml[^>]*>\s*)?(?:<!doctype\s+html\b|<html\b|<head\b|<body\b)", prefix):
        return "pitchapi_html_refused"
    return None


def _aware_time(value: object) -> datetime:
    if isinstance(value, datetime):
        parsed = value
    elif isinstance(value, str):
        try:
            parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            raise PitchAPIError("pitchapi_timestamp_invalid") from None
    else:
        raise PitchAPIError("pitchapi_timestamp_invalid")
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise PitchAPIError("pitchapi_timestamp_invalid")
    return parsed.astimezone(UTC)


def _credential_path() -> Path:
    return Path.home() / ".config" / "polymarket-alpha-lab" / "pitchapi.key"


def _read_key_file(target: Path) -> str:
    try:
        descriptor = os.open(target, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
        try:
            info = os.fstat(descriptor)
            current_uid = os.geteuid() if hasattr(os, "geteuid") else info.st_uid
            if (not stat.S_ISREG(info.st_mode) or stat.S_IMODE(info.st_mode) != 0o600 or info.st_uid != current_uid
                    or info.st_nlink != 1):
                raise PitchAPIError("pitchapi_credential_permissions_invalid")
            with os.fdopen(descriptor, "rb", closefd=False) as source:
                raw = source.read(513)
        finally:
            os.close(descriptor)
    except PitchAPIError:
        raise
    except OSError:
        raise PitchAPIError("pitchapi_credential_unavailable") from None
    if len(raw) > 512:
        raise PitchAPIError("pitchapi_credential_invalid")
    try:
        key = raw.decode("ascii").strip()
    except UnicodeDecodeError:
        raise PitchAPIError("pitchapi_credential_invalid") from None
    if not key.startswith("pk_live_") or not 16 <= len(key) <= 512 or not key.isascii() or any(ch.isspace() for ch in key):
        raise PitchAPIError("pitchapi_credential_invalid")
    return key


def _read_api_key() -> str:
    return _read_key_file(_credential_path())


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _api_key_header(headers: object) -> str:
    if not isinstance(headers, dict) or headers.keys() != {"X-API-KEY"}:
        raise PitchAPIError("pitchapi_request_headers_invalid")
    api_key = headers["X-API-KEY"]
    if (not isinstance(api_key, str) or not api_key.startswith("pk_live_")
            or not 16 <= len(api_key) <= 512 or not api_key.isascii()
            or any(character.isspace() for character in api_key)):
        raise PitchAPIError("pitchapi_credential_invalid")
    return api_key


def _http_get(url: str, headers: dict, *, timeout: float = REQUEST_TIMEOUT_SECONDS) -> tuple[int, str, bytes]:
    _validate_url(url)
    api_key = _api_key_header(headers)
    request = Request(url, headers={"X-API-KEY": api_key, "Accept": "application/json",
                                    "Accept-Encoding": "identity",
                                    "User-Agent": "polymarket-alpha-lab-readonly/1"})
    opener = build_opener(ProxyHandler({}), _NoRedirect())
    try:
        response = opener.open(request, timeout=timeout)
    except HTTPError as error:
        try:
            body = error.read(MAX_RESPONSE_BYTES + 1)
            return int(error.code), error.geturl(), body
        finally:
            error.close()
    except (URLError, TimeoutError, OSError):
        raise PitchAPIError("pitchapi_transport_error") from None
    with response:
        body = response.read(MAX_RESPONSE_BYTES + 1)
        return int(response.status), response.geturl(), body


class PitchAPIClient:
    """A bounded, redirect-free client that seals every response before decoding it."""

    def __init__(self, connection, *, clock: Callable[[], datetime] = lambda: datetime.now(UTC), transport=None):
        if getattr(connection, "_papersim_managed_root", None) is None:
            raise PitchAPIError("pitchapi_managed_connection_required")
        self.connection = connection
        self.clock = clock
        self.transport = transport or _http_get

    @contextmanager
    def _archive_transaction(self, failure):
        try:
            with self.connection.transaction():
                yield
        except PitchAPIError:
            raise
        except PapersimStoreError:
            raise PitchAPIError(failure) from None
        except driver_error_type():
            raise PitchAPIError(failure) from None

    def _source_lock(self):
        self.connection.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))",
                                (SNAPSHOT_NAMESPACE + "/source-access",))

    def _source_status(self):
        # Pair releases with one immutable denial. Unreleased denials take precedence even when clocks tie.
        row = self.connection.execute(
            """SELECT p.content, p.content_sha256, r.content, r.content_sha256
               FROM papersim.snapshots p
               LEFT JOIN papersim.snapshots r ON r.kind = %s AND r.source = %s || p.content_sha256
               WHERE p.kind = %s AND (
                 convert_from(p.content, 'UTF8')::jsonb->>'source_pause' IN ('pitchapi_http_refused','pitchapi_html_refused')
                 OR convert_from(p.content, 'UTF8')::jsonb->>'http_status' IN ('401','403','429'))
               ORDER BY (r.content_sha256 IS NULL) DESC, r.fetched_at DESC, p.fetched_at DESC, p.content_sha256 DESC
               LIMIT 1""",
            (SNAPSHOT_RECOVERY_KIND, SNAPSHOT_NAMESPACE + "/recoveries/", SNAPSHOT_RECEIPT_KIND),
        ).fetchone()
        if row is None:
            return {"status": "active", "last_recovery": None}
        original, pause_id, released, release_id = row
        try:
            raw = bytes(original)
            refusal = json.loads(raw)
            status = refusal["http_status"]
            category = refusal.get("source_pause") or "pitchapi_http_refused"
            if (sha256(raw).hexdigest() != pause_id or refusal["namespace"] != SNAPSHOT_NAMESPACE or
                    refusal["schema_version"] != 1 or category not in {"pitchapi_http_refused", "pitchapi_html_refused"} or
                    type(status) is not int or (category == "pitchapi_http_refused" and status not in REFUSAL_STATUSES)):
                raise ValueError
            since = _aware_time(refusal["received_at"])
            if released is None:
                return {"status": "paused", "since_utc": since.isoformat(), "http_status": status,
                        "category": category, "pause_sha256": pause_id}
            decision = json.loads(bytes(released))
            if (sha256(bytes(released)).hexdigest() != release_id or decision["namespace"] != SNAPSHOT_NAMESPACE
                    or decision["schema_version"] != 1 or decision["pause_sha256"] != pause_id):
                raise ValueError
            _aware_time(decision["recovered_utc"])
            return {"status": "active", "last_recovery": decision | {"recovery_sha256": release_id}}
        except (KeyError, TypeError, ValueError):
            raise PitchAPIError("pitchapi_archive_invalid") from None

    def source_status(self):
        """Read the committed source decision without writing or requesting provider data."""
        with self._archive_transaction("pitchapi_archive_read_failed"):
            self.connection.execute("SET TRANSACTION READ ONLY")
            return self._source_status()

    def recover_source(self, pause_id, basis):
        if not isinstance(pause_id, str) or not re.fullmatch(r"[a-f0-9]{64}", pause_id):
            raise PitchAPIError("pitchapi_pause_reference_invalid")
        if not isinstance(basis, str) or not basis.strip() or len(basis) > 500 or not basis.isprintable():
            raise PitchAPIError("pitchapi_recovery_basis_required")
        with self._archive_transaction("pitchapi_archive_write_failed"):
            self._source_lock()
            state = self._source_status()
            if state["status"] == "active":
                prior = state["last_recovery"]
                if prior and prior["pause_sha256"] == pause_id and prior["basis"] == basis:
                    return state
                raise PitchAPIError("pitchapi_not_paused")
            if pause_id != state["pause_sha256"]:
                raise PitchAPIError("pitchapi_pause_reference_mismatch")
            at = _aware_time(self.connection.execute("SELECT clock_timestamp()").fetchone()[0])
            decision = {"namespace": SNAPSHOT_NAMESPACE, "schema_version": 1, "pause_sha256": pause_id,
                        "basis": basis, "recovered_utc": at.isoformat()}
            registration = snapshots.SnapshotRegistration(_canonical_bytes(decision), SNAPSHOT_RECOVERY_KIND,
                                                           SNAPSHOT_NAMESPACE + "/recoveries/" + pause_id, at)
            result = snapshots.register_snapshot(self.connection, registration)
            if result["content_sha256"] != registration.content_sha256:
                raise PitchAPIError("pitchapi_recovery_snapshot_conflict")
            return self._source_status()

    def _released_before(self, pause_id, cutoff):
        row = self.connection.execute(
            "SELECT content, content_sha256 FROM papersim.snapshots WHERE kind = %s AND source = %s AND fetched_at <= %s",
            (SNAPSHOT_RECOVERY_KIND, SNAPSHOT_NAMESPACE + "/recoveries/" + pause_id, cutoff),
        ).fetchone()
        if row is None:
            return False
        raw, digest = bytes(row[0]), row[1]
        try:
            decision = json.loads(raw)
            if (sha256(raw).hexdigest() != digest or decision["pause_sha256"] != pause_id or
                    decision["namespace"] != SNAPSHOT_NAMESPACE or decision["schema_version"] != 1 or
                    _aware_time(decision["recovered_utc"]) > cutoff):
                raise ValueError
        except (KeyError, TypeError, ValueError):
            raise PitchAPIError("pitchapi_archive_invalid") from None
        return True

    def read_archived(self, url: str, *, after: datetime | None = None) -> ArchivedJSON | None:
        """Read the latest exact request and its verified response at the current clock."""
        _validate_url(url)
        cutoff = _aware_time(self.clock())
        lower = _aware_time(after) if after is not None else None
        with self._archive_transaction("pitchapi_archive_read_failed"):
            row = self.connection.execute(
                """SELECT content_sha256, content, fetched_at FROM papersim.snapshots
                   WHERE kind = %s AND fetched_at <= %s
                     AND convert_from(content, 'UTF8')::jsonb->'request'->>'url' = %s
                   ORDER BY fetched_at DESC, content_sha256 DESC LIMIT 1""",
                (SNAPSHOT_RECEIPT_KIND, cutoff, url),
            ).fetchone()
            if row is None:
                return None
            receipt_hash, encoded, fetched_at = row
            try:
                encoded = bytes(encoded)
                receipt = json.loads(encoded)
                request = {"method": "GET", "url": url}
                requested_at = _aware_time(receipt["requested_at"])
                received_at = _aware_time(receipt["received_at"])
                status = receipt["http_status"]
                expected_key = SNAPSHOT_NAMESPACE + "/requests/" + sha256(_canonical_bytes(request)).hexdigest()
                if (sha256(encoded).hexdigest() != receipt_hash or receipt["namespace"] != SNAPSHOT_NAMESPACE
                        or receipt["schema_version"] != 1 or receipt["request"] != request
                        or receipt["request_key"] != expected_key or received_at != fetched_at
                        or not requested_at <= received_at <= cutoff or type(status) is not int):
                    raise ValueError
                refusal = receipt.get("source_pause")
                if refusal in {"pitchapi_http_refused", "pitchapi_html_refused"} or status in REFUSAL_STATUSES:
                    if self._released_before(receipt_hash, cutoff):
                        return None
                    raise PitchAPIError(refusal or "pitchapi_http_refused", status, pause_sha256=receipt_hash)
                if status != 200 or lower is not None and requested_at < lower:
                    return None
                body_hash = receipt["body_sha256"]
                raw = self.connection.execute(
                    "SELECT content FROM papersim.snapshots WHERE content_sha256 = %s AND kind = %s",
                    (body_hash, SNAPSHOT_RAW_KIND),
                ).fetchone()
                if raw is None:
                    raise ValueError
                raw = bytes(raw[0])
                if _refusal(status, raw):
                    if self._released_before(receipt_hash, cutoff):
                        return None
                    raise PitchAPIError(_refusal(status, raw), status, pause_sha256=receipt_hash)
                payload = json.loads(raw)
                if (not 0 < len(raw) <= MAX_RESPONSE_BYTES or sha256(raw).hexdigest() != body_hash
                        or not isinstance(payload, dict)):
                    raise ValueError
            except PitchAPIError:
                raise
            except (KeyError, TypeError, ValueError):
                raise PitchAPIError("pitchapi_archive_invalid") from None
        return ArchivedJSON(payload, raw, body_hash, receipt_hash, requested_at, received_at, status)

    def fetch_json(self, url: str) -> ArchivedJSON:
        _validate_url(url)
        # A refusal must commit before another process is allowed to start a request.
        error = None
        with self._archive_transaction("pitchapi_archive_transaction_failed"):
            self._source_lock()
            pause = self._source_status()
            if pause["status"] == "paused":
                raise PitchAPIError(pause["category"], pause["http_status"], pause_sha256=pause["pause_sha256"])
            try:
                response = self._capture(url)
            except PitchAPIError as exc:
                error = exc
        if error is not None:
            raise error
        return response

    def _capture(self, url: str) -> ArchivedJSON:
        api_key = _read_api_key()
        request_document = {"method": "GET", "url": url}
        request_bytes = _canonical_bytes(request_document)
        request_key = SNAPSHOT_NAMESPACE + "/requests/" + sha256(request_bytes).hexdigest()
        requested_at = _aware_time(self.clock())
        try:
            status, final_url, raw = self.transport(url, {"X-API-KEY": api_key})
        except PitchAPIError:
            raise
        except Exception:
            raise PitchAPIError("pitchapi_transport_error") from None
        received_at = _aware_time(self.clock())
        if final_url != url:
            raise PitchAPIError("pitchapi_redirect_refused")
        if received_at < requested_at:
            raise PitchAPIError("pitchapi_receipt_time_invalid")
        if not isinstance(raw, bytes) or not raw and status not in REFUSAL_STATUSES or len(raw) > MAX_RESPONSE_BYTES:
            raise PitchAPIError("pitchapi_response_size_invalid", status)
        try:
            key_bytes = api_key.encode("ascii")
        except UnicodeEncodeError:
            raise PitchAPIError("pitchapi_credential_invalid") from None
        if key_bytes in raw:
            raise PitchAPIError("pitchapi_response_contains_credential", status)
        if isinstance(status, bool) or not isinstance(status, int) or not 100 <= status <= 599:
            raise PitchAPIError("pitchapi_http_status_invalid")

        raw_digest = sha256(raw).hexdigest()
        receipt_id = str(uuid4())
        receipt = {
            "schema_version": 1,
            "namespace": SNAPSHOT_NAMESPACE,
            "request_key": request_key,
            "receipt_id": receipt_id,
            "request": request_document,
            "requested_at": requested_at.isoformat(),
            "received_at": received_at.isoformat(),
            "http_status": status,
            "body_sha256": raw_digest,
        }
        refusal = _refusal(status, raw)
        if refusal:
            receipt["source_pause"] = refusal
        receipt_bytes = _canonical_bytes(receipt)
        receipt_source = SNAPSHOT_NAMESPACE + "/receipts/" + receipt_id
        receipt_digest = sha256(receipt_bytes).hexdigest()
        try:
            with self.connection.transaction():
                if raw:
                    raw_row = snapshots.SnapshotRegistration(raw, SNAPSHOT_RAW_KIND, url, received_at)
                    registered_raw = snapshots.register_snapshot(self.connection, raw_row)
                    if registered_raw.get("content_sha256") != raw_digest:
                        raise PitchAPIError("pitchapi_raw_snapshot_conflict", status)
                receipt_row = snapshots.SnapshotRegistration(receipt_bytes, SNAPSHOT_RECEIPT_KIND, receipt_source,
                                                             received_at)
                registered_receipt = snapshots.register_snapshot(self.connection, receipt_row)
                if registered_receipt.get("content_sha256") != receipt_digest:
                    raise PitchAPIError("pitchapi_receipt_snapshot_conflict", status)
        except PitchAPIError:
            raise
        except Exception as error:
            if isinstance(error, PapersimStoreError) or isinstance(error, driver_error_type()):
                raise PitchAPIError("pitchapi_archive_write_failed", status) from None
            raise

        if refusal:
            raise PitchAPIError(refusal, status, pause_sha256=receipt_digest)
        if status != 200:
            code = ("pitchapi_redirect_refused" if status in {301, 302, 303, 307, 308} else
                    "pitchapi_http_refused" if status in {401, 403, 429} else "pitchapi_http_error")
            raise PitchAPIError(code, status)
        try:
            payload = json.loads(raw)
        except (json.JSONDecodeError, UnicodeDecodeError):
            raise PitchAPIError("pitchapi_json_invalid", status) from None
        if not isinstance(payload, dict):
            raise PitchAPIError("pitchapi_envelope_invalid", status)
        return ArchivedJSON(payload, raw, raw_digest, receipt_digest, requested_at, received_at, status)

    def fetch_league_catalog(self) -> ArchivedJSON:
        return self.fetch_json(league_catalog_url())

    def fetch_league_matches(self, league_id: str, season: str, *, status: str = "all") -> ArchivedJSON:
        return self.fetch_json(league_matches_url(league_id, season, status=status))

    def fetch_match(self, match_id: str) -> ArchivedJSON:
        return self.fetch_json(match_url(match_id))

    def fetch_shots(self, match_id: str) -> ArchivedJSON:
        return self.fetch_json(shots_url(match_id))


def _envelope_data(payload: object) -> dict:
    if not isinstance(payload, dict) or not isinstance(payload.get("data"), dict):
        raise PitchAPIError("pitchapi_envelope_invalid")
    return payload["data"]


def _required_text(value: object, error_code: str) -> str:
    if not isinstance(value, str) or not value or len(value) > 256 or not value.strip():
        raise PitchAPIError(error_code)
    return value.strip()


def _team(value: object) -> tuple[str, str]:
    if not isinstance(value, dict):
        raise PitchAPIError("pitchapi_team_invalid")
    team_id = _required_text(value.get("id"), "pitchapi_team_id_invalid")
    name = _required_text(value.get("name"), "pitchapi_team_name_invalid")
    if not _TEAM_ID.fullmatch(team_id):
        raise PitchAPIError("pitchapi_team_id_invalid")
    return team_id, name


def parse_league_catalog(payload: object) -> tuple[League, ...]:
    """Parse the public catalog without guessing at missing identifiers."""
    rows = _envelope_data(payload).get("leagues")
    if not isinstance(rows, list) or len(rows) > 1000:
        raise PitchAPIError("pitchapi_league_catalog_invalid")
    leagues = []
    seen = set()
    for row in rows:
        if not isinstance(row, dict):
            raise PitchAPIError("pitchapi_league_catalog_invalid")
        league_id = _required_text(row.get("id"), "pitchapi_league_id_invalid")
        name = _required_text(row.get("name"), "pitchapi_league_name_invalid")
        country_code = _required_text(row.get("country_code"), "pitchapi_league_country_invalid")
        if not _LEAGUE_ID.fullmatch(league_id) or league_id in seen:
            raise PitchAPIError("pitchapi_league_id_invalid")
        seen.add(league_id)
        leagues.append(League(league_id, name, country_code))
    return tuple(leagues)


def _score(value: object, error_code: str) -> int | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value <= 99:
        raise PitchAPIError(error_code)
    return value


def parse_league_matches(payload: object, expected_league_id: str) -> tuple[LeagueMatch, ...]:
    """Parse the documented ``data.league`` and ``data.matches`` envelope."""
    if not isinstance(expected_league_id, str) or not _LEAGUE_ID.fullmatch(expected_league_id):
        raise PitchAPIError("pitchapi_league_id_invalid")
    data = _envelope_data(payload)
    league = data.get("league")
    rows = data.get("matches")
    if not isinstance(league, dict) or league.get("id") != expected_league_id or not isinstance(rows, list):
        raise PitchAPIError("pitchapi_league_matches_invalid")
    league_name = _required_text(league.get("name"), "pitchapi_league_name_invalid")
    matches = []
    seen = set()
    for row in rows:
        if not isinstance(row, dict):
            raise PitchAPIError("pitchapi_league_match_invalid")
        match_id = _required_text(row.get("id"), "pitchapi_match_id_invalid")
        if not _MATCH_ID.fullmatch(match_id) or match_id in seen:
            raise PitchAPIError("pitchapi_match_id_invalid")
        seen.add(match_id)
        home_id, home_name = _team(row.get("home_team"))
        away_id, away_name = _team(row.get("away_team"))
        if home_id == away_id:
            raise PitchAPIError("pitchapi_match_team_identity_invalid")
        time_raw = row.get("time_utc")
        kickoff = None if time_raw is None else _aware_time(time_raw)
        score_home = _score(row.get("score_home"), "pitchapi_match_score_invalid")
        score_away = _score(row.get("score_away"), "pitchapi_match_score_invalid")
        if (score_home is None) != (score_away is None):
            raise PitchAPIError("pitchapi_match_score_invalid")
        status = row.get("status")
        if status is not None and (not isinstance(status, str) or not status or len(status) > 64):
            raise PitchAPIError("pitchapi_match_status_invalid")
        matches.append(LeagueMatch(match_id, expected_league_id, league_name, home_id, home_name,
                                   away_id, away_name, kickoff, score_home, score_away, status))
    return tuple(matches)


def _name_key(name: object) -> str:
    if not isinstance(name, str) or not name.strip():
        return ""
    return "".join(char for char in name.casefold() if char.isalnum())


def _matches_team_name(actual: str, expected: str, aliases: tuple[str, ...]) -> bool:
    actual_key = _name_key(actual)
    return bool(actual_key) and actual_key in {_name_key(item) for item in (expected, *aliases)}


def _parse_match(payload: object) -> dict:
    data = _envelope_data(payload)
    match_id = _required_text(data.get("id"), "pitchapi_match_id_invalid")
    league = data.get("league")
    if not _MATCH_ID.fullmatch(match_id) or not isinstance(league, dict):
        raise PitchAPIError("pitchapi_match_invalid")
    league_id = _required_text(league.get("id"), "pitchapi_league_id_invalid")
    league_name = _required_text(league.get("name"), "pitchapi_league_name_invalid")
    if not _LEAGUE_ID.fullmatch(league_id):
        raise PitchAPIError("pitchapi_league_id_invalid")
    home_id, home_name = _team(data.get("home_team"))
    away_id, away_name = _team(data.get("away_team"))
    kickoff = _aware_time(data.get("time_utc"))
    score_home = _score(data.get("score_home"), "pitchapi_match_score_invalid")
    score_away = _score(data.get("score_away"), "pitchapi_match_score_invalid")
    if (score_home is None or score_away is None or not isinstance(data.get("status"), str)):
        raise PitchAPIError("pitchapi_match_incomplete")
    return {"id": match_id, "league_id": league_id, "league_name": league_name,
            "home_team_id": home_id, "home_team": home_name, "away_team_id": away_id,
            "away_team": away_name, "kickoff": kickoff, "score": (score_home, score_away),
            "status": data["status"], "awarded": data.get("awarded") is True,
            "cancelled": data.get("cancelled") is True}


def _validate_expected(expected: ExpectedFixture) -> None:
    if not isinstance(expected, ExpectedFixture):
        raise PitchAPIError("pitchapi_expected_fixture_invalid")
    if (not _LEAGUE_ID.fullmatch(expected.league_id) or not _MATCH_ID.fullmatch(expected.match_id)
            or not _TEAM_ID.fullmatch(expected.home_team_id) or not _TEAM_ID.fullmatch(expected.away_team_id)
            or expected.home_team_id == expected.away_team_id or not _name_key(expected.home_team)
            or not _name_key(expected.away_team) or not isinstance(expected.score, tuple)
            or len(expected.score) != 2):
        raise PitchAPIError("pitchapi_expected_fixture_invalid")
    _aware_time(expected.kickoff)
    for value in expected.score:
        if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value <= 99:
            raise PitchAPIError("pitchapi_expected_fixture_invalid")


def _match_identity(match: dict, expected: ExpectedFixture) -> bool:
    if (match["id"] != expected.match_id or match["league_id"] != expected.league_id
            or (expected.league_name and _name_key(match["league_name"]) != _name_key(expected.league_name))
            or match["home_team_id"] != expected.home_team_id or match["away_team_id"] != expected.away_team_id
            or match["kickoff"] != _aware_time(expected.kickoff)
            or match["score"] != expected.score or match["status"] != "finished"
            or match["awarded"] or match["cancelled"]
            or not _matches_team_name(match["home_team"], expected.home_team, expected.home_aliases)
            or not _matches_team_name(match["away_team"], expected.away_team, expected.away_aliases)):
        return False
    return True


def _shot_xg(payload: object, expected: ExpectedFixture) -> tuple[float, float]:
    data = _envelope_data(payload)
    if data.get("match_id") != expected.match_id or not isinstance(data.get("periods"), list) or not data["periods"]:
        raise PitchAPIError("pitchapi_shots_incomplete")
    totals = {expected.home_team_id: Decimal(0), expected.away_team_id: Decimal(0)}
    seen = set()
    for period in data["periods"]:
        if not isinstance(period, dict) or not isinstance(period.get("shots"), list):
            raise PitchAPIError("pitchapi_shots_incomplete")
        for shot in period["shots"]:
            if not isinstance(shot, dict):
                raise PitchAPIError("pitchapi_shot_invalid")
            shot_id = _required_text(shot.get("id"), "pitchapi_shot_id_invalid")
            team_id = shot.get("team_id")
            if shot_id in seen or team_id not in totals:
                raise PitchAPIError("pitchapi_shot_identity_invalid")
            seen.add(shot_id)
            value = shot.get("expected_goals")
            if isinstance(value, bool) or not isinstance(value, (int, float, Decimal)):
                raise PitchAPIError("pitchapi_shot_xg_invalid")
            try:
                xg = Decimal(str(value))
            except InvalidOperation:
                raise PitchAPIError("pitchapi_shot_xg_invalid") from None
            if not xg.is_finite() or not 0 <= xg <= 1:
                raise PitchAPIError("pitchapi_shot_xg_invalid")
            totals[team_id] += xg
    home_xg, away_xg = float(totals[expected.home_team_id]), float(totals[expected.away_team_id])
    if not math.isfinite(home_xg) or not math.isfinite(away_xg) or max(home_xg, away_xg) > 30:
        raise PitchAPIError("pitchapi_shot_xg_invalid")
    return home_xg, away_xg


def result_from_payloads(league_id: str, match_id: str, expected: ExpectedFixture,
                         match_payload: object, shots_payload: object) -> list[float | int] | None:
    """Validate archived match and shots responses and return the scan's four-value result."""
    _validate_expected(expected)
    if expected.league_id != league_id or expected.match_id != match_id:
        return None
    match = _parse_match(match_payload)
    if not _match_identity(match, expected):
        return None
    home_xg, away_xg = _shot_xg(shots_payload, expected)
    return [home_xg, away_xg, expected.score[0], expected.score[1]]
