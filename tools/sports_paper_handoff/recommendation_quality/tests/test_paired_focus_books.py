"""The two prices of a sent sports highlight must have one retained acquisition."""

from collections import Counter
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from hashlib import sha256
import json
from types import SimpleNamespace

import pytest

import basketball_feed
import basketball_focus
import focus_preference
import football_focus
import paper_book_archive
import sports_focus


NOW = datetime(2026, 12, 5, 3, tzinfo=UTC)
TIP = NOW + timedelta(hours=5)


def market(number=1, tokens=("101", "202")):
    sides = ("home", "away")
    options = tuple(basketball_feed.Selection(side, token, side, side) for token, side in zip(tokens, sides))
    terms = {"feeSchedule": {"takerOnly": True, "rate": .05, "exponent": 1}, "feesEnabled": True,
             "slug": f"synthetic-market-{number}"}
    return basketball_feed.Contract(str(number), f"0x{number:064x}", "match_winner", None, None,
                                    basketball_feed.EXPLICIT_OT, options, "66", "synthetic-event", terms, "f" * 64)


def book(contract, token, bid, ask, when=NOW):
    return {"asset_id": token, "market": contract.condition_id, "timestamp": str(int(when.timestamp() * 1000)),
            "bids": [{"price": str(bid), "size": "8"}], "asks": [{"price": str(ask), "size": "12"}]}


def batch(members, now=NOW):
    raw = json.dumps(members, separators=(",", ":")).encode()
    digest = sha256(raw).hexdigest()
    return {m["asset_id"]: (paper_book_archive.RetainedBook(m, digest, i), now) for i, m in enumerate(members)}, raw


def quote_pair(contract, prices=((.54, .56), (.44, .46))):
    return batch([book(contract, side.token_id, *levels) for side, levels in zip(contract.options, prices)])


def basketball_candidate(contract, books, league="cbb", home_probability=.66):
    info = {"league": league, "id": "synthetic-event", "home": "Home Team", "away": "Away Team"}
    row = {"id": info["id"], "revision": 1, "info": info, "kickoff": TIP, "home_probability": home_probability,
           "official_id": "345", "model_observed_at": NOW - timedelta(hours=1)}
    pair = None
    if league == "nba":
        versions = (basketball_focus.models.NBA_VERSION, basketball_focus.models.NBA_RATINGS_VERSION)
        pair = [{"model_version": version, "observed_at": NOW.isoformat(), "distributions": [],
                 "moneyline": [home_probability] * 6} for version in versions]
    return basketball_focus._evaluate(row, pair, contract, books, NOW)


@pytest.mark.parametrize(("league", "home", "prices", "side", "expected_p"), [
    ("cbb", .66, ((.54, .56), (.44, .46)), "home", .55),
    ("cwbb", .34, ((.44, .46), (.54, .56)), "away", .55),
    ("nba", .66, ((.54, .56), (.44, .46)), "home", .55),
    ("nba", .34, ((.44, .46), (.54, .56)), "away", .55),
])
def test_basketball_pick_keeps_its_selected_side_probability_and_replayable_pair(league, home, prices, side, expected_p):
    contract = market()
    books, wire = quote_pair(contract, prices)
    candidate = basketball_candidate(contract, books, league, home)
    assert sports_focus.pick([candidate], NOW, TIP, set()) == [candidate]
    assert candidate["condition_side"] == side
    assert candidate["market_probability_basis"] == "same_batch_midpoint"
    assert candidate["market_probability"] == pytest.approx(expected_p)
    assert candidate["probability"] == pytest.approx(.66)
    assert candidate["book_response_sha256"] == sha256(wire).hexdigest()
    raw = json.loads(wire)
    assert raw[candidate["book_response_index"]]["asset_id"] == candidate["token_id"]
    assert raw[candidate["opposite_book_response_index"]]["asset_id"] == candidate["opposite_book_token_id"]
    assert candidate["opposite_book_token_id"] != candidate["token_id"]
    assert {b["asset_id"] for b in raw if b["market"] == candidate["condition_id"]} == {"101", "202"}


@pytest.mark.parametrize("fault", ["different_batch", "single_response", "same_index", "different_acquisition",
                                   "unretained", "changed_condition", "changed_token", "missing_side", "stale",
                                   "inverted_bids", "inverted_asks"])
def test_missing_inconsistent_or_separately_acquired_sides_cannot_produce_a_highlight(fault):
    contract = market()
    prices = ((.54, .56), (.44, .46))
    if fault == "inverted_bids":
        prices = ((.54, .56), (.48, .50))
    elif fault == "inverted_asks":
        prices = ((.52, .54), (.40, .42))
    books, _ = quote_pair(contract, prices)
    other, received = books["202"]
    if fault == "different_batch":
        distinct, _ = batch([dict(other)])
        other, received = distinct["202"]
    elif fault == "single_response":
        digest = sha256(json.dumps(dict(other)).encode()).hexdigest()
        other = paper_book_archive.RetainedBook(dict(other), digest, -1)
    elif fault == "same_index":
        other.response_reference["book_response_index"] = 0
    elif fault == "different_acquisition":
        received -= timedelta(microseconds=1)
    elif fault == "unretained":
        other = dict(other)
    elif fault == "changed_condition":
        other["market"] = "0x" + "a" * 64
    elif fault == "changed_token":
        other["asset_id"] = "101"
    elif fault == "stale":
        other["timestamp"] = str(int((NOW - timedelta(minutes=6)).timestamp() * 1000))
    books["202"] = other, received
    if fault == "missing_side":
        del books["202"]
    assert basketball_candidate(contract, books) is None
    assert football_focus._paired_books(contract, books, NOW, TIP) is None


@pytest.mark.parametrize("token_limit", [60, 65])
def test_complete_conditions_stay_together_at_request_boundaries(monkeypatch, token_limit):
    contracts = [market(i, (str(i), str(1000 + i))) for i in range(1, 67)]
    response = {o.token_id: book(m, o.token_id, .48, .51) for m in contracts for o in m.options}
    attempts = []

    def fetch(tokens, clock, deadline):
        attempts.append(tuple(tokens))
        # A partially returned condition is not completed using a different request.
        found, _ = batch([response[token] for token in tokens if token != "1020"], clock())
        return found

    monkeypatch.setattr(focus_preference.feed, "_book_batch", fetch)
    result = focus_preference.read_paired_books([*contracts, contracts[-1]], lambda: NOW, float("inf"), token_limit)
    assert len(result) == len(contracts) - 1
    assert contracts[19].condition_id not in result
    assert len(attempts) == 3 and max(map(len, attempts)) <= token_limit
    for m in contracts:
        tokens = {o.token_id for o in m.options}
        assert sum(bool(tokens.intersection(chunk)) for chunk in attempts) == 1
        assert any(tokens <= set(chunk) for chunk in attempts)
        if m.condition_id in result:
            assert focus_preference.retained_pair(m, result[m.condition_id])


def test_football_selected_side_midpoint_matches_the_original_pair():
    contract = market()
    books, wire = quote_pair(contract)
    pair = football_focus._paired_books(contract, books, NOW, TIP)
    assert pair
    info = {"league": "epl", "home": "Home Team", "away": "Away Team", "fixture_id": "55",
            "fotmob_league_id": "47", "fotmob_home_id": "12", "fotmob_away_id": "34"}
    fixture = football_focus.Fixture({"id": "sample-football", "info": info, "kickoff": TIP,
                                     "last_seen": NOW, "revision": 1}, (), {})
    projection = ({"observed_at": NOW.isoformat(), "sha256": "a" * 64},)
    context = {"source": "public-lineup", "lineup_type": "predicted", "sha256": "b" * 64, "observed_at": NOW.isoformat()}
    quote = {"model_median": .66, "qs_variants": [.65] * 10}
    gate = SimpleNamespace(worst_variant_edge=.10, exec_edge=.10, variant_spread=.01, exec_edge_haircut=.09,
                           entry_price=.46)
    item = football_focus._candidate(fixture, contract, contract.options[1], projection,
                                     (gate, quote, .05, .012), pair, context, "ok", {}, NOW)
    assert item["token_id"] == "202" and item["price"] == .46
    assert item["market_probability_basis"] == "same_batch_midpoint"
    assert item["market_probability"] == pytest.approx(.45)
    assert item["book_response_sha256"] == sha256(wire).hexdigest()
    assert json.loads(wire)[item["book_response_index"]]["asset_id"] == "202"
    assert json.loads(wire)[item["opposite_book_response_index"]]["asset_id"] == item["opposite_book_token_id"] == "101"


def test_inconsistent_contract_token_sets_are_never_requested(monkeypatch):
    good = market(1)
    reversed_good = replace(good, options=tuple(reversed(good.options)))
    conflicting = market(2, ("303", "404"))
    changed = market(2, ("303", "505"))
    original = market(3, ("606", "707"))
    incomplete = replace(original, options=original.options[:1])
    single = market(4, ("808", "808"))
    attempts = []

    def fetch(tokens, clock, deadline):
        attempts.append(set(tokens))
        return quote_pair(good)[0]

    monkeypatch.setattr(focus_preference.feed, "_book_batch", fetch)
    result = focus_preference.read_paired_books(
        [reversed_good, good, conflicting, changed, incomplete, original, single], lambda: NOW, float("inf"), 60)
    assert attempts == [{"101", "202"}] and set(result) == {good.condition_id}


@pytest.mark.parametrize("missing_opposite", [True, False])
def test_basketball_candidates_requires_a_complete_batch_through_direct_verification(monkeypatch, missing_opposite):
    from tools.sports_paper_handoff.tests.test_basketball_prices import _market_fixture

    info, raw = _market_fixture(TIP, "nba")
    market = basketball_feed._contract(info, raw, info["root_event_id"], info["base_slug"])
    home, away = [next(o.token_id for o in market.options if o.side == side) for side in ("home", "away")]
    observed, _ = batch([book(market, home, .54, .56), book(market, away, .44, .46)])
    if missing_opposite:
        del observed[away]
    versions = (basketball_focus.models.NBA_VERSION, basketball_focus.models.NBA_RATINGS_VERSION)
    pair = [{"model_version": version, "observed_at": NOW.isoformat(), "distributions": [], "moneyline": [.66] * 6}
            for version in versions]
    row = {"id": info["id"], "info": info, "revision": 1, "kickoff": TIP}
    monkeypatch.setattr(basketball_focus, "_fixtures", lambda *_: [row])
    monkeypatch.setattr(basketball_focus, "_nba_fixture", lambda *_: (pair, None))
    monkeypatch.setattr(basketball_focus, "_nba_markets", lambda *_: (market,))
    monkeypatch.setattr(basketball_feed, "_market_direct", lambda *_: (raw, NOW))
    monkeypatch.setattr(focus_preference.feed, "_public", lambda *_: ([raw for raw, _ in observed.values()], NOW))
    monkeypatch.setattr(focus_preference.feed, "_book_single", lambda *args: pytest.fail("unexpected additional acquisition"))
    diagnostics = {}
    actual = basketball_focus.candidates(None, NOW, TIP, book_diagnostics=diagnostics)
    if missing_opposite:
        assert actual == []
        assert diagnostics["incomplete_batches"][0]["errors"] == ["missing_book_members"]
    else:
        assert diagnostics["incomplete_batches"] == []
        assert len(actual) == 1 and actual[0]["token_id"] == home
        assert actual[0]["market_probability"] == pytest.approx(.55)
        assert sports_focus.pick(actual, NOW, TIP, set()) == actual


@pytest.mark.parametrize("missing_opposite", [True, False])
def test_football_scan_reaches_price_gates_ranking_and_revision_recheck_from_the_same_batch(monkeypatch, missing_opposite):
    feed = football_focus.feed
    options = (feed.Selection("主队胜", "Yes", "101", "home", .56), feed.Selection("主队不胜", "No", "202", "home_no", .46))
    raw = {"slug": "synthetic-market", "feesEnabled": True, "feeSchedule": {"rate": .05, "exponent": 1, "takerOnly": True}}
    market = feed.Market("synthetic-event", raw, "61", "0x" + "4" * 64, "match_winner", None, None, options)
    observed, _ = quote_pair(market)
    if missing_opposite:
        del observed["202"]
    info = {"league": "epl", "home": "Home Team", "away": "Away Team", "fixture_id": "43",
            "fotmob_league_id": "47", "fotmob_home_id": "12", "fotmob_away_id": "34"}
    row = {"id": "synthetic-event", "revision": 1, "info": info, "kickoff": TIP, "last_seen": NOW,
           "fixture_state": "scheduled", "missing_scans": 0, "entered": False}
    model = {"observed_at": NOW.isoformat(), "sha256": "a" * 64}
    def forecast(_market, option):
        probability = .72 if option.side == "home" else .28
        return {"model_median": probability, "qs_variants": [probability] * 10}

    projection = SimpleNamespace(projection=(model, (), (1.65, 1.2)), market_quote=forecast)
    report = {"fixture_key": row["id"], "status": "scheduled"}
    fixture = football_focus.Fixture(row, (projection,), report)
    scopes = {football_focus._scope(fixture, market, football_focus._version(projection))}
    context = {"source": "synthetic-lineup", "lineup_type": "predicted", "sha256": "b" * 64, "observed_at": NOW.isoformat()}
    monkeypatch.setattr(football_focus.admission, "active_scopes", lambda _: scopes)
    monkeypatch.setattr(football_focus, "_inventory", lambda *_: ([fixture], [report], Counter(scheduled=1, fresh_model=1)))
    monkeypatch.setattr(football_focus, "_read_current", lambda *_: {row["id"]: row})
    monkeypatch.setattr(feed, "_paper_projections", lambda *_: [projection])
    monkeypatch.setattr(football_focus.forward, "_markets", lambda *_: ([market], True))
    monkeypatch.setattr(feed, "_public", lambda *_: ([raw for raw, _ in observed.values()], NOW))
    monkeypatch.setattr(feed, "_book_single", lambda *args: pytest.fail("unexpected additional acquisition"))
    monkeypatch.setattr(feed, "_verify_live_contract", lambda *_: raw)
    monkeypatch.setattr(football_focus.players, "read_match", lambda *_: (None, None))
    monkeypatch.setattr(football_focus, "_fixture_lineup", lambda *_: (context, "verified"))
    monkeypatch.setattr(football_focus.players, "prepare", lambda *_: {})
    monkeypatch.setattr(football_focus.players, "review", lambda *_: {})
    actual = football_focus.scan(None, NOW, TIP)
    if missing_opposite:
        assert actual["paired_contracts"] == 0 and actual["candidates"] == []
        assert report["status"] == "paired_book_unavailable"
        assert actual["book_diagnostics"]["incomplete_batches"][0]["errors"] == ["missing_book_members"]
    else:
        assert actual["paired_contracts"] == 1 and report["status"] == "focus_candidate"
        assert actual["book_diagnostics"]["incomplete_batches"] == []
        selected, = actual["candidates"]
        assert selected["token_id"] == "101" and selected["market_probability"] == pytest.approx(.55)
        assert sports_focus.pick([selected], NOW, TIP, set()) == [selected]
