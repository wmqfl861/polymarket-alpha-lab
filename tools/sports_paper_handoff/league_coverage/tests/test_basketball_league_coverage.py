from datetime import timedelta
import json
import tarfile
from types import SimpleNamespace

import pytest

import basketball_focus as focus
import sports_focus
from polymarket_alpha_lab.papersim.basketball_scan import models as registered
from polymarket_alpha_lab.papersim.basketball_study.models import ARCHIVE
from tools.sports_paper_handoff.recommendation_quality.tests.test_paired_focus_books import NOW, TIP, batch, book
from tools.sports_paper_handoff.tests.test_basketball_prices import _market_fixture


def fixture(league, probabilities=(.67, .68)):
    info, raw = _market_fixture(TIP, league)
    raw["resolutionSource"] = "https://" + sorted(focus.basketball._RESOLUTION_HOSTS[league])[0] + "/"
    official = {"id": "3059", "home_id": "51", "away_id": "19", "provider": "known-official",
                "kickoff": info["kickoff"], "neutral": False, "state": "scheduled"}
    model = {"fixture_key": info["id"], "kickoff": info["kickoff"],
             "observed_at": NOW.isoformat(), "model_version": focus.models.EURO_VERSION,
             "official_identity": [official[k] for k in ("provider", "id", "home_id", "away_id", "kickoff")],
             "variant_names": ["baseline", "registered-candidate"], "moneyline": list(probabilities),
             "distributions": [[3.0, 10.0, 163.0, 13.0], [3.3, 10.0, 164.0, 13.1]]}
    model["sha256"] = focus.feed.document_digest(model)
    info.update(model=model, basketball_official=official)
    return {"id": info["id"], "info": info, "revision": 3, "kickoff": TIP}, raw


def prove_official(monkeypatch, row):
    saved = row["info"]["basketball_official"]
    official = saved | {"schedule_source": "https://example.org/basketball/3059",
                                                     "schedule_observed_at": NOW.isoformat(),
                                                     "venue_field": "isNeutralVenue", "venue_field_value": saved["neutral"],
                                                     "home_names": [row["info"]["home"]], "away_names": [row["info"]["away"]],
                                                     "venue_record_sha256": "a" * 64}
    row["euro_replay_inputs"] = {"model_at": NOW.isoformat(), "cache": {}}
    monkeypatch.setattr(focus, "_euro_current", lambda *args: official)
    monkeypatch.setattr(registered, "forecast", lambda *args: row["info"]["model"])
    return official


@pytest.mark.parametrize("league", sorted(set(focus.models.EURO_LEAGUES) & focus.basketball.INDEPENDENT_LEAGUES))
def test_each_registered_european_model_with_exact_proof_reaches_the_normal_zero_stake_shortlist(monkeypatch, league):
    row, raw = fixture(league)
    evidence = prove_official(monkeypatch, row)
    market = focus.basketball._contract(row["info"], raw, row["info"]["root_event_id"], row["info"]["base_slug"])
    assert market is not None
    home, away = [next(o.token_id for o in market.options if o.side == side) for side in ("home", "away")]
    books, _ = batch([book(market, home, .54, .56), book(market, away, .44, .46)])
    monkeypatch.setattr(focus, "_fixtures", lambda *args: [row])
    monkeypatch.setattr(focus.basketball, "_fixture_markets", lambda *args: ("scheduled", None, [market], False))
    monkeypatch.setattr(focus.basketball, "_market_direct", lambda *args: (raw, NOW))
    monkeypatch.setattr(focus.focus_preference.feed, "_public", lambda *args: ([raw for raw, _ in books.values()], NOW))
    monkeypatch.setattr(focus.focus_preference.feed, "_book_single", lambda *a: pytest.fail("unregistered extra acquisition"))
    picked = focus.candidates(None, NOW, TIP, book_diagnostics={})
    assert len(picked) == 1 and sports_focus.pick(picked, NOW, TIP, set()) == picked
    result = picked[0]
    assert result["fixture_key"] == row["id"] and result["condition_side"] == "home"
    assert result["token_id"] == home and result["opposite_book_token_id"] == away
    assert result["model_version"] == focus.models.EURO_VERSION
    assert result["probability"] == .68 and result["conservative_probability"] == .67
    assert len(result["model_probabilities"]) == 2 and result["official_source"] == evidence["schedule_source"]
    assert result["amount_cny"] == 0 and result["research_only"] is True
    assert result["price"] == .56 and result["market_probability"] == pytest.approx(.55)
    assert result["venue_proof"]["venue_replay_sha256"] == row["info"]["model"]["sha256"]


@pytest.mark.parametrize("issue", ["stale_model", "wrong_game_id", "post_tip", "unmatched_provider", "changed_venue"])
def test_europe_fails_closed_when_fixture_or_forecast_cannot_be_proved(monkeypatch, issue):
    row, _ = fixture("bkbbl")
    evidence = prove_official(monkeypatch, row)
    if issue == "stale_model":
        model = row["info"]["model"]
        model["observed_at"] = (NOW - timedelta(hours=4)).isoformat()
        model["sha256"] = focus.feed.document_digest({k: v for k, v in model.items() if k != "sha256"})
    elif issue == "wrong_game_id":
        evidence["home_id"] = "99999"
    elif issue == "post_tip":
        evidence["kickoff"] = (TIP + timedelta(minutes=5)).isoformat()
    elif issue == "changed_venue":
        evidence["neutral"] = True
    else:
        monkeypatch.setattr(focus, "_euro_current", lambda *args: None)
    assert focus._euro_fixture(row, lambda: NOW, float("inf")) is None


def test_european_registered_model_accepts_the_same_confirmed_neutral_venue(monkeypatch):
    row, _ = fixture("euroleague")
    row["info"]["basketball_official"]["neutral"] = True
    prove_official(monkeypatch, row)
    pair, official = focus._euro_fixture(row, lambda: NOW, float("inf"))
    assert pair == (row["info"]["model"],) and official["neutral"] is True


@pytest.fixture(scope="module")
def sealed_eurocup_game():
    with tarfile.open(ARCHIVE / "europe-basketball/frozen_inputs.tar.gz") as archive:
        games = json.load(archive.extractfile("U2026.json"))["data"]
    return next(game for game in games if game["identifier"] == "U2026_144")


@pytest.mark.parametrize("change, expected", [
    ("original", None), ("matching_neutral", None), ("missing_venue", "official_venue_unverified"),
    ("venue_string", "official_venue_unverified"), ("venue_changed", "europe_model_venue_replay_mismatch"),
    ("different_batch", "europe_model_input_batch_unavailable"),
    ("changed_probability", "europe_model_venue_replay_mismatch"), ("swapped", "official_fixture_unverified"),
    ("missed_deadline", "europe_model_verification_timed_out")])
def test_original_eurocup_record_and_full_production_model_venue_replay(monkeypatch, sealed_eurocup_game, change, expected):
    raw = sealed_eurocup_game.copy()
    if change == "matching_neutral":
        raw["isNeutralVenue"] = True
    game = focus.models.eurocl_fixture(raw)
    row, _ = fixture("bkeurocup")
    row["info"].update(kickoff=game["kickoff"], basketball_official=game,
                       home=game["home_names"][0], away=game["away_names"][0])
    row["kickoff"] = focus.feed.stamp(game["kickoff"])
    now = row["kickoff"] - timedelta(hours=1)
    model = registered.forecast(row["info"], game, {}, now)
    assert model["variant_names"] == ["baseline", "registered-candidate"] and len(model["distributions"]) == 2
    row["info"]["model"] = model
    row["euro_replay_inputs"] = {"model_at": now.isoformat(), "cache": {}}
    if change == "missing_venue":
        del raw["isNeutralVenue"]
    elif change == "venue_string":
        raw["isNeutralVenue"] = "false"
    elif change == "venue_changed":
        raw["isNeutralVenue"] = True
        row["info"]["basketball_official"] = focus.models.eurocl_fixture(raw)
    elif change == "different_batch":
        row["euro_replay_inputs"]["model_at"] = (now + timedelta(seconds=1)).isoformat()
    elif change == "swapped":
        row["info"]["home"], row["info"]["away"] = row["info"]["away"], row["info"]["home"]
    elif change == "changed_probability":
        model["moneyline"][0] += .005
        model["sha256"] = focus.feed.document_digest({k: v for k, v in model.items() if k != "sha256"})
    opened = []
    def public(url, *args):
        opened.append(url)
        return raw, now
    monkeypatch.setattr(focus.basketball, "_get_safe", public)
    issues = set()
    matched = focus._euro_fixture(row, lambda: now, 0 if change == "missed_deadline" else float("inf"), issues)
    assert opened == [focus.basketball._eurocup_game_url(game)] and issues == ({expected} if expected else set())
    if expected:
        assert matched is None
    else:
        assert matched[0] == (model,) and matched[1]["venue_record_sha256"] == focus.feed.document_digest(raw)
        assert matched[1]["venue_replay_sha256"] == model["sha256"]
        assert matched[1]["neutral"] is (change == "matching_neutral")
        if change == "original":
            assert model["moneyline"] == pytest.approx((.670835323909811, .6944518984779994))


@pytest.mark.parametrize("host, expected", [(None, None), (0, None), (False, None), (19, None),
                                            (51, False), (123, True)])
def test_vtb_host_field_distinguishes_confirmed_home_neutral_and_unknown(host, expected):
    _, venue = focus._euro_venue("bkvtb", {"hostingTeamId": host}, {"home_id": "51", "away_id": "19"})
    assert venue is expected


@pytest.mark.parametrize("league", sorted(set(focus.models.EURO_LEAGUES) - focus.basketball.INDEPENDENT_LEAGUES))
def test_historical_only_european_leagues_report_unconfirmed_inputs_without_inventing_a_provider(league):
    row, _ = fixture(league)
    reasons = set()
    assert focus._euro_fixture(row, lambda: NOW, float("inf"), reasons) is None
    assert reasons == {"official_fixture_unverified"}


@pytest.mark.parametrize("issue", ["only_one_side", "different_batch", "model_disagreement"])
def test_europe_cannot_bypass_same_batch_or_original_four_value_gates(issue):
    row, raw = fixture("bkeurocup", (.61, .71) if issue == "model_disagreement" else (.67, .68))
    market = focus.basketball._contract(row["info"], raw, row["info"]["root_event_id"], row["info"]["base_slug"])
    home, away = [next(o.token_id for o in market.options if o.side == side) for side in ("home", "away")]
    books, _ = batch([book(market, home, .54, .56), book(market, away, .44, .46)])
    if issue == "only_one_side":
        del books[away]
    elif issue == "different_batch":
        other, _ = batch([book(market, away, .44, .46)])
        books[away] = other[away]
    assert focus._evaluate(row, (row["info"]["model"],), market, books, NOW) is None


def test_coverage_separates_sports_discovery_calendar_missing_model_and_no_games():
    class Connection:
        def execute(self, query, args=()):
            if "FROM source_cache" in query:
                return SimpleNamespace(fetchone=lambda: {"leagues": {"bkadditional": {}}})
            return SimpleNamespace(fetchall=lambda: [{"league": "bkbbl", "scheduled": 2, "fresh": 1},
                                                     {"league": "bkfr1", "scheduled": 1, "fresh": 1},
                                                     {"league": "bkadditional", "scheduled": 3, "fresh": 3}])
    note = {}
    focus._coverage(Connection(), NOW, TIP, note)
    coverage = note["league_coverage"]
    assert set(focus.basketball.LEAGUES) | {"bkadditional"} == set(coverage)
    assert coverage["bkbbl"]["scope"] == "registered_forward_model"
    assert coverage["bkfr1"]["scope"] == "historical_model_without_registered_forward_inputs"
    assert coverage["bkadditional"]["scope"] == coverage["wnba"]["scope"] == "market_discovery_only"
    assert coverage["bkeurocup"]["scheduled"] == 0 and note["coverage_issues"] == {"stale_fixture": 1}


def test_college_overflow_rotation_reaches_100_men_and_53_women_with_existing_per_league_limit():
    first = NOW.replace(minute=8)
    rows = [{"id": f"{league}-{i:03d}", "kickoff": first + timedelta(hours=5), "info": {"league": league}}
            for league, n in (("cbb", 100), ("cwbb", 53)) for i in range(n)]
    for row in rows:
        if row["id"].endswith("-000"):
            row["kickoff"] = first + timedelta(minutes=19)
    seen = {league: set() for league in ("cbb", "cwbb")}
    for i in range(3):
        now = first + timedelta(minutes=10*i)
        remaining = [row for row in rows if row["kickoff"] > now]
        coverage = {league: {} for league in seen}
        selected = focus._college_window(remaining, now, coverage)
        assert [x["id"] for x in selected] == [x["id"] for x in focus._college_window(reversed(remaining), now + timedelta(seconds=2), {})]
        for league in seen:
            ids = {x["id"] for x in selected if x["info"]["league"] == league}
            assert len(ids) == focus.COLLEGE_FIXTURES_PER_LEAGUE == 44
            if i < 2:
                assert league + "-000" in ids
            assert coverage[league]["awaiting_next_cycle"] == coverage[league]["model_inputs"] - 44
            seen[league].update(ids)
    assert seen == {league: {row["id"] for row in rows if row["info"]["league"] == league} for league in seen}


def test_repeat_notification_dedup_survives_european_and_college_ranking(monkeypatch):
    row, raw = fixture("euroleague")
    market = focus.basketball._contract(row["info"], raw, row["info"]["root_event_id"], row["info"]["base_slug"])
    home, away = [next(o.token_id for o in market.options if o.side == side) for side in ("home", "away")]
    books, _ = batch([book(market, home, .54, .56), book(market, away, .44, .46)])
    result = focus._evaluate(row, (row["info"]["model"],), market, books, NOW)
    college = dict(result, fixture_key="different-fixture", league_code="cbb")
    assert sports_focus.pick([result, college], NOW, TIP, set(), already_notified={row["id"]}) == [college]


@pytest.mark.parametrize("size,expiring", [(45, 0), (70, 5), (88, 30), (88, 44)])
def test_last_two_college_cycles_cover_feasible_overflow_and_prioritize_expiring_tips(size, expiring):
    first = NOW.replace(minute=8)
    rows = [{"id": f"game-{n:03}", "kickoff": first + timedelta(minutes=5 if n < expiring else 18),
             "info": {"league": "cbb"}} for n in range(size)]
    note = {"cbb": {}}
    early = {row["id"] for row in rows[:expiring]}
    selected = focus._college_window(rows, first, note)
    assert len(selected) == 44
    assert early <= {r["id"] for r in selected}
    assert note["cbb"]["beyond_remaining_two_cycle_capacity"] == 0
    assert note["cbb"]["awaiting_next_cycle"] == size - 44
    assert focus._college_window(reversed(rows), first + timedelta(seconds=1), {}) == selected
    second = first + timedelta(minutes=10)
    still_open = [r for r in rows if r["kickoff"] > second]
    later = focus._college_window(still_open, second, note)
    assert len(later) <= 44
    assert {r["id"] for r in selected + later} == {r["id"] for r in rows}


def test_deadline_capacity_counts_do_not_claim_missed_games_can_wait_for_next_scan():
    first = NOW.replace(minute=8)
    rows = [{"id": str(i), "kickoff": first + timedelta(minutes=4 if i < 50 else 17), "info": {"league": "cwbb"}}
            for i in range(95)]
    note = {"cwbb": {}}
    result = focus._college_window(rows, first, note)
    assert len(result) == 44 and all(r["kickoff"] == first + timedelta(minutes=4) for r in result)
    assert note["cwbb"]["beyond_capacity_before_next_tick"] == 6
    assert note["cwbb"]["beyond_remaining_two_cycle_capacity"] == 7
    assert note["cwbb"]["awaiting_next_cycle"] == 45
    assert note["cwbb"]["model_inputs"] == len(result) + 6 + 45


@pytest.mark.parametrize("first_count,second_count,third_count", [(0, 0, 132), (25, 30, 75), (20, 53, 59)])
def test_three_congested_deadlines_are_feasible_without_repeatedly_scanning_only_the_first_44(first_count, second_count, third_count):
    start = NOW.replace(minute=8)
    rows = [{"id": f"game-{delay}-{i:03}", "kickoff": start + timedelta(minutes=delay), "info": {"league": "cbb"}}
            for delay, size in ((6, first_count), (16, second_count), (26, third_count)) for i in range(size)]
    seen = set()
    for cycle in range(3):
        now = start + timedelta(minutes=10*cycle)
        pending = [row for row in rows if row["kickoff"] > now]
        selected = focus._college_window(pending, now, {})
        assert len(selected) <= 44
        seen.update(r["id"] for r in selected)
        assert all(r["id"] in seen for r in rows if r["kickoff"] <= now + timedelta(minutes=10))
    assert seen == {r["id"] for r in rows}
