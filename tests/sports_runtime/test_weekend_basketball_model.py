from datetime import date, timedelta
from unittest.mock import patch

from polymarket_alpha_lab.papersim.basketball_scan import league_feed as scanner
from polymarket_alpha_lab.papersim.basketball_study import models as history, research
from polymarket_alpha_lab.papersim.sports_settlement import models as settlement_models
from . import test_basketball_feed as existing


feed = existing.feed
models = existing.models
VERSION = models.NBA_RATINGS_VERSION


def _fixture_from_archive(game):
    kickoff = feed.stamp(game["started"])
    info = existing.FIXTURE | {"id": "gamma:basketball:nba:ratings-test", "kickoff": feed.utc_iso(kickoff)}
    official = existing.OFFICIAL | {"id": game["event_id"], "kickoff": info["kickoff"], "home_code": game["home"],
                                     "away_code": game["away"], "neutral": game["neutral"]}
    return info, official, kickoff


def _ratings_document(fixture, official, now):
    return models.model_document(fixture, official, VERSION, {
        "variant_names": list(models.ratings.VARIANT_NAMES), "distributions": [[8.0, 11.5, 235.5, 18.9]] * 10,
        "input_cutoff": feed.utc_iso(now - timedelta(hours=2)), "input_sha256": "d" * 64,
    }, now)


def _report_with_ratings(now):
    report = existing._passing_report(now)
    report["nba_ratings"] = report["nba"] | {"model_version": VERSION}
    return report


def test_nba_ratings_excludes_future_same_day_late_finals_and_market_prices():
    games, _ = history.nba_archive("2026-27")
    info, official, tip = _fixture_from_archive(games[-1])
    now = tip - timedelta(minutes=30)
    day = tip.astimezone(models.ET).date().isoformat()
    last_prior = next(game for game in reversed(games) if game["date"] < day)
    official_only = [game for game in games if game["date"] < day and game["event_id"] != last_prior["event_id"]]
    pregame = models.nba_ratings_history(official_only, "2026-27")
    late = last_prior | {"final_observed_at": feed.utc_iso(tip + timedelta(minutes=5))}
    adversarial = [game | {"dk_proxy": {"ml": {"line": 0, "p": 0.99}}} for game in games
                   if game["event_id"] != last_prior["event_id"]] + [late]
    unchanged = models.nba_ratings_forecast(info, official, pregame, now, {})
    all_history = models.nba_ratings_history(adversarial, "2026-27")
    assert unchanged and len(unchanged["distributions"]) == 10
    assert models.nba_ratings_forecast(info, official, all_history, now, {}) == unchanged
    assert models.nba_ratings_forecast(info, official, all_history, tip, {}) is None
    assert settlement_models.quote(unchanged, "spread", -4.5, "home") is None


def test_hourly_retest_separates_model_evidence_and_stays_within_existing_admission():
    now = existing.TIP
    with patch.object(research, "_latest_finals", return_value={"overview_ready": True}), \
         patch.object(research, "_europe_research", return_value=({}, [])), \
         patch.object(research, "_research_pm", return_value={}):
        report, cache = research.refresh_research(now)
    legacy, shadow = report["nba"], report["nba_ratings"]
    assert report == cache["research_report"]
    assert legacy["model_version"] == models.NBA_VERSION and shadow["model_version"] == VERSION
    assert shadow["eligible_games"] == legacy["eligible_games"] == 86
    assert shadow["A"]["passed"] and shadow["B"]["passed"] and shadow["C"]["passed"] and shadow["D"]["passed"]
    assert shadow["E"]["polymarket_strict"]["n"] == 86
    assert 0.06 < shadow["E"]["polymarket_strict"]["mad"] < 0.07 < legacy["E"]["polymarket_strict"]["mad"]
    assert shadow["same_line_totals"]["polymarket_strict_n"] == 0
    assert not report["approved_families"]


def test_discovery_publishes_both_versions_for_the_independently_matched_fixture():
    games, _ = history.nba_archive("2026-27")
    fixture, official, tip = _fixture_from_archive(games[-1])
    now = tip - timedelta(hours=1)
    report = _report_with_ratings(now)
    report["nba"]["E"] = {"passed": False}
    report["nba"]["B"] = {"passed": False}
    market = feed._contract(fixture, existing.RAW | {"gameStartTime": fixture["kickoff"]}, "1338695", fixture["base_slug"])
    with patch.object(scanner, "_collect_events", return_value=({}, {}, {}, {})), \
         patch.object(scanner, "_identities", return_value=([fixture], {})), \
         patch.object(scanner, "_cache_boards", return_value=[]), \
         patch.object(scanner, "_independent", return_value=official), \
         patch.object(scanner, "_fixture_markets", return_value=("scheduled", None, [market], False)):
        discovered, stats = scanner.discover(now, source_cache={"research_report": report})
    assert stats["modeled"] == stats["nba_ratings_modeled"] == 1
    assert discovered[0]["model"]["model_version"] == models.NBA_VERSION
    assert discovered[0]["nba_ratings_model"]["model_version"] == VERSION
    assert discovered[0]["model_status"] == "paper_gate_passed"
    assert scanner.approved_scopes(report, now=now, fixture=discovered[0]) == {("nba", "match_winner", None, None, VERSION)}


def test_review_records_verified_candidate_alongside_original_on_the_same_market():
    tip = existing.TIP
    now = tip - timedelta(minutes=28)
    official = existing.OFFICIAL | {"schedule_observed_at": feed.utc_iso(now)}
    fixture = existing.FIXTURE | {"model": existing._model(now), "basketball_official": official}
    shadow = _ratings_document(fixture, official, now)
    fixture["nba_ratings_model"] = shadow
    market = feed._contract(fixture, existing.RAW, "1338695", fixture["base_slug"])

    def book(_market, option, _raw):
        midpoint = 0.55 if option.side == "home" else 0.45
        return {"asks": [(midpoint + 0.01, 1000)], "bid": midpoint - 0.01, "ask": midpoint + 0.01,
                "midpoint": midpoint, "at": now, "received": now}

    with patch.object(feed, "_fixture_markets", return_value=("scheduled", None, [market], False)), \
         patch.object(feed, "_official_summary", return_value=(official, {"injuries": []})), \
         patch.object(feed, "_books", return_value={}), \
         patch.object(feed, "_parsed_book", side_effect=book), \
         patch.object(feed, "_market_direct", return_value=(existing.RAW, now)):
        review = feed.review(fixture, now, "forward")
        tampered = fixture | {"nba_ratings_model": shadow | {"input_cutoff": feed.utc_iso(tip)}}
        rejection = feed.review(tampered, now, "forward")
    assert review["status"] == "watch" and not review["signals"]
    assert len(review["observations"]) == 2
    for item in review["observations"]:
        candidate = item["shadow_predictions"][VERSION]
        assert item["model_version"] == models.NBA_VERSION and item["direct_contract_verified"]
        assert candidate["model_digest"] == shadow["sha256"] and len(candidate["variants"]) == 10
    assert all("shadow_predictions" not in item for item in rejection["observations"])


def test_current_evidence_allows_only_the_exact_model_and_market_family():
    now = existing.TIP - timedelta(minutes=28)
    fixture = existing.FIXTURE | {"basketball_official": existing.OFFICIAL, "model": existing._model(now)}
    market = feed._contract(fixture, existing.RAW, "1338695", fixture["base_slug"])
    fixture |= {"nba_ratings_model": _ratings_document(fixture, existing.OFFICIAL, now), "basketball_contracts": [
        market.document(), {"settlement_scope": feed.EXPLICIT_OT, "market_kind": "total", "line": 229.5, "team_side": None},
        {"settlement_scope": research.AMBIGUOUS_OT, "market_kind": "total", "line": 230.5, "team_side": None},
    ]}
    old = models.NBA_VERSION
    report = _report_with_ratings(now)
    report["nba"]["E"] = {"passed": False}
    report["nba_ratings"]["same_line_totals"] = {"polymarket_strict_n": 19, "model_beats_coin": True}
    assert scanner.approved_scopes(report, now=now, fixture=fixture) == {
        ("nba", "match_winner", None, None, VERSION), ("nba", "total", 229.5, None, old),
    }
    report["nba"]["B"] = {"passed": False}
    report["nba_ratings"]["same_line_totals"]["polymarket_strict_n"] = 20
    assert scanner.approved_scopes(report, now=now, fixture=fixture) == {
        ("nba", "match_winner", None, None, VERSION), ("nba", "total", 229.5, None, VERSION),
    }
    report["nba_ratings"]["model_version"] = old
    assert not scanner.approved_scopes(report, now=now, fixture=fixture)


def test_paper_entry_and_payout_use_the_approved_immutable_version():
    now = existing.TIP - timedelta(minutes=28)
    official = existing.OFFICIAL | {"schedule_observed_at": feed.utc_iso(now)}
    fixture = existing.FIXTURE | {"basketball_official": official, "model": existing._model(now)}
    fixture["nba_ratings_model"] = _ratings_document(fixture, official, now)
    previous = official | {"schedule_observed_at": feed.utc_iso(now - timedelta(hours=3))}
    fixture["basketball_news_baseline"] = feed._news_snapshot({"injuries": []}, previous, fixture)
    market = feed._contract(fixture, existing.RAW, "1338695", fixture["base_slug"])
    total_raw = existing.RAW | {"id": "6840920", "conditionId": "0x" + "2" * 64, "sportsMarketType": "totals",
                                "slug": fixture["base_slug"] + "-total-229pt5", "line": 229.5,
                                "question": "Pistons vs. Hawks: O/U 229.5", "outcomes": '["Over","Under"]',
                                "clobTokenIds": '["401","402"]',
                                "description": 'This market will resolve to "Over" if Pistons and Hawks combine to score 230 or more points in this game.\n'
                                'If the combined total is less than 230, this market will resolve to "Under".\n'
                                'The result will be determined based on the final score including any overtime periods.'}
    total = feed._contract(fixture, total_raw, "1338695", fixture["base_slug"])
    fixture["basketball_contracts"] = [market.document(), total.document()]
    by_market = {market.id: existing.RAW, total.id: total_raw}

    def book(_market, option, _raw):
        price = 0.45 if option.side in {"home", "over"} else 0.57
        return {"asks": [(price, 1000)], "bid": price - 0.02, "ask": price, "midpoint": price - 0.01,
                "at": now, "received": now}

    report = _report_with_ratings(now)
    report["nba_ratings"]["same_line_totals"] = {"polymarket_strict_n": 19, "model_beats_coin": True}
    with patch.object(feed, "_fixture_markets", return_value=("scheduled", None, [market, total], False)), \
         patch.object(feed, "_official_summary", return_value=(official, {"injuries": []})), \
         patch.object(feed, "_books", return_value={}), \
         patch.object(feed, "_parsed_book", side_effect=book), \
         patch.object(feed, "_market_direct", side_effect=lambda market_id, *_: (by_market[market_id], now)):
        fixture["_paper_scopes"] = scanner.approved_scopes(report, now=now, fixture=fixture)
        chosen = feed.review(fixture, now, "t30")
        report["nba_ratings"]["E"] = {"passed": False}
        fixture["_paper_scopes"] = scanner.approved_scopes(report, now=now, fixture=fixture)
        fallback = feed.review(fixture, now, "t30")
        report["nba"]["E"] = {"passed": False}
        report["nba"]["B"] = {"passed": False}
        fixture["_paper_scopes"] = scanner.approved_scopes(report, now=now, fixture=fixture)
        blocked = feed.review(fixture, now, "t30")
    signal = chosen["signal"]
    assert {item["market_kind"]: item["model_version"] for item in chosen["signals"]} == {
        "match_winner": VERSION, "total": models.NBA_VERSION,
    }
    assert signal["model_version"] == VERSION and signal["token_id"] == "302"
    assert signal["model_digest"] == fixture["nba_ratings_model"]["sha256"] and len(signal["variants"]) == 10
    assert fallback["signal"]["model_version"] == models.NBA_VERSION and blocked["signals"] == []

    resolved = existing.TIP + timedelta(hours=4)
    official_final = official | {"state": "final", "home_score": 122, "away_score": 119, "overtime": True}
    terminal = existing.RAW | {"closed": True, "umaResolutionStatus": "resolved", "closedTime": feed.utc_iso(resolved),
                               "outcomePrices": '["0","1"]'}
    with patch.object(feed, "_official_summary", return_value=(official_final, {})), \
         patch.object(feed, "_market_direct", return_value=(terminal, resolved)):
        payout = feed.result(fixture, signal, resolved)
    assert payout["result"] == "win" and payout["evidence"]["selected_token"] == "302"


def test_rollover_retains_verified_finals_for_the_next_season_model():
    row = {"event_id": "123"}
    cache = {"nba_season": "2026-27", "nba_final_games": {"123": row},
             "nba_prior_final_games": {"2024-25": {"old": {}}, "2025-26": {"older": {}}}}
    first, frontier = research._research_scope_cache(cache, "2027-28", [])
    assert first == frontier == date(2027, 9, 30)
    assert cache["nba_prior_final_games"] == {"2025-26": {"older": {}}, "2026-27": {"123": row}}
    assert "nba_final_games" not in cache
