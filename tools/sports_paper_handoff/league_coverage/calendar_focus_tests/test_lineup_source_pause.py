"""Exercise the same source permission check used by formal review and the lineup worker."""
from contextlib import nullcontext
from datetime import UTC, datetime, timedelta
import time
from unittest.mock import MagicMock, Mock

import pytest

import football_daily as daily
import football_feed as feed
import football_store
from polymarket_alpha_lab.papersim import source_pauses
from polymarket_alpha_lab.papersim.football_scan import database


NOW = datetime(2026, 12, 6, tzinfo=UTC)
FIXTURE = {"fixture_id": "51", "league": "epl", "fotmob_league_id": "47", "fotmob_home_id": "2",
           "fotmob_away_id": "3", "kickoff": (NOW + timedelta(hours=1)).isoformat()}


class Events(dict):
    latest = dict.get
    save = dict.setdefault


@pytest.fixture
def sources(monkeypatch):
    events, evidence = Events(), Events()
    connection = MagicMock()
    connection.transaction.side_effect = nullcontext
    monkeypatch.setattr(football_store, "connect", lambda: nullcontext(connection))
    monkeypatch.setattr(database, "CalendarEvents", lambda _: events)
    monkeypatch.setattr(source_pauses, "CacheEvents", lambda _: evidence)
    monkeypatch.setattr(database, "lock_scan", lambda _: True)
    return events, evidence


@pytest.mark.parametrize("scope", ["calendar", "football_evidence", "unavailable"])
def test_formal_review_and_confirmed_lineup_worker_stop_before_transport(monkeypatch, sources, scope):
    events, evidence = sources
    if scope == "calendar":
        events["calendar-source/fotmob/paused"] = {"category": "http_refused", "http_status": 401}
    elif scope == "football_evidence":
        evidence[source_pauses.EVIDENCE_PAUSE] = {"category": "http_refused", "http_status": 429}
    else:
        monkeypatch.setattr(football_store, "connect", Mock(side_effect=OSError("database inaccessible")))
    request = Mock(side_effect=AssertionError("denied source requested"))
    monkeypatch.setattr(feed.fotmob, "fetch_match_details", request)
    expected = "source_state_unavailable" if scope == "unavailable" else "lineup_source_paused"
    assert feed._fotmob_evidence(FIXTURE, lambda: NOW, time.monotonic() + 2) == (expected, None, None)
    result = feed.collect_confirmed_baselines([{"info": FIXTURE, "kickoff": NOW + timedelta(hours=1)}], NOW)
    assert result == [(expected, None)]
    assert expected in feed._WATCH_REASONS and expected in daily.EVIDENCE_GAPS and expected in daily.PRICE_RECHECKS
    request.assert_not_called()


def test_active_source_preserves_detail_request_and_persists_new_refusal(monkeypatch, sources):
    body = {"test": "ordinary response"}
    request = Mock(side_effect=[body, feed.fotmob.FotMobSourceRefusal("http_refused", 403)])
    monkeypatch.setattr(feed.fotmob, "fetch_match_details", request)
    def details():
        return feed._guarded_fotmob_details(FIXTURE, FIXTURE["fixture_id"], lambda: NOW, time.monotonic() + 2)
    assert details() == ("verified", body)
    assert details() == ("lineup_source_paused", None)
    assert sources[0]["calendar-source/fotmob/paused"]["http_status"] == 403
    assert details() == ("lineup_source_paused", None)
    assert request.call_count == 2
