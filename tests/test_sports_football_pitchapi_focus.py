from copy import deepcopy
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest

from polymarket_alpha_lab.papersim.football_scan import pitchapi, pitchapi_focus as focus
from polymarket_alpha_lab.papersim.football_scan.public_data import utc_iso


NOW = datetime(2026, 12, 6, 10, tzinfo=UTC)
AT = NOW - timedelta(minutes=3)
KICK = NOW + timedelta(minutes=70)
MID, LID = "m_abc123", "l_foo123"


def fixture():
    return {"id": "gamma:ere:10", "registered_source_id": "gamma:ere:10", "revision": 1,
            "fixture_state": "scheduled", "first_seen": AT - timedelta(days=1), "last_seen": AT + timedelta(minutes=1),
            "kickoff": KICK, "info": {"id": "gamma:ere:10", "fixture_source": "pitchapi", "state": "scheduled",
            "league": "ere", "home": "Heerenveen", "away": "Cambuur", "provider_league_id": LID,
            "provider_fixture_id": MID, "provider_home_team_id": "t_foo123", "provider_away_team_id": "t_bar123",
            "kickoff": utc_iso(KICK), "pitchapi_calendar": {"observed_at": utc_iso(AT), "body_sha256": "a" * 64,
                                                          "receipt_sha256": "b" * 64, "fixture_revision": 1}}}


def archive():
    match = {"id": MID, "home_team": {"id": "t_foo123", "name": "Heerenveen"},
             "away_team": {"id": "t_bar123", "name": "Cambuur"},
             "time_utc": utc_iso(KICK), "status": "not_started", "score_home": None, "score_away": None}
    original = SimpleNamespace(payload={"data": {"league": {"id": LID, "name": "Eredivisie"}, "matches": [match]}},
                               body_sha256="a" * 64, receipt_sha256="b" * 64, received_at=AT)
    latest = deepcopy(original)
    latest.received_at = NOW
    catalog = SimpleNamespace(payload={"data": {"leagues": [{"id": LID, "name": "Eredivisie", "country_code": "NED"}]}})
    calls = []

    def read(url, until, after):
        calls.append((url, until))
        if url == pitchapi.league_catalog_url():
            return catalog
        assert url == pitchapi.league_matches_url(LID, "2026/2027")
        assert after == NOW - focus.MODEL_AGE
        return original if until == AT else latest

    return read, calls, original, latest, catalog


def test_market_review_matches_both_sealed_and_latest_calendar_once_for_a_league():
    row = fixture()
    other = deepcopy(row)
    other["id"] = "gamma:ere:11"
    read, calls, *_ = archive()
    result = focus.verified_calendars([row, other], NOW, read)
    assert result.keys() == {row["id"], other["id"]}
    assert result[row["id"]]["source"] == "pitchapi"
    assert result[row["id"]]["body_sha256"] == "a" * 64 and result[row["id"]]["receipt_sha256"] == "b" * 64
    assert result[row["id"]]["fixture_revision"] == 1 and result[row["id"]]["http_received_at"] == utc_iso(AT)
    assert result[row["id"]]["valid_until"] == utc_iso(AT + focus.MODEL_AGE)
    assert result[row["id"]]["snapshot_sha256"] != result[other["id"]]["snapshot_sha256"]
    assert len(calls) == 3


@pytest.mark.parametrize("fault", ["receipt", "digest", "foreign_id", "team", "reschedule", "cancelled", "scores",
                                   "country", "names", "multiple", "revision", "earlier_revision", "stale"])
def test_unchanged_identity_and_raw_receipts_are_required_on_every_price_review(fault):
    row = fixture()
    read, calls, initial, latest, catalog = archive()
    match = latest.payload["data"]["matches"][0]
    if fault == "receipt":
        initial.receipt_sha256 = "c" * 64
    elif fault == "digest":
        initial.body_sha256 = "d" * 64
    elif fault == "foreign_id":
        row["info"]["provider_fixture_id"] = "m_def123"
    elif fault == "team":
        match["away_team"]["id"] = "t_you123"
    elif fault == "reschedule":
        match["time_utc"] = utc_iso(KICK + timedelta(minutes=5))
    elif fault == "cancelled":
        match["status"] = "cancelled"
    elif fault == "scores":
        match.update(score_home=0, score_away=1)
    elif fault == "country":
        catalog.payload["data"]["leagues"][0]["country_code"] = "GER"
    elif fault == "names":
        row["info"]["away"] = "Different"
    elif fault == "multiple":
        latest.payload["data"]["matches"].append(dict(match, id="m_def123"))
    elif fault == "revision":
        row["revision"] += 1
    elif fault == "earlier_revision":
        row["revision"] = row["info"]["pitchapi_calendar"]["fixture_revision"] = 2
        row["first_seen"] = AT + timedelta(seconds=1)
    else:
        row["info"]["pitchapi_calendar"]["observed_at"] = utc_iso(AT - timedelta(hours=1))
    assert not focus.verified_calendars([row], NOW, read)
    if fault in {"revision", "earlier_revision", "stale"}:
        assert not calls
