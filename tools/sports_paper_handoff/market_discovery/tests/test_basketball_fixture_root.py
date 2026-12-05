"""Replay registered basketball event shapes through the installed or staged sports reader."""

from copy import deepcopy
from datetime import UTC, datetime, timedelta

import pytest

import basketball_feed as basketball
import basketball_focus as focus
from polymarket_alpha_lab.papersim import sports_fixture_events
from polymarket_alpha_lab.papersim.basketball_scan import league_feed
from polymarket_alpha_lab.papersim.sports_settlement import basketball as application_basketball


TIP = datetime(2026, 12, 5, tzinfo=UTC)
NOW = TIP - timedelta(minutes=30)
BASE = "nba-phi-atl-2026-12-05"
ROOT = {"id": "101", "slug": BASE}
MORE = {"id": "102", "slug": BASE + "-more-markets"}
MARGIN = {"id": "103", "slug": BASE + "-exact-margin"}
TEAMS = [{"id": "11", "name": "Hawks", "ordering": "home"},
         {"id": "12", "name": "76ers", "ordering": "away"}]


def fixture(*refs, root=None):
    info = {"sport": "basketball", "league": "nba", "state": "scheduled", "base_slug": BASE,
            "game_id": "201", "kickoff": TIP.isoformat(), "home": "Hawks", "home_id": "11",
            "away": "76ers", "away_id": "12", "events": [dict(ref) for ref in refs]}
    if root is not None:
        info["root_event_id"] = root
    return info


def total(market_id, line, *, overtime=False):
    points = int(line) + 1
    description = (f'This market will resolve to "Over" if the Hawks and 76ers combine to score '
                   f'{points} or more points in this game.\nIf the combined total is less than '
                   f'{points}, this market will resolve to "Under".')
    if overtime:
        description += "\nThe final score includes any overtime periods."
    return {"id": str(market_id), "conditionId": f"0x{market_id:064x}", "sportsMarketType": "totals",
            "slug": f"{BASE}-total-{line:g}".replace(".", "pt"), "question": f"76ers vs. Hawks: O/U {line:g}",
            "line": line, "gameStartTime": TIP.isoformat(), "description": description,
            "resolutionSource": "https://www.nba.com/", "outcomes": ["Over", "Under"],
            "clobTokenIds": [str(2 * market_id), str(2 * market_id + 1)],
            "active": True, "closed": False, "acceptingOrders": True, "enableOrderBook": True}


def event(ref, *markets):
    return {**ref, "gameId": "201", "startTime": TIP.isoformat(), "teams": deepcopy(TEAMS),
            "active": True, "closed": False, "markets": list(markets)}


@pytest.fixture
def archived_events(monkeypatch):
    responses = {}

    def fetch(url, deadline, clock):
        path = basketball.GAMMA + "/events/"
        assert url.startswith(path)
        return responses[url.removeprefix(path)], clock()

    monkeypatch.setattr(basketball, "_get_safe", fetch)
    return responses


def discover(info):
    return basketball._fixture_markets(info, lambda: NOW, float("inf"))


def test_root_saved_separately_from_exact_margin_preserves_contract_overtime_rules(archived_events):
    info = fixture(MARGIN, root=ROOT["id"])
    saved = deepcopy(info)
    archived_events[ROOT["id"]] = event(ROOT, total(501, 216.5), total(502, 217.5, overtime=True))
    state, revised, contracts, partial = discover(info)
    assert (state, revised, partial) == ("scheduled", None, False)
    assert {m.id: (m.event_id, m.scope) for m in contracts} == {
        "501": (ROOT["id"], basketball.AMBIGUOUS_OT), "502": (ROOT["id"], basketball.EXPLICIT_OT)}
    row = {"info": info, "kickoff": TIP}
    shortlisted = focus._nba_markets(row, [{"expected_total": 216.5}], lambda: NOW, float("inf"))
    assert [m.id for m in shortlisted] == ["502"]
    assert info == saved


@pytest.mark.parametrize("registered_root", [None, ROOT["id"]])
def test_old_explicit_root_and_extra_markets_still_supply_distinct_contracts(archived_events, registered_root):
    info = fixture(ROOT, MORE, root=registered_root)
    archived_events[ROOT["id"]] = event(ROOT, total(501, 216.5))
    archived_events[MORE["id"]] = event(MORE, total(502, 217.5))
    state, revised, contracts, partial = discover(info)
    assert (state, revised, partial) == ("scheduled", None, False)
    assert {(m.id, m.event_id) for m in contracts} == {("501", ROOT["id"]), ("502", MORE["id"])}


def test_root_controls_status_even_when_extra_market_is_listed_first(archived_events):
    info = fixture(MORE, ROOT, root=ROOT["id"])
    archived_events[ROOT["id"]] = event(ROOT) | {"cancelled": True}
    archived_events[MORE["id"]] = event(MORE, total(502, 217.5))
    state, _, contracts, _ = discover(info)
    assert state == "cancelled"
    assert not contracts


@pytest.mark.parametrize("invalid_root", ["missing", "wrong_game", "wrong_teams", "changed_kickoff"])
def test_unverified_or_moved_root_cannot_be_replaced_by_live_extra_market(archived_events, invalid_root):
    info = fixture(MORE, root=ROOT["id"])
    root_event = event(ROOT, total(501, 216.5))
    if invalid_root == "missing":
        root_event = None
    elif invalid_root == "wrong_game":
        root_event["gameId"] = "202"
    elif invalid_root == "wrong_teams":
        root_event["teams"][0]["id"] = "13"
    else:
        root_event["startTime"] = (TIP + timedelta(hours=1)).isoformat()
    archived_events[ROOT["id"]] = root_event
    archived_events[MORE["id"]] = event(MORE, total(502, 217.5))
    state, _, contracts, _ = discover(info)
    assert state != "scheduled"
    assert not contracts


@pytest.mark.parametrize("conflict", [{"id": "104", "slug": BASE}, {"id": ROOT["id"], "slug": MORE["slug"]}])
def test_explicit_id_or_slug_conflict_rejects_the_registered_family(archived_events, conflict):
    info = fixture(conflict, root=ROOT["id"])
    archived_events[ROOT["id"]] = event(ROOT, total(501, 216.5))
    archived_events[conflict["id"]] = event(conflict, total(502, 217.5))
    state, _, contracts, _ = discover(info)
    assert state != "scheduled"
    assert not contracts


def test_application_and_field_reader_recognize_the_same_registered_market_family(monkeypatch, archived_events):
    info = fixture(MARGIN, MORE, root=ROOT["id"])
    archived_events[ROOT["id"]] = event(ROOT, total(501, 216.5))
    archived_events[MORE["id"]] = event(MORE, total(502, 217.5, overtime=True))
    monkeypatch.setattr(application_basketball, "_get_safe", basketball._get_safe)
    assert sports_fixture_events.basketball_market_references(info) == basketball.basketball_market_references(info)
    output = []
    for reader in (application_basketball, basketball):
        state, rescheduled, contracts, partial = reader._fixture_markets(info, lambda: NOW, float("inf"))
        output.append((state, rescheduled, [m.document() for m in contracts], partial))
    assert output[0] == output[1]
    assert len(output[0][2]) == 2


def test_field_reader_uses_the_bound_application_for_retained_total_proofs(monkeypatch):
    def verify(pending, clock, deadline):
        assert pending == ["current model and contract"] and clock() == NOW and deadline == 100
        return 1

    monkeypatch.setattr(league_feed, "_verify_nba_totals", verify)
    assert basketball._verify_nba_totals(["current model and contract"], lambda: NOW, 100) == 1
    monkeypatch.delattr(league_feed, "_verify_nba_totals")
    assert basketball._verify_nba_totals(["current model and contract"], lambda: NOW, 100) == 0
