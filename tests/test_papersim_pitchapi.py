import hashlib
from contextlib import contextmanager
from email.message import Message
from io import BytesIO
import json
from datetime import UTC, datetime
from pathlib import Path
from urllib.error import HTTPError

import pytest

from polymarket_alpha_lab.papersim import snapshots
from polymarket_alpha_lab.papersim.football_scan import clubs, pitchapi


KICKOFF = datetime(2026, 11, 28, 15, 0, tzinfo=UTC)
EXPECTED = pitchapi.ExpectedFixture(
    league_id="l_abc123",
    match_id="m_abc123",
    home_team_id="t_home12",
    away_team_id="t_away12",
    home_team="Manchester City",
    away_team="Liverpool",
    kickoff=KICKOFF,
    score=(2, 1),
    league_name="Premier League",
    home_aliases=("Man City",),
)


def match_payload(**changes):
    document = {
        "data": {
            "id": "m_abc123",
            "league": {"id": "l_abc123", "name": "Premier League"},
            "home_team": {"id": "t_home12", "name": "Manchester City"},
            "away_team": {"id": "t_away12", "name": "Liverpool"},
            "score_home": 2,
            "score_away": 1,
            "status": "finished",
            "time_utc": "2026-11-28T15:00:00Z",
        }
    }
    document["data"].update(changes)
    return document


def shots_payload(*, home_xg=0.8, away_xg=0.4):
    home_shots = [{"id": "s_home", "team_id": "t_home12", "expected_goals": home_xg}]
    away_shots = [{"id": "s_away", "team_id": "t_away12", "expected_goals": away_xg}]
    return {"data": {"match_id": "m_abc123", "periods": [{"shots": home_shots + away_shots}]}}


def test_url_builders_and_allowlist_are_strict():
    assert pitchapi.league_catalog_url() == "https://api.pitchapi.dev/v1/leagues"
    assert pitchapi.league_matches_url("l_abc123", "2025/2026") == (
        "https://api.pitchapi.dev/v1/leagues/l_abc123/matches?season=2025%2F2026&status=all")
    assert pitchapi.match_url("m_abc123") == "https://api.pitchapi.dev/v1/matches/m_abc123"
    assert pitchapi.shots_url("m_abc123").endswith("/matches/m_abc123/shots")
    for url in (
        "http://api.pitchapi.dev/v1/leagues",
        "https://api.pitchapi.dev.evil/v1/leagues",
        "https://api.pitchapi.dev/v1/leagues?api_key=secret",
        "https://api.pitchapi.dev/v1/matches/m_abc123?redirect=https://example.test",
        "https://api.pitchapi.dev/v1/leagues/l_abc123/matches?season=2025%2F2026&status=all&extra=1",
    ):
        with pytest.raises(pitchapi.PitchAPIError):
            pitchapi._validate_url(url)


def test_league_matches_keep_unplayed_status_and_nullable_score():
    payload = {
        "data": {
            "league": {"id": "l_abc123", "name": "Premier League"},
            "matches": [{
                "id": "m_abc123",
                "home_team": {"id": "t_home12", "name": "Manchester City"},
                "away_team": {"id": "t_away12", "name": "Liverpool"},
                "score_home": None,
                "score_away": None,
                "status": "not_started",
                "time_utc": "2026-11-28T15:00:00Z",
            }],
        }
    }
    (row,) = pitchapi.parse_league_matches(payload, "l_abc123")
    assert row.match_id == "m_abc123"
    assert row.home_team_id == "t_home12" and row.away_team_id == "t_away12"
    assert row.time_utc == KICKOFF
    assert row.score_home is None and row.score_away is None
    assert row.status == "not_started"


def test_league_matches_reject_wrong_league_duplicate_id_and_half_score():
    base = {
        "id": "m_abc123",
        "home_team": {"id": "t_home12", "name": "Manchester City"},
        "away_team": {"id": "t_away12", "name": "Liverpool"},
        "score_home": 1,
        "score_away": 0,
        "status": "finished",
        "time_utc": "2026-11-28T15:00:00Z",
    }
    with pytest.raises(pitchapi.PitchAPIError):
        pitchapi.parse_league_matches({"data": {"league": {"id": "l_else", "name": "Other"},
                                                  "matches": [base]}}, "l_abc123")
    with pytest.raises(pitchapi.PitchAPIError):
        pitchapi.parse_league_matches({"data": {"league": {"id": "l_abc123", "name": "Premier League"},
                                                  "matches": [base, base]}}, "l_abc123")
    half_score = dict(base, score_home=None)
    with pytest.raises(pitchapi.PitchAPIError):
        pitchapi.parse_league_matches({"data": {"league": {"id": "l_abc123", "name": "Premier League"},
                                                  "matches": [half_score]}}, "l_abc123")


def test_league_selection_disambiguates_duplicate_names_with_catalog_country_codes():
    leagues = pitchapi.parse_league_catalog({"data": {"leagues": [
        {"id": "l_eng123", "name": "Premier League", "country_code": "ENG"},
        {"id": "l_egy123", "name": "Premier League", "country_code": "EGY"},
        {"id": "l_rus123", "name": "Premier League", "country_code": "RUS"},
        {"id": "l_can123", "name": "Premier League", "country_code": "CAN"},
        {"id": "l_usa123", "name": "MLS", "country_code": "USA"},
        {"id": "l_sco123", "name": "Premiership", "country_code": "SCO"},
    ]}})

    assert clubs._pitchapi_league_id(leagues, "epl") == "l_eng123"


def test_league_selection_accepts_unique_country_and_name_match():
    leagues = pitchapi.parse_league_catalog({"data": {"leagues": [
        {"id": "l_esp123", "name": "LaLiga", "country_code": "ESP"},
        {"id": "l_eng123", "name": "Championship", "country_code": "ENG"},
        {"id": "l_ger123", "name": "Bundesliga", "country_code": "GER"},
        {"id": "l_aut123", "name": "Bundesliga", "country_code": "AUT"},
    ]}})

    assert clubs._pitchapi_league_id(leagues, "lal") == "l_esp123"
    assert clubs._pitchapi_league_id(leagues, "elc") == "l_eng123"
    assert clubs._pitchapi_league_id(leagues, "bun") == "l_ger123"


def test_league_selection_fails_closed_without_one_country_and_name_match():
    wrong_country = pitchapi.parse_league_catalog({"data": {"leagues": [
        {"id": "l_egy123", "name": "Premier League", "country_code": "EGY"},
    ]}})
    duplicate_expected_country = pitchapi.parse_league_catalog({"data": {"leagues": [
        {"id": "l_eng123", "name": "Premier League", "country_code": "ENG"},
        {"id": "l_eng456", "name": "English Premier League", "country_code": "ENG"},
    ]}})

    with pytest.raises(pitchapi.PitchAPIError, match="pitchapi_league_unavailable"):
        clubs._pitchapi_league_id(wrong_country, "epl")
    with pytest.raises(pitchapi.PitchAPIError, match="pitchapi_league_unavailable"):
        clubs._pitchapi_league_id(duplicate_expected_country, "epl")


def test_cached_catalog_round_trip_preserves_country_codes_and_selection():
    catalog = {
        "received_at": "2026-12-06T08:36:01.485566Z",
        "sha256": "a" * 64,
        "receipt_sha256": "b" * 64,
        "leagues": [
            {"id": "l_eng123", "name": "Premier League", "country_code": "ENG"},
            {"id": "l_egy123", "name": "Premier League", "country_code": "EGY"},
        ],
    }
    as_of = datetime(2026, 12, 6, 8, 37, tzinfo=UTC)

    normalized, leagues = clubs._pitchapi_cached_catalog(catalog, as_of)
    reread, reread_leagues = clubs._pitchapi_cached_catalog(normalized, as_of)

    assert normalized == catalog
    assert reread == catalog
    assert leagues == reread_leagues
    assert clubs._pitchapi_league_id(reread_leagues, "epl") == "l_eng123"


def test_match_and_shots_rebuild_model_result_after_full_identity_checks():
    result = pitchapi.result_from_payloads("l_abc123", "m_abc123", EXPECTED,
                                           match_payload(), shots_payload())
    assert result == [0.8, 0.4, 2, 1]


@pytest.mark.parametrize("changes", [
        {"id": "m_others"},
        {"league": {"id": "l_others", "name": "Premier League"}},
        {"home_team": {"id": "t_others", "name": "Manchester City"}},
        {"away_team": {"id": "t_home12", "name": "Manchester City"}},
    {"time_utc": "2026-11-28T15:01:00Z"},
    {"score_home": 1},
    {"score_away": 2},
    {"status": "in_progress"},
    {"awarded": True},
    {"cancelled": True},
])
def test_match_identity_status_clock_and_score_mismatch_fail_closed(changes):
    assert pitchapi.result_from_payloads("l_abc123", "m_abc123", EXPECTED,
                                         match_payload(**changes), shots_payload()) is None


def test_team_names_allow_only_explicit_alias_and_direction_is_not_swapped():
    alias_match = match_payload(home_team={"id": "t_home12", "name": "Man City"})
    assert pitchapi.result_from_payloads("l_abc123", "m_abc123", EXPECTED,
                                         alias_match, shots_payload()) == [0.8, 0.4, 2, 1]
    swapped = match_payload(home_team={"id": "t_away12", "name": "Liverpool"},
                            away_team={"id": "t_home12", "name": "Manchester City"})
    assert pitchapi.result_from_payloads("l_abc123", "m_abc123", EXPECTED,
                                         swapped, shots_payload()) is None


@pytest.mark.parametrize("shots", [
    {"data": {"match_id": "m_others", "periods": [{"shots": []}]}},
    {"data": {"match_id": "m_abc123", "periods": []}},
    {"data": {"match_id": "m_abc123", "periods": [{"shots": [{"id": "s", "team_id": "t_others",
                                                                       "expected_goals": 0.2}]}]}},
    {"data": {"match_id": "m_abc123", "periods": [{"shots": [{"id": "s", "team_id": "t_home12"}]}]}},
    {"data": {"match_id": "m_abc123", "periods": [{"shots": [{"id": "s", "team_id": "t_home12",
                                                                       "expected_goals": float("nan")}]}]}},
    {"data": {"match_id": "m_abc123", "periods": [{"shots": [{"id": "s", "team_id": "t_home12",
                                                                       "expected_goals": 1.2}]}]}},
])
def test_incomplete_or_ambiguous_shot_response_is_not_used(shots):
    with pytest.raises(pitchapi.PitchAPIError):
        pitchapi.result_from_payloads("l_abc123", "m_abc123", EXPECTED, match_payload(), shots)


def test_zero_shot_side_is_zero_only_when_response_has_complete_period_containers():
    shots = {"data": {"match_id": "m_abc123", "periods": [{"shots": []}, {"shots": []}]}}
    assert pitchapi.result_from_payloads("l_abc123", "m_abc123", EXPECTED,
                                         match_payload(), shots) == [0.0, 0.0, 2, 1]


class ManagedConnection:
    _papersim_managed_root = Path("/managed/project")

    def __init__(self):
        self.transaction_depth = 0

    def execute(self, sql, parameters):
        assert self.transaction_depth and parameters and ("pg_advisory_xact_lock" in sql or "source_pause" in sql)
        return self

    def fetchone(self):
        return None

    @contextmanager
    def transaction(self):
        self.transaction_depth += 1
        try:
            yield
        finally:
            self.transaction_depth -= 1


def test_http_get_sends_key_only_to_allowlisted_host_and_blocks_redirects(monkeypatch):
    url = pitchapi.league_catalog_url()
    body = b'{"data":{"leagues":[]}}'
    captured = {}

    class Response(BytesIO):
        status = 200

        def __init__(self):
            super().__init__(body)
            self.headers = Message()
            self.headers["Content-Type"] = "application/json"

        def geturl(self):
            return url

    class Opener:
        def open(self, request, timeout):
            captured["request"] = request
            captured["timeout"] = timeout
            return Response()

    def build(proxy, redirect):
        captured["proxy"] = proxy
        captured["redirect"] = redirect
        return Opener()

    monkeypatch.setattr(pitchapi, "build_opener", build)
    auth = {"X-API-KEY": "pk_live_test_secret"}
    assert pitchapi._http_get(url, auth) == (200, url, body)
    request = captured["request"]
    assert request.full_url == url
    assert request.get_header("X-api-key") == "pk_live_test_secret"
    assert captured["proxy"].proxies == {}
    assert captured["redirect"].redirect_request(
        request, None, 302, "Found", Message(), "https://other.example/data") is None
    assert captured["timeout"] == pitchapi.REQUEST_TIMEOUT_SECONDS
    with pytest.raises(pitchapi.PitchAPIError, match="request_invalid"):
        pitchapi._http_get("https://attacker.example/collect", auth)
    for headers in ({"Authorization": "pk_live_test_secret"},
                    {"X-API-KEY": "pk_live_test_secret", "Authorization": "extra"},
                    {"x-api-key": "pk_live_test_secret"}):
        with pytest.raises(pitchapi.PitchAPIError, match="request_headers_invalid"):
            pitchapi._http_get(url, headers)


def test_http_get_returns_refused_redirect_response_without_following_it(monkeypatch):
    url = pitchapi.league_catalog_url()
    body = b"redirect body"
    headers = Message()
    headers["Location"] = "https://attacker.example/collect"

    class Opener:
        def open(self, request, timeout):
            raise HTTPError(url, 302, "Found", headers, BytesIO(body))

    monkeypatch.setattr(pitchapi, "build_opener", lambda *_: Opener())
    assert pitchapi._http_get(url, {"X-API-KEY": "pk_live_test_secret"}) == (302, url, body)


def test_fetch_archives_original_bytes_and_redacted_request_before_json_decode(monkeypatch):
    raw = b'{"data":{"leagues":[]}}'
    captured = {}
    registrations = []
    clock_times = iter((datetime(2026, 12, 6, 12, 0, tzinfo=UTC),
                        datetime(2026, 12, 6, 12, 0, 1, tzinfo=UTC)))

    def transport(url, headers):
        captured["url"] = url
        captured["headers"] = headers
        return 200, url, raw

    def register(connection, registration):
        assert connection is not None
        assert connection.transaction_depth >= 1
        registrations.append(registration)
        return {"content_sha256": hashlib.sha256(registration.content).hexdigest()}

    monkeypatch.setattr(snapshots, "register_snapshot", register)
    connection = ManagedConnection()
    monkeypatch.setattr(pitchapi, "_read_api_key", lambda: "pk_live_test_secret_material")
    client = pitchapi.PitchAPIClient(connection,
                                     clock=lambda: next(clock_times), transport=transport)

    response = client.fetch_league_catalog()

    assert response.payload == {"data": {"leagues": []}}
    assert response.raw == raw
    assert response.body_sha256 == hashlib.sha256(raw).hexdigest()
    assert response.received_at > response.requested_at
    assert [row.kind for row in registrations] == [pitchapi.SNAPSHOT_RAW_KIND, pitchapi.SNAPSHOT_RECEIPT_KIND]
    assert registrations[0].content == raw
    assert captured["headers"] == {"X-API-KEY": "pk_live_test_secret_material"}
    assert captured["headers"]["X-API-KEY"].encode() not in registrations[1].content
    receipt = json.loads(registrations[1].content)
    assert "X-API-KEY" not in str(receipt) and "secret_material" not in str(receipt)
    assert receipt["body_sha256"] == response.body_sha256
    assert receipt["request"] == {"method": "GET", "url": pitchapi.league_catalog_url()}
    assert connection.transaction_depth == 0


def test_client_does_not_archive_a_response_that_reflects_credential(monkeypatch):
    registrations = []
    clock_times = iter((datetime(2026, 12, 6, 12, 0, tzinfo=UTC),
                        datetime(2026, 12, 6, 12, 0, 1, tzinfo=UTC)))
    raw = b'{"error":"pk_live_test_secret_material"}'
    monkeypatch.setattr(snapshots, "register_snapshot",
                        lambda connection, registration: registrations.append(registration) or {
                            "content_sha256": hashlib.sha256(registration.content).hexdigest()})
    monkeypatch.setattr(pitchapi, "_read_api_key", lambda: "pk_live_test_secret_material")
    client = pitchapi.PitchAPIClient(
        ManagedConnection(),
        clock=lambda: next(clock_times), transport=lambda url, headers: (500, url, raw))

    with pytest.raises(pitchapi.PitchAPIError, match="response_contains_credential") as raised:
        client.fetch_league_catalog()

    assert "pk_live_test_secret_material" not in str(raised.value)
    assert registrations == []


def test_http_refusal_archives_receipt_and_exposes_only_fixed_status(monkeypatch):
    registrations = []
    clock_times = iter((datetime(2026, 12, 6, 12, 0, tzinfo=UTC),
                        datetime(2026, 12, 6, 12, 0, 1, tzinfo=UTC)))
    raw = b'{"error":"refused"}'
    monkeypatch.setattr(snapshots, "register_snapshot",
                        lambda connection, registration: registrations.append(registration) or {
                            "content_sha256": hashlib.sha256(registration.content).hexdigest()})
    monkeypatch.setattr(pitchapi, "_read_api_key", lambda: "pk_live_test_secret_material")
    client = pitchapi.PitchAPIClient(
        ManagedConnection(),
        clock=lambda: next(clock_times), transport=lambda url, headers: (401, url, raw))

    with pytest.raises(pitchapi.PitchAPIError) as raised:
        client.fetch_league_catalog()

    assert raised.value.code == "pitchapi_http_refused"
    assert raised.value.http_status == 401
    assert "secret_material" not in str(raised.value)
    assert len(registrations) == 2
    assert registrations[0].content == raw


def test_client_rejects_non_managed_postgres_connection():
    with pytest.raises(pitchapi.PitchAPIError, match="managed_connection_required"):
        pitchapi.PitchAPIClient(object())


def test_credential_reader_requires_private_regular_non_linked_ascii_file(tmp_path):
    key_path = tmp_path / "pitchapi.key"
    key_path.write_text("pk_live_test_secret_material")
    key_path.chmod(0o600)
    assert pitchapi._read_key_file(key_path) == "pk_live_test_secret_material"

    key_path.chmod(0o640)
    with pytest.raises(pitchapi.PitchAPIError, match="credential_permissions_invalid"):
        pitchapi._read_key_file(key_path)

    key_path.chmod(0o600)
    linked_path = tmp_path / "linked.key"
    linked_path.symlink_to(key_path)
    with pytest.raises(pitchapi.PitchAPIError, match="credential_unavailable"):
        pitchapi._read_key_file(linked_path)

    non_ascii_path = tmp_path / "non-ascii.key"
    non_ascii_path.write_bytes(b"pk_live_valid_secret_material\xff")
    non_ascii_path.chmod(0o600)
    with pytest.raises(pitchapi.PitchAPIError, match="credential_invalid"):
        pitchapi._read_key_file(non_ascii_path)
