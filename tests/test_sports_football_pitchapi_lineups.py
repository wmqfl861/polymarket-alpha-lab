from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest

from polymarket_alpha_lab.papersim.football_scan import clubs, pitchapi, pitchapi_lineups as lineups
from polymarket_alpha_lab.papersim.football_scan.public_data import document_digest, utc_iso


KICKOFF = datetime(2026, 12, 6, 11, 15, tzinfo=UTC)
OPEN = KICKOFF - timedelta(minutes=90)
KEY = ("ere", 2026)
MID = "m_abc012"
BINDING = {"fixture_key": "gamma:ere:101", "league": "ere", "kickoff": utc_iso(KICKOFF),
           "provider_fixture_id": MID, "provider_league_id": "l_abc123",
           "provider_home_team_id": "t_home12", "provider_away_team_id": "t_away12"}


def calendar(at):
    return {
        "provider": "pitchapi", "calendar_at": utc_iso(at), "provider_league_id": "l_abc123",
        "calendar_sha256": "1" * 64, "calendar_receipt_sha256": "2" * 64,
        "calendar": {MID: {"state": "scheduled", "kickoff": utc_iso(KICKOFF),
                           "home": "Heerenveen", "away": "Cambuur",
                           "home_id": "t_home12", "away_id": "t_away12"}},
    }


def response(at, *, confirmed=False):
    data = {"match_id": MID}
    for side, prefix, name in (("home", "h", "Heerenveen"), ("away", "a", "Cambuur")):
        data[side + "_team"] = {"id": BINDING[f"provider_{side}_team_id"], "name": name}
        data[side] = {"confirmed": confirmed, "lineup_type": "standard" if confirmed else "predicted",
                      "starters": [{"player_id": f"p_{prefix}{i:05d}", "position_id": 11 if i == 0 else 36}
                                   for i in range(11)]}
    return SimpleNamespace(payload={"data": data}, requested_at=at, received_at=at, body_sha256="3" * 64,
                           receipt_sha256="4" * 64)


def observe(resp, at=OPEN):
    return lineups.observation(resp, BINDING, calendar(at), ("t90", OPEN, KICKOFF - timedelta(minutes=30)), at)


def fixture():
    return {"id": BINDING["fixture_key"], "league": "ere", "kickoff": utc_iso(KICKOFF), "watch": True,
            "state": "scheduled", "home": "Heerenveen", "away": "Cambuur"}


def test_lineup_endpoint_accepts_only_an_exact_source_match_id_and_path():
    pitchapi._validate_url(pitchapi.lineups_url(MID))
    for suffix in ("/extra", "?side=home", "s"):
        with pytest.raises(pitchapi.PitchAPIError):
            pitchapi._validate_url(pitchapi.lineups_url(MID) + suffix)
    with pytest.raises(pitchapi.PitchAPIError, match="pitchapi_match_id_invalid"):
        pitchapi.lineups_url("5795532")


@pytest.mark.parametrize(("home", "away", "state"), [
    (False, False, "predicted"), (True, False, "partial"), (True, True, "confirmed"),
    (None, None, "unpublished"), (True, None, "partial"),
])
def test_report_preserves_each_sides_confirmation_without_inferring_absences_or_keeper(home, away, state):
    resp = response(OPEN)
    for side, confirmed in (("home", home), ("away", away)):
        if confirmed is None:
            resp.payload["data"][side] = None
        else:
            resp.payload["data"][side].update(confirmed=confirmed, lineup_type="standard" if confirmed else "predicted")
    report = observe(resp)
    assert report["status"] == state
    assert report["home"]["confirmed"] is home and report["away"]["confirmed"] is away
    assert report["home"]["starter_count"] == (0 if home is None else 11)
    assert not report["goalkeepers_verified"] and not report["absences_available"]
    assert "starters" not in report["home"] and report["research_only"]


@pytest.mark.parametrize("fault", ["reversed", "wrong_match", "same_player", "id_namespace", "missing_side",
                                   "conflicting_confirmation", "not_boolean", "from_future", "after_window"])
def test_foreign_identity_invalid_or_out_of_window_receipts_cannot_report_a_lineup(fault):
    resp = response(OPEN)
    data = resp.payload["data"]
    if fault == "reversed":
        data["home_team"], data["away_team"] = data["away_team"], data["home_team"]
    elif fault == "wrong_match":
        data["match_id"] = "m_xyz123"
    elif fault == "same_player":
        data["home"]["starters"][0] = data["away"]["starters"][0]
    elif fault == "id_namespace":
        data["home"]["starters"][0]["player_id"] = "109999"
    elif fault == "missing_side":
        del data["away"]
    elif fault == "conflicting_confirmation":
        data["away"]["confirmed"] = True
    elif fault == "not_boolean":
        data["away"]["confirmed"] = "false"
    elif fault == "from_future":
        resp.received_at += timedelta(seconds=1)
    else:
        resp.requested_at = resp.received_at = KICKOFF
    with pytest.raises(pitchapi.PitchAPIError):
        observe(resp)


def test_original_review_windows_read_once_and_reuse_signed_receipts_without_forward_dating():
    calls = []
    at = OPEN - timedelta(seconds=1)
    fix = fixture()

    def get(url):
        calls.append(url)
        return response(at, confirmed=True)

    # The existing T90 receipt was captured before the most recent calendar refresh.
    def read(url, after):
        return response(OPEN) if after == OPEN else None

    def run(previous):
        return lineups.observe_review_windows({KEY: [fix]}, {KEY: calendar(at)}, previous, clubs._match_fixture,
                                              SimpleNamespace(cached=read, fetch=get), lambda: at, {}, pytest.fail)

    saved = run({})
    assert not saved and not calls
    at = OPEN + timedelta(minutes=3)
    saved = run(saved)
    item = fix["pitchapi_lineup_observation"]
    assert (item["status"], item["stage"], item["observed_at"], item["available_at"]) == (
        "predicted", "t90", utc_iso(OPEN), utc_iso(at))
    assert item["sha256"] == document_digest({k: v for k, v in item.items() if k != "sha256"})
    assert not calls and run(saved) == saved
    at = KICKOFF - timedelta(minutes=30)
    saved = run(saved)
    assert fix["pitchapi_lineup_observation"]["status"] == "confirmed"
    assert fix["pitchapi_lineup_observation"]["stage"] == "t30"
    at = KICKOFF - timedelta(minutes=3)
    assert run(saved) == saved and len(calls) == 1
    assert not {"model", "review_context", "confirmed_review_context", "lineup_history"}.intersection(fix)
    fix["kickoff"] = utc_iso(KICKOFF + timedelta(hours=1))
    assert not run(saved) and "pitchapi_lineup_observation" not in fix


def test_official_source_refusal_stops_new_requests_in_this_scan_and_same_window_never_polls():
    first, second = fixture(), dict(fixture(), id="gamma:ere:102")
    state, calls = {}, []

    def get(url):
        calls.append(url)
        raise pitchapi.PitchAPIError("pitchapi_http_refused", 403)

    def pause(error):
        assert error.http_status == 403
        state["status"] = "paused"

    args = ({KEY: [first, second]}, {KEY: calendar(OPEN)})
    transport = SimpleNamespace(cached=lambda *_: None, fetch=get)
    saved = lineups.observe_review_windows(*args, {}, clubs._match_fixture, transport, lambda: OPEN, state, pause)
    assert len(calls) == 1 and first["pitchapi_lineup_observation"]["status"] == "source_error"
    assert "pitchapi_lineup_observation" not in second
    lineups.observe_review_windows(*args, saved, clubs._match_fixture, transport, lambda: OPEN, state, pause)
    assert len(calls) == 1


def test_failed_request_shared_by_duplicate_market_ids_and_one_attempt_persists_across_scan():
    first, second = fixture(), dict(fixture(), id="gamma:ere:102")
    calls = []

    def fail(url):
        calls.append(url)
        raise pitchapi.PitchAPIError("pitchapi_http_error", 404)

    transport = SimpleNamespace(cached=lambda *_: None, fetch=fail)
    args = ({KEY: [first, second]}, {KEY: calendar(OPEN)})
    saved = lineups.observe_review_windows(*args, {}, clubs._match_fixture, transport, lambda: OPEN, {}, lambda _: None)
    assert [i["pitchapi_lineup_observation"]["fixture_key"] for i in (first, second)] == [first["id"], second["id"]]
    assert all(i["pitchapi_lineup_observation"]["status"] == "source_error" for i in (first, second))
    lineups.observe_review_windows(*args, saved, clubs._match_fixture, transport, lambda: OPEN, {}, lambda _: None)
    assert calls == [pitchapi.lineups_url(MID)]


def test_actual_scan_keeps_lineup_evidence_separate_and_only_uses_its_registered_window(monkeypatch):
    from polymarket_alpha_lab.papersim import fotmob
    from polymarket_alpha_lab.papersim.football_scan.calendar_access import CalendarAccess
    from tests.test_sports_football_scan_refusal import MemoryEvents

    monkeypatch.setattr(clubs, "COMPETITIONS", {"ere": clubs.COMPETITIONS["ere"]})
    monkeypatch.setattr(clubs, "PUBLIC_SEEDS", ())
    fix = fixture()
    access = CalendarAccess(MemoryEvents())
    access.record_refusal("ere", 2026, OPEN - timedelta(minutes=2), fotmob.FotMobSourceRefusal("http_refused", 401))
    read = []

    def reread(url, *, after):
        read.append((url, after))
        return response(OPEN)

    client = SimpleNamespace(read_archived=reread, fetch_json=lambda _: pytest.fail("unexpected GET"))
    cache = {"version": 1, "seasons": {"ere:2026": calendar(OPEN), "ere:2025": calendar(OPEN)}}
    for _ in range(2):
        _, cache = clubs.refresh_models([fix], lambda: OPEN, cache, calendar_access=access, pitchapi_client=client)
    assert read == [(pitchapi.lineups_url(MID), OPEN)]
    report = fix["pitchapi_lineup_observation"]
    assert report == cache["pitchapi_lineup_windows"][fix["id"]]
    assert fix["provider_fixture_id"] == report["provider_fixture_id"] == MID
    assert report["status"] == "predicted" and fix["reason_code"] == "team_model_history_incomplete"
    assert not {"model", "review_context", "confirmed_review_context"}.intersection(fix)


def test_cancelled_and_rescheduled_revision_cannot_inherit_a_preceding_lineup():
    def info_with(at):
        report = observe(response(at), at)
        return {**fixture(), **BINDING, "pitchapi_lineup_observation": {**report, "sha256": document_digest(report)}}

    first = info_with(OPEN)
    lineups.bind_revision(first, None, 1, OPEN + timedelta(seconds=1), unchanged=False)
    assert first["pitchapi_lineup_observation"]["fixture_revision"] == 1
    old = {"info": first, "first_seen": OPEN, "last_seen": OPEN + timedelta(minutes=1)}
    reopened = info_with(OPEN)
    lineups.bind_revision(reopened, old, 3, OPEN + timedelta(minutes=3), unchanged=False)
    assert "pitchapi_lineup_observation" not in reopened
    reopened = info_with(OPEN + timedelta(minutes=2))
    lineups.bind_revision(reopened, old, 3, OPEN + timedelta(minutes=3), unchanged=False)
    assert reopened["pitchapi_lineup_observation"]["fixture_revision"] == 3
    updated = {**reopened}
    del updated["pitchapi_lineup_observation"]
    old = {"info": reopened, "first_seen": OPEN + timedelta(minutes=3), "last_seen": OPEN + timedelta(minutes=3)}
    lineups.bind_revision(updated, old, 3, OPEN + timedelta(minutes=6), unchanged=True)
    assert updated["pitchapi_lineup_observation"] == reopened["pitchapi_lineup_observation"]
