"""An official basketball fixture can be visible without a matched platform market."""
from contextlib import nullcontext
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest

from polymarket_alpha_lab.papersim import fixture_predictions
from polymarket_alpha_lab.papersim.basketball_scan import official_schedule_report as schedule
from polymarket_alpha_lab.papersim.basketball_study.public_data import document_digest, utc_iso


NOW = datetime(2026, 12, 6, 10, tzinfo=UTC)
END = NOW + timedelta(days=1)
TIP = NOW + timedelta(hours=2)
VTB_URL = "https://api.vtb-league.com/v2/leagues/vtb/seasons/2027/matches?limit=1000"


def _game(**fields):
    return {
        "id": "123", "season_year": 2026, "provider": "vtb", "state": "scheduled", "kickoff": utc_iso(TIP),
        "home_id": "697", "home_code": "697", "home_names": ["UNICS", "УНИКС"],
        "away_id": "2650", "away_code": "2650", "away_names": ["Lokomotiv Kuban", "Локомотив-Кубань"],
    } | fields


def _board(*games, observed=NOW, url=VTB_URL):
    return {"url": url, "observed_at": utc_iso(observed), "fixtures": list(games)}


def _market(official):
    return {"kickoff": TIP, "info": {"league": "bkvtb", "sport": "basketball", "home": "UNICS",
                                    "away": "Lokomotiv Kuban", "basketball_official": official}}


def test_calendar_rows_report_receipt_clocks_and_digests_and_leave_decision_totals_untouched(monkeypatch):
    game = _game()
    boards = {"bkvtb": _board(game, observed=NOW - timedelta(hours=1))}

    class Connection:
        info = SimpleNamespace(transaction_status=SimpleNamespace(name="INTRANS"))

        def transaction(self):
            return nullcontext()

        def execute(self, query, params=None):
            if "source_cache" in query:
                return SimpleNamespace(fetchone=lambda: {"boards": boards})
            assert "SELECT kickoff, info" in query
            assert params[1:] == (NOW, END, NOW)
            return []

    monkeypatch.setattr(fixture_predictions, "_evaluate", lambda *args, **kwargs: [])
    report = fixture_predictions.report(Connection(), NOW)
    assert report["fixtures"] == []
    assert report["stats"]["fixtures"] == report["stats"]["with_decision"] == 0
    calendar = report["basketball_official_calendar"]
    assert (calendar["count"], calendar["by_league"]) == (1, {"bkvtb": 1})
    row, = calendar["fixtures"]
    assert (row["home"], row["away"]) == ("UNICS", "Lokomotiv Kuban")
    assert row["status"] == "official_calendar_seen_market_unverified"
    assert row["reason"] == "no_verified_match_in_local_platform_fixtures"
    assert row["normalized_fixture_sha256"] == document_digest(game)
    assert row["calendar"] == {"provider": "vtb", "source_url": VTB_URL, "observed_at": utc_iso(NOW - timedelta(hours=1)),
                               "age_seconds": 3600, "freshness": "last_observation_requires_recheck"}
    bbl_game = _game(provider="easycredit-bbl", home_code="Syntainics MBC", home_names=["MBC", "Syntainics MBC"])
    bbl = _board(bbl_game, url="https://www.easycredit-bbl.de/") | {"source_sha256": "a" * 64}
    row, = schedule.observations({"bkbbl": bbl}, {}, NOW, END)["fixtures"]
    assert (row["home"], row["calendar"]["freshness"]) == ("Syntainics MBC", "within_scan_refresh_interval")
    assert row["calendar"]["source_sha256"] == "a" * 64


@pytest.mark.parametrize("changes,copies,reason", [
    ({}, 1, None),
    ({}, 2, "platform_identity_needs_verification"),
    ({"home_id": "other"}, 1, "platform_identity_needs_verification"),
    ({"id": "other"}, 1, "platform_identity_needs_verification"),
    ({"schedule_source": "unregistered"}, 1, "platform_identity_needs_verification"),
    ({"schedule_observed_at": utc_iso(NOW + timedelta(seconds=1))}, 1, "platform_identity_needs_verification"),
])
def test_only_one_verified_platform_identity_excludes_a_calendar_row(changes, copies, reason):
    game = _game()
    official = game | {"schedule_source": VTB_URL, "schedule_observed_at": utc_iso(NOW)} | changes
    observed = schedule.observations({"bkvtb": _board(game)}, {"bkvtb": [_market(official)] * copies}, NOW, END)
    if reason is None:
        assert observed["count"] == 0
    else:
        row, = observed["fixtures"]
        assert row["reason"] == reason
        assert "fixture_id" not in row and "market_id" not in row


def test_invalid_postponed_future_receipts_and_nonregistered_boards_are_excluded():
    boards = {
        "unknown": _board(_game()),
        "bkbbl": _board(_game(), url="unregistered"),
        "euroleague": _board(_game(), observed=NOW + timedelta(seconds=1)),
        "bkvtb": _board(
            _game(), _game(), _game(id="2", state="postponed"), _game(id="3", kickoff=utc_iso(END)),
            _game(id="4", provider="other"), _game(id="5", away_id="697"), _game(id="6", season_year=2025),
        ),
    }
    seen = schedule.observations(boards, {}, NOW, END)
    assert seen["fixtures"] == []
    assert set(seen["calendars"]) == {"bkvtb"}
    assert schedule.read(None, NOW, 0)["fixtures"] == []
