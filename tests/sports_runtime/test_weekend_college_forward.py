from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
import pytest

from polymarket_alpha_lab.papersim.football_evidence import collect as football, domestic as totals, public_data as feed
from polymarket_alpha_lab.papersim.sports_settlement import college_forward as forward


@pytest.mark.parametrize("days_after_final", [0, 1, 2])
def test_college_slate_predictions_exclude_same_and_previous_et_day(research_connect, monkeypatch, days_after_final):
    from polymarket_alpha_lab.papersim.basketball_study.cache import cached, save_cache
    from polymarket_alpha_lab.papersim.football_scan.service import replace_fixture
    from polymarket_alpha_lab.papersim.sports_paper_portfolio_store import jsonb
    from polymarket_alpha_lab.papersim.sports_settlement import college, database

    with research_connect() as connection:
        first = database.db_now(connection).replace(hour=17, minute=0, second=0, microsecond=0) + timedelta(days=1)
        now = first + timedelta(days=days_after_final)
        kickoff = now + timedelta(hours=3)
        final_day = college.season_day(first)
        seed_day = final_day - timedelta(days=2)
        ratings = {"1": [0.0, 8], "2": [0.0, 8]}
        registry = {
            "version": college.VERSION,
            "registered_at": feed.utc_iso(first - timedelta(days=4)),
            "leagues": {league: {"ratings": ratings, "through": str(seed_day)} for league in college.LEAGUES},
        }
        monkeypatch.setattr(college, "SEED_THROUGH", seed_day)
        save_cache(connection, college.KEY, registry)
        for league in college.LEAGUES:
            for day in (final_day - timedelta(days=1), final_day):
                scores = [[feed.utc_iso(first), "1", "2", True, 85, 60]] if day == final_day and league == "cbb" else []
                connection.execute(
                    "INSERT INTO college_basketball_day (league,day,observed_at,scores) VALUES (%s,%s,%s,%s)",
                    (league, day, first, jsonb(scores)),
                )

        fixture = {
            "id": "ncaa-elo-cutoff", "league": "cbb", "sport": "basketball", "state": "scheduled",
            "home": "North Eagles", "away": "South Bulls", "kickoff": feed.utc_iso(kickoff), "watch": False,
        }
        replace_fixture(connection, fixture, kickoff, now)
        game = {
            "id": "81", "kickoff": feed.utc_iso(kickoff), "neutral": True, "state": "scheduled",
            "home_id": "1", "away_id": "2", "home_names": ["North Eagles"], "away_names": ["South Bulls"],
            "home_code": "N", "away_code": "S",
        }

        def board(league, day, clock, deadline):
            games = {"81": game} if league == "cbb" and day == college.season_day(kickoff) else {}
            return {"games": games, "invalid_days": set(), "url": "https://site.api.espn.com/test", "observed_at": now}

        monkeypatch.setattr(forward, "board", board)
        monkeypatch.setattr(forward.feed, "_clock", lambda _: lambda: now)
        assert forward.collect(connection, now=now)["new_forecasts"] == 1
        forecast = connection.execute("SELECT home_probability,ratings_through FROM college_basketball_forecast").fetchone()
        assert forecast["ratings_through"] == college.season_day(now) - timedelta(days=2)
        if days_after_final < 2:
            assert forecast["home_probability"] == .5
        else:
            assert forecast["home_probability"] > .5
        assert cached(connection, college.KEY) == registry


def test_domestic_forward_keeps_original_and_requires_registered_prewindow(monkeypatch):
    now = datetime(2026, 11, 23, tzinfo=UTC)
    kickoff = now + timedelta(minutes=27)
    data = {"observed_at": feed.utc_iso(now - timedelta(minutes=5))}
    projection = (data, (), (1.2, 1.3))
    info = {"league": "epl", "model": data}
    monkeypatch.setattr(feed, "_model_projection", lambda *_: projection)
    candidate = SimpleNamespace(model_version="dedicated-1", model_observed_at=now, projection=projection)
    monkeypatch.setattr(totals, "make_shadow_context", lambda *args, **kwargs: candidate)
    def contexts(at, done=()):
        reg = {"registered_at": feed.utc_iso(at)}
        return football._model_contexts(info, kickoff, now, {}, done, reg)[1]
    original, shadow = contexts(kickoff - timedelta(minutes=31))
    assert original.version == football.MODEL_VERSION_SOCCER and shadow.research is candidate
    assert len(contexts(kickoff - timedelta(minutes=29))) == 1
    assert len(contexts(kickoff - timedelta(minutes=31), {candidate.model_version})) == 1


def test_college_price_needs_explicit_overtime_and_two_books_from_the_window(monkeypatch):
    from . import test_basketball_feed as sample
    basket = forward.basketball
    now = sample.TIP - timedelta(minutes=26)
    info = sample.FIXTURE | {"root_event_id": "1338695"}
    raw = sample.RAW | {"events": info["events"]}
    monkeypatch.setattr(basket, "_get_safe", lambda *args: (raw, now))
    monkeypatch.setattr(basket, "_books", lambda *args: {})
    book_at = [now - timedelta(seconds=2)]
    def book(market, option, observed):
        p = .60 if option.side == "home" else .40
        return {"bid": p - .01, "ask": p + .01, "midpoint": p, "asks": [(p + .01, 2500)],
                "at": book_at[0], "received": now}
    monkeypatch.setattr(basket, "_parsed_book", book)
    price, reason = forward._market(info, lambda: now, 0)
    assert not reason and price["sides"]["home"]["market_probability"] == pytest.approx(.60)
    book_at[0] = sample.TIP - timedelta(minutes=31)
    assert forward._market(info, lambda: now, 0) == (None, "book_outside_price_window")
    raw["description"] = "The final score determines the winner."
    assert forward._market(info, lambda: now, 0) == (None, "overtime_rule_unverified")


def test_college_terminal_void_and_immutable_contract_checks(monkeypatch):
    from . import test_basketball_feed as sample

    basket = forward.basketball
    now = sample.TIP - timedelta(minutes=26)
    info = sample.FIXTURE | {"league": "cbb", "root_event_id": "1338695"}
    kickoff = sample.TIP
    raw = sample.RAW | {"events": info["events"], "resolutionSource": "https://www.ncaa.com/"}
    market = basket._contract(info, raw, info["root_event_id"], info["base_slug"])
    book = {"at": now - timedelta(seconds=1), "received": now, "asks": [(0.55, 2500)], "bid": 0.53, "ask": 0.55}
    sides = {option.side: basket._observation(info, market, option, book, model=None, prediction=None,
                                            implied={}, raw=raw, reasons=[]) for option in market.options}
    row = {"kickoff": kickoff, "league": info["league"], "fixture_key": info["id"],
           "market": {"sides": sides, "observed_at": feed.utc_iso(now), "model_observed_at": feed.utc_iso(now)}}
    checked = kickoff + timedelta(hours=3)
    official = {"state": "final", "overtime": False, "home_score": 80, "away_score": 75}
    terminal = raw | {"closed": True, "umaResolutionStatus": "resolved", "closedTime": feed.utc_iso(checked),
                      "outcomePrices": '["0.5","0.5"]'}
    monkeypatch.setattr(basket, "_get_safe", lambda *_: (terminal, checked))
    proof, reason = forward._terminal_market(row, official, lambda: checked, 0)
    assert proof["state"] == "void" and proof["payouts"] == [0.5, 0.5] and reason is None
    terminal["clobTokenIds"] = '["999","302"]'
    assert forward._terminal_market(row, official, lambda: checked, 0) == (None, "terminal_contract_disagrees")


def test_college_neutral_identity_and_score_are_oriented_to_market(research_connect, monkeypatch):
    from polymarket_alpha_lab.papersim.basketball_study.cache import save_cache
    from polymarket_alpha_lab.papersim.football_scan.service import replace_fixture
    from polymarket_alpha_lab.papersim.sports_settlement import college, database as store
    from . import test_basketball_feed as sample

    with research_connect() as db:
        db.execute("SET search_path=football_notify,pg_catalog")
        now = store.db_now(db)
        tip = now + timedelta(minutes=26)
        day = college.season_day(now) - timedelta(days=2)
        monkeypatch.setattr(college, "SEED_THROUGH", day)
        ratings = {"1": [140., 20], "2": [20., 15]}
        seed = {"version": college.VERSION, "registered_at": feed.utc_iso(now - timedelta(days=1)),
                "leagues": {g: {"ratings": ratings, "through": str(day)} for g in college.LEAGUES}}
        save_cache(db, college.KEY, seed)
        slug = f"cbb-south-north-{college.season_day(tip)}"
        fixture = {"id": "college-neutral-test", "league": "cbb", "sport": "basketball", "state": "scheduled",
                   "home": "North Eagles", "away": "South Bulls", "kickoff": feed.utc_iso(tip), "watch": False,
                   "base_slug": slug, "root_event_id": "21", "events": [{"id": "21", "slug": slug}]}
        replace_fixture(db, fixture, tip, now)
        game = {"id": "81", "kickoff": feed.utc_iso(tip), "neutral": True, "state": "scheduled",
                "home_id": "2", "away_id": "1", "home_names": ["South Bulls"], "away_names": ["North Eagles"],
                "home_code": "S", "away_code": "N", "home_score": None, "away_score": None, "overtime": None}
        clock = [now]
        monkeypatch.setattr(forward.feed, "_clock", lambda _: lambda: clock[0])
        def scoreboard(lg, when, tick, deadline):
            return {"games": {"81": game} if lg == "cbb" and when == college.season_day(tip) else {},
                    "invalid_days": set(), "url": "https://site.api.espn.com/test", "observed_at": tick()}
        monkeypatch.setattr(forward, "board", scoreboard)
        source = sample.RAW | {"slug": slug, "question": "South Bulls vs. North Eagles", "gameStartTime": feed.utc_iso(tip),
                               "outcomes": '["South Bulls","North Eagles"]', "events": fixture["events"],
                               "resolutionSource": "https://www.ncaa.com/",
                               "description": 'If the South Bulls win, the market will resolve to "South Bulls".\n'
                               'If the North Eagles win, the market will resolve to "North Eagles".\n'
                               'The result will be determined based on the final score including any overtime periods.'}
        closed = [source]

        def public_market(url, *_):
            assert url.endswith(f"/markets/slug/{slug}")
            return closed[0], clock[0]

        monkeypatch.setattr(forward.basketball, "_get_safe", public_market)
        monkeypatch.setattr(forward.basketball, "_books", lambda *_: {})

        def book(_market, option, _raw):
            mid = .65 if option.side == "home" else .35
            return {"bid": mid - .01, "ask": mid + .01, "midpoint": mid, "asks": [(mid + .01, 2500)],
                    "at": clock[0] - timedelta(seconds=2), "received": clock[0]}

        monkeypatch.setattr(forward.basketball, "_parsed_book", book)
        report = forward.collect(db, now=now)
        assert report["new_forecasts"] == 1 and report["new_strict_prices"] == 1
        assert forward.collect(db, now=now)["new_forecasts"] == 0
        assert forward.collect(db, now=now, window_only=True)["state"] == "idle"
        sample = db.execute("SELECT * FROM college_basketball_forecast").fetchone()
        assert sample["home_probability"] > .5 and sample["home_id"] == "1"
        assert sample["market"]["contract"]["token_order"] == ["301", "302"]
        db.execute("UPDATE college_basketball_forecast SET market=market-'contract'-'metadata_observed_at'")
        original = game.copy()
        assert not forward._matching_fixture(fixture, {"81": (game | {"neutral": False}, None)}, tip)
        assert not forward._matching_fixture(fixture, {"81": (game, None), "82": (game | {"id": "82"}, None)}, tip)
        clock[0] = tip + timedelta(hours=3)
        game.update(state="final", away_score=72, home_score=70, overtime=True)
        assert forward.collect(db, now=clock[0])["verified_finals"] == 1
        proof = db.execute("SELECT result FROM college_basketball_forecast").fetchone()["result"]
        assert proof["provider_home_id"] == original["home_id"] and proof["home_score"] == 72
        performance = forward.performance(db)["cbb"]
        assert performance["discovery"]["games"] == 1 and performance["strict_T30_market"]["games"] == 0
        assert "market_terminal" not in proof

        closed[0] = source | {"closed": True, "umaResolutionStatus": "resolved", "closedTime": feed.utc_iso(clock[0]),
                              "outcomePrices": '["1","0"]'}
        conflict = forward.collect(db, now=clock[0])
        assert conflict["verified_finals"] == 0 and conflict["verified_market_payouts"] == 0
        assert conflict["terminal_market_gaps"] == {"terminal_payout_disagrees": 1}
        assert forward.performance(db)["cbb"]["strict_T30_market"]["games"] == 0

        clock[0] += timedelta(minutes=10)
        game["away_score"] = 69
        corrected = forward.collect(db, now=clock[0])
        assert corrected["corrected_finals"] == 1 and corrected["verified_market_payouts"] == 1
        proof = db.execute("SELECT result FROM college_basketball_forecast").fetchone()["result"]
        assert proof["home_score"] == 69 and proof["previous_official_results"][0]["home_score"] == 72
        assert proof["market_terminal"]["payouts"] == [1.0, 0.0]
        assert proof["market_terminal"]["token_order"] == ["301", "302"]
        performance = forward.performance(db)["cbb"]
        assert performance["strict_T30_model"]["games"] == performance["strict_T30_market"]["games"] == 1
        assert performance["strict_T30_market"]["brier"] == pytest.approx(.65**2)
        repeated = forward.collect(db, now=clock[0])
        assert repeated["verified_finals"] == repeated["verified_market_payouts"] == 0
        assert not db.execute("SELECT to_regclass('sports_portfolio_position') AS account").fetchone()["account"]
