from datetime import UTC, datetime, timedelta

import pytest

from polymarket_alpha_lab.papersim import fixture_results
from polymarket_alpha_lab.papersim.basketball_study.public_data import utc_iso
from polymarket_alpha_lab.papersim.sports_paper_portfolio_store import jsonb
from polymarket_alpha_lab.papersim.sports_settlement import college
from tests.test_sports_paper_runtime_adoption import db as db
from tests.test_sports_paper_runtime_adoption import native as native
from tools.analysis import sports_research_outcome as outcome


TIP = datetime(2026, 12, 4, 20, tzinfo=UTC)
ENTERED = TIP - timedelta(minutes=12)
FINAL = TIP + timedelta(hours=2)
NOW = FINAL + timedelta(minutes=1)
CONDITION = "0x" + "d" * 64


def position(sport="football", league="epl", kind="match_winner", side="home", line=None, handicap=None):
    fixture = {"fixture_key": "fixture-" + league, "revision": 1, "sport": sport, "league": league,
               "home": "Home", "away": "Away", "kickoff": utc_iso(TIP),
               "official_id": "100", "official_home_id": "10", "official_away_id": "20"}
    market = {"market_id": "1000", "condition_id": CONDITION, "token_id": "102", "scope": outcome.RULE[sport],
              "kind": kind, "direction": side, "line": line, "event_id": "987", "outcome": "Selected"}
    if handicap is not None:
        market["handicap"] = handicap
    entry = {"price": 0.49, "fee_per_share": 0.012, "quantity_shares": 1, "amount_cny": 0,
             "quoted_at": utc_iso(ENTERED - timedelta(seconds=2)), "entered_at": utc_iso(ENTERED),
             "valid_until": utc_iso(ENTERED + timedelta(seconds=30))}
    return {"fixture": fixture, "market": market, "entry": entry}


def proofs(p, scores=(4, 2), payouts=(0, 1)):
    f, m = p["fixture"], p["market"]
    binding = {k: f[k] for k in ("fixture_key", "revision", "sport", "league", "kickoff")}
    official = binding | {"official_id": "100", "home_id": "10", "away_id": "20", "verified": True,
                          "state": "final", "result_scope": m["scope"], "observed_at": utc_iso(FINAL),
                          "home_score": scores[0], "away_score": scores[1]}
    terminal = binding | m | {"source": "retained_gamma_event", "resolved_at": utc_iso(FINAL),
                              "observed_at": utc_iso(NOW), "token_order": ["101", "102"], "payouts": list(payouts)}
    return official, terminal


@pytest.mark.parametrize(("sport", "league", "kind", "side", "line", "handicap", "score", "status"), [
    ("football", "epl", "match_winner", "draw", None, None, (0, 0), "WIN"),
    ("football", "elc", "match_winner", "draw_no", None, None, (0, 0), "LOSS"),
    ("football", "ucl", "match_winner", "home_no", None, None, (1, 2), "WIN"),
    ("football", "bun", "total", "over", 3.5, None, (2, 1), "LOSS"),
    ("football", "lal", "spread", "away", 1.5, 1.5, (2, 1), "WIN"),
    ("football", "lal", "spread", "away", 1.5, -1.5, (2, 1), "LOSS"),
    ("basketball", "cbb", "match_winner", "home", None, None, (76, 74), "WIN"),
    ("basketball", "cwbb", "match_winner", "away", None, None, (66, 63), "LOSS"),
    ("basketball", "nba", "total", "under", 219.5, None, (110, 109), "WIN"),
    ("basketball", "euroleague", "spread", "home", 5.5, 5.5, (83, 88), "WIN"),
    ("basketball", "euroleague", "spread", "away", -5.5, -5.5, (83, 88), "LOSS"),
])
def test_market_families_and_selected_token_net_of_fee(sport, league, kind, side, line, handicap, score, status):
    p = position(sport, league, kind, side, line, handicap)
    a, b = proofs(p, score, (0, 1) if status == "WIN" else (1, 0))
    result = outcome.grade(p, official=a, terminal=b, as_of=NOW)
    assert result["status"] == result["score_outcome"] == status
    assert result["net_pnl_per_share"] == (0.498 if status == "WIN" else -0.502)
    assert result["amount_cny"] == 0


def test_payout_and_score_evidence_do_not_substitute_for_each_other_or_cross_time_or_identity():
    p = position()
    a, b = proofs(p)
    pending = [
        (None, b), (a, None), (a | {"revision": 2}, b), (a | {"home_id": "11"}, b),
        (a | {"verified": False}, b), (a | {"state": "conflict"}, b), (a | {"observed_at": utc_iso(TIP)}, b),
        (a | {"result_scope": "including_penalties"}, b), (a | {"home_score": True}, b),
        (a | {"recorded_at": utc_iso(NOW + timedelta(seconds=1))}, b),
        (a, b | {"payouts": [1, 0]}), (a, b | {"payouts": [0.5, 0.5]}),
        (a, b | {"market_id": "1001"}), (a, b | {"token_order": ["102", "101"]}),
        (a, b | {"observed_at": utc_iso(NOW + timedelta(seconds=1))}), (a, b | {"resolved_at": utc_iso(TIP)}),
        (a, b | {"direction": "away"}), (a, b | {"source": "latest_price"}), (a, b | {"payouts": [0.99, 0.01]}),
    ]
    for official, terminal in pending:
        result = outcome.grade(p, official=official, terminal=terminal, as_of=NOW)
        assert result["status"] == "PENDING"
        assert result["net_pnl_per_share"] is None
    assert outcome.grade(p, official=a, as_of=NOW)["score_outcome"] == "WIN"
    p["market"]["options"] = {"Other": "101", "Selected": "102"}
    assert outcome.grade(p, official=a, terminal=b | {"token_order": ["103", "102"]}, as_of=NOW)["status"] == "PENDING"
    assert outcome.grade(p, official=a, terminal=b | {"outcome_order": ["Selected", "Other"]}, as_of=NOW)["status"] == "PENDING"
    assert outcome.grade(p, official=a, terminal=b | {"outcome_order": ["Other", "Selected"]}, as_of=NOW)["status"] == "WIN"
    for kind, direction, line, handicap in [("total", "over", 3, None), ("spread", "home", 1.5, None),
                                            ("match_winner", "unknown", None, None)]:
        bad = position(kind=kind, side=direction, line=line, handicap=handicap)
        assert outcome.grade(bad, official=a, terminal=b, as_of=NOW)["score_outcome"] is None


def test_split_keeps_win_flag_empty_charges_fee_and_requires_final_binary_price_and_binding():
    p = position()
    a, b = proofs(p, payouts=(0.5, 0.5))
    a = a | {"state": "cancelled", "home_score": None, "away_score": None}
    rules = "If the game is canceled, this market will resolve 50-50."
    split = outcome.grade(p, official=a, terminal=b | {"description": rules}, as_of=NOW)
    assert (split["status"], split["payout_per_share"], split["net_pnl_per_share"], split["won"]) == (
        "SPLIT", 0.5, -0.002, None)
    for proof in (b, b | {"payouts": [0.5, 1], "description": rules}, b | {"state": "void"},
                  b | {"split_rule_verified": True}):
        assert outcome.grade(p, official=a, terminal=proof, as_of=NOW)["status"] == "PENDING"
    assert outcome.grade(p, official=a, as_of=NOW)["status"] == "PENDING"
    for source in ("football_forward_result", "basketball_forward_result", "college_basketball_forecast.market_terminal"):
        proof = b | {"source": source, "state": "void", "source_status": "resolved_50_50", "description": rules}
        assert outcome.grade(p, terminal=proof, as_of=NOW)["status"] == "PENDING"
        assert outcome.grade(p, official=a, terminal=proof | {"description": None}, as_of=NOW)["status"] == "PENDING"
        assert outcome.grade(p, official=a, terminal=proof | {"description": "The referee may abandon the game."},
                             as_of=NOW)["status"] == "PENDING"
        assert outcome.grade(p, official=a | {"state": "postponed"}, terminal=proof, as_of=NOW)["status"] == "PENDING"


def test_football_forward_won_even_with_verified_score_never_proves_a_gamma_payout():
    p = position()
    a, b = proofs(p)
    for won in (True, False):
        result = outcome.grade(p, official=a, terminal=b | {"source": "football_forward_result", "state": "resolved",
                                                           "source_status": "FT", "won": won}, as_of=NOW)
        assert (result["status"], result["score_outcome"], result["payout_per_share"], result["net_pnl_per_share"]) == (
            "PENDING", "WIN", None, None)


@pytest.mark.parametrize("league", ["nba", "cbb", "cwbb"])
def test_espn_split_uses_original_zero_period_cancellation_and_refuses_abandoned_or_played(league):
    p = position("basketball", league)
    f = p["fixture"]
    row = {"id": f["fixture_key"], "revision": 1, "kickoff": TIP, "info": f}
    participants = [{"homeAway": side, "id": number, "team": {"id": number, "abbreviation": side[0].upper()},
                     "score": "0", "linescores": []} for side, number in (("home", "10"), ("away", "20"))]
    status = {"type": {"name": "STATUS_CANCELED", "state": "pre", "completed": False}, "period": 0}
    comp = {"id": "100", "date": utc_iso(TIP), "neutralSite": False, "status": status, "competitors": participants}
    event = {"id": "100", "date": utc_iso(TIP), "status": status, "competitions": [comp]}
    payload = {"header": event} if league == "nba" else {"events": [event]}
    ref = {"sha256": "a" * 64, "receipt_sha256": "b" * 64}

    class Originals:
        def by_request(self, request, start, end):
            if "20261203" in request["url"]:
                return []
            self.request = request
            return [(ref, {"received_at": utc_iso(FINAL), "request": request})]

        def response(self, key):
            return {"received_at": utc_iso(FINAL), "request": self.request}, payload

    def evidence():
        return list(outcome._espn_special(Originals(), p, row, NOW, {}))

    proof, = evidence()
    _, terminal = proofs(p, payouts=(0.5, 0.5))
    terminal["description"] = "If the game is canceled, this market will resolve 50-50."
    assert outcome.grade(p, official=proof, terminal=terminal, as_of=NOW)["status"] == "SPLIT"
    assert outcome.grade(p, official=proof | {"raw_status": None}, terminal=terminal, as_of=NOW)["status"] == "PENDING"
    status["type"]["name"] = "STATUS_ABANDONED"
    assert evidence() == []
    status["type"]["name"] = "STATUS_CANCELED"
    status["period"] = 1
    assert evidence() == []


def test_postponement_requires_no_start_through_terminal_deadline_and_same_deadline_clause():
    p = position("basketball", "nba")
    a, b = proofs(p, payouts=(0.5, 0.5))
    a = a | {"state": "postponed", "raw_status": "STATUS_POSTPONED", "postponed_before_play": True}
    sentence = "If the game does not start by Friday, December 4, 2026, 4:30 PM ET, this market will resolve 50-50."
    b = b | {"description": sentence}
    assert outcome.grade(p, official=a, terminal=b, as_of=NOW)["status"] == "SPLIT"
    for official, terminal in (
        (a | {"observed_at": utc_iso(FINAL - timedelta(hours=1))}, b), (a | {"postponed_before_play": False}, b),
        (a, b | {"description": sentence.replace(", this market", ", another rule applies. This market")}),
    ):
        assert outcome.grade(p, official=official, terminal=terminal, as_of=NOW)["status"] == "PENDING"


def test_pregame_cost_time_and_supported_scope_rechecked_without_opening_a_network_or_database_session():
    p = position()
    assert outcome.settle_position(None, p, as_of=ENTERED)["status"] == "PENDING"
    for change in ({"entered_at": utc_iso(TIP)}, {"amount_cny": 1}, {"price": True}, {"fee_per_share": -1},
                   {"quantity_shares": 0}, {"valid_until": utc_iso(ENTERED - timedelta(seconds=1))}):
        invalid = {**p, "entry": p["entry"] | change}
        assert outcome.settle_position(None, invalid, as_of=NOW)["net_pnl_per_share"] is None
    assert outcome.settle_position(None, {**p, "market": p["market"] | {"scope": "unknown"}}, as_of=NOW)[
        "reason"] == "settlement_scope_unverified"
    with pytest.raises(ValueError, match="timezone"):
        outcome.grade(p, as_of=NOW.replace(tzinfo=None))


def test_retained_gamma_ignores_reordered_contract_direction_uses_tokens_and_keeps_changed_terms_pending():
    p = position()
    raw = {"id": "1000", "conditionId": CONDITION, "slug": "game-home", "gameStartTime": utc_iso(TIP),
           "question": "Home win?", "description": "First 90 minutes plus stoppage time", "resolutionSource": "Official",
           "sportsMarketType": "moneyline", "outcomes": ["Other", "Selected"], "clobTokenIds": ["101", "102"],
           "closedTime": utc_iso(FINAL), "closed": True, "umaResolutionStatus": "resolved", "outcomePrices": ["0", "1"]}
    p["market"]["terms_sha256"] = outcome.terms_digest(raw)
    reversed_raw = {**raw, "outcomes": ["Selected", "Other"], "clobTokenIds": ["102", "101"], "outcomePrices": ["1", "0"]}
    assert outcome.terms_digest(reversed_raw) == p["market"]["terms_sha256"]
    receipt = {"received_at": utc_iso(NOW), "request": outcome.MarketStore.validate_request(
        outcome.pm.GAMMA_EVENTS_URL + "/987", None)}
    ref = {"sha256": "a" * 64, "receipt_sha256": "b" * 64}
    raw_event = {"id": "987", "startTime": utc_iso(TIP), "markets": [reversed_raw]}

    class Originals:
        def by_request(self, request, start, end):
            assert request == receipt["request"] and start == ENTERED and end > NOW
            return [(ref, receipt)]

        def response(self, row):
            assert row == ref
            return receipt, raw_event

    f = p["fixture"]
    runtime = {"id": f["fixture_key"], "info": f, "revision": 1, "kickoff": TIP}
    a, _ = proofs(p)
    proof, = outcome._archive_proofs(Originals(), p, runtime, NOW, {})
    assert outcome.grade(p, official=a, terminal=proof, as_of=NOW)["status"] == "WIN"
    for change in ({"description": "Include extra time"}, {"clobTokenIds": ["102", "103"]}, {"closed": False}):
        raw_event["markets"] = [reversed_raw | change]
        assert list(outcome._archive_proofs(Originals(), p, runtime, NOW, {})) == []


def _insert_fixture(con, p):
    f = p["fixture"]
    info = {**f, "id": f["fixture_key"], "fixture_id": "100",
            "fotmob_home_id": "10", "fotmob_away_id": "20", "fotmob_league_id": "47"}
    con.execute("""
        INSERT INTO football_notify.fixture(id,revision,kickoff,fixture_state,info,watch,highlight,first_seen,last_seen)
        VALUES(%s,1,%s,'started',%s,false,false,%s,%s)
    """, (f["fixture_key"], TIP, jsonb(info), ENTERED - timedelta(hours=1), ENTERED))


def test_native_readonly_batch_football_college_and_missing_professional(db):
    football = position()
    ncaa = position("basketball", "cbb")
    pro = position("basketball", "nba")
    with db[0]() as connection:
        for p in (football, ncaa, pro):
            _insert_fixture(connection, p)
        f = football["fixture"]["fixture_key"]
        rule = fixture_results.FULL_TIME
        pairs = [["Other", "101"], ["Selected", "102"]]
        connection.execute("""
            INSERT INTO football_notify.football_forward_contract
            (fixture_key,fixture_revision,market_id,outcome,kickoff,league,fixture_id,team_ids,provider_league_id,
             market_kind,side,condition_id,token_id,rule,source_url,evidence)
            VALUES(%s,1,'1000','Selected',%s,'epl','100',ARRAY['10','20'],'47','match_winner','home',%s,'102',%s,'source',%s)
        """, (f, TIP, CONDITION, rule, jsonb({"regulation_verified": True, "pairs": pairs})))
        evidence = {"source_status": "FT", "fixture_id": "100", "team_ids": ["10", "20"], "condition_id": CONDITION,
                    "token_id": "102", "rule": rule}
        connection.execute("""
            INSERT INTO football_notify.football_forward_result
            (fixture_key,fixture_revision,market_id,outcome,kickoff,model_version,observed_at,state,won,home_goals,
             away_goals,source_url,evidence) VALUES(%s,1,'1000','Selected',%s,'registered',%s,'resolved',true,2,1,%s,%s)
        """, (f, TIP, FINAL, fixture_results.details_url("100"), jsonb(evidence)))
        m = {"market_id": "1000", "condition_id": CONDITION, "market_kind": "match_winner", "line": None,
             "settlement_scope": fixture_results.BASKETBALL_TIME, "contract_digest": "a" * 64,
             "event_id": "987", "event_slug": "college-game"}
        market = {"sides": {"home": m | {"side": "home", "outcome": "Selected", "token_id": "102"}}}
        settled = m | {"source": outcome.pm.GAMMA_BASE_URL + "/markets/slug/college-game", "state": "verified",
                       "payouts": [0, 1], "token_order": ["101", "102"],
                       "outcome_order": ["Other", "Selected"], "closed_at": utc_iso(FINAL), "observed_at": utc_iso(NOW)}
        result = {"state": "final", "id": "100", "home_id": "10", "away_id": "20", "provider_home_id": "10",
                  "home_score": 80, "away_score": 72, "observed_at": utc_iso(FINAL), "market_terminal": settled,
                  "source": fixture_results.ESPN_BASKETBALL + "mens-college-basketball/scoreboard?dates=20261204"}
        connection.execute("""
            INSERT INTO football_notify.college_basketball_forecast
            (model_version,fixture_key,revision,league,kickoff,observed_at,official_id,home_id,away_id,neutral,
             ratings_through,home_probability,source_url,market,result)
            VALUES(%s,%s,1,'cbb',%s,%s,'100','10','20',false,'2026-12-01',0.5,'source',%s,%s)
        """, (college.VERSION, ncaa["fixture"]["fixture_key"], TIP, ENTERED, jsonb(market), jsonb(result)))
        with connection.transaction():
            connection.execute("SET TRANSACTION READ ONLY")
            rows = outcome.settle_positions(connection, [football, ncaa, pro], as_of=NOW)
            assert [row["status"] for row in rows] == ["PENDING", "WIN", "PENDING"]
            assert rows[0]["score_outcome"] == "WIN" and rows[0]["net_pnl_per_share"] is None
            assert rows[1]["contract_result"]["source"] == "college_basketball_forecast.market_terminal"
            raw = {"id": "1000", "conditionId": CONDITION, "slug": "home", "gameStartTime": utc_iso(TIP),
                   "sportsMarketType": "moneyline", "question": "Home wins?", "description": "90 minutes and stoppage",
                   "outcomes": ["Other", "Selected"], "clobTokenIds": ["101", "102"], "closed": True,
                   "umaResolutionStatus": "resolved", "closedTime": utc_iso(FINAL), "outcomePrices": ["0", "1"]}
            football["market"]["terms_sha256"] = outcome.terms_digest(raw)
            receipt = {"request": outcome.MarketStore.validate_request(outcome.pm.GAMMA_EVENTS_URL + "/987", None),
                       "received_at": utc_iso(NOW)}
            ref = {"sha256": "c" * 64, "receipt_sha256": "d" * 64}

            class ExistingOriginals:
                def by_request(self, request, start, end):
                    return [(ref, receipt)] if request == receipt["request"] else []

                def response(self, supplied):
                    assert supplied == ref
                    return receipt, {"id": "987", "startTime": utc_iso(TIP), "markets": [raw]}

            football_result = outcome.settle_position(connection, football, as_of=NOW, originals=ExistingOriginals())
            assert football_result["status"] == "WIN" and football_result["net_pnl_per_share"] == 0.498
            assert football_result["contract_result"]["source"] == "retained_gamma_event"
            assert football_result["independent_result"]["source"] == "football_forward_result"
            earlier = outcome.settle_position(connection, ncaa, as_of=FINAL)
            assert earlier["score_outcome"] == "WIN" and earlier["net_pnl_per_share"] is None
            revised = {**ncaa, "fixture": ncaa["fixture"] | {"revision": 2}}
            assert outcome.settle_position(connection, revised, as_of=NOW)["status"] == "PENDING"


def test_native_nba_market_uses_independent_observation_clock_and_frozen_two_token_terms(db):
    p = position("basketball", "nba")
    key = p["fixture"]["fixture_key"]
    digest = "b" * 64
    p["market"].update(options={"Other": "101", "Selected": "102"}, contract_digest=digest)
    pre = {"id": "100", "provider": "espn:nba", "state": "scheduled", "home_id": "10", "away_id": "20",
           "neutral": False, "kickoff": utc_iso(TIP), "schedule_observed_at": utc_iso(ENTERED)}
    official = pre | {"state": "final", "home_score": 110, "away_score": 108,
                      "schedule_observed_at": utc_iso(NOW - timedelta(seconds=5))}
    contract = {"market_kind": "match_winner", "line": None, "settlement_scope": fixture_results.BASKETBALL_TIME,
                "condition_id": CONDITION, "market_id": "1000", "contract_digest": digest}
    signal = contract | {"direct_contract_verified": True, "event_id": "987", "side": "home", "outcome": "Selected",
                         "token_id": "102"}
    evidence = contract | {"official_fixture": official, "entry_market_kickoff": utc_iso(TIP),
                           "market_closed_at": utc_iso(FINAL), "verified_at": utc_iso(NOW), "selected_token": "102",
                           "selected_payout": 1, "gamma_terminal_prices": [0, 1], "token_order": ["101", "102"],
                           "outcome_order": ["Other", "Selected"], "source_url": outcome.pm.GAMMA_BASE_URL + "/markets/1000"}
    with db[0]() as connection:
        _insert_fixture(connection, p)
        connection.execute("UPDATE football_notify.fixture SET info=info||%s WHERE id=%s",
                           (jsonb({"basketball_official": pre}), key))
        connection.execute("INSERT INTO football_notify.basketball_forward_study VALUES(%s,%s,'{}')",
                           (outcome.forward.STUDY, ENTERED - timedelta(days=2)))
        sample = connection.execute("""
            INSERT INTO football_notify.basketball_forward_snapshot
            (study_key,fixture_key,fixture_revision,league,kickoff,phase,started_at,captured_at,complete,
             reason_code,fixture,observations) VALUES(%s,%s,1,'nba',%s,'closing',%s,%s,true,'complete','{}',%s)
            RETURNING sample_id
        """, (outcome.forward.STUDY, key, TIP, TIP - timedelta(minutes=2), TIP - timedelta(minutes=1),
              jsonb([signal]))).fetchone()["sample_id"]
        connection.execute("""
            INSERT INTO football_notify.basketball_forward_result
            (study_key,fixture_key,fixture_revision,market_id,token_id,contract_digest,sample_id,league,observed_at,
             result,evidence) VALUES(%s,%s,1,'1000','102',%s,%s,'nba',%s,'win',%s)
        """, (outcome.forward.STUDY, key, digest, sample, FINAL, jsonb(evidence)))
        with connection.transaction():
            connection.execute("SET TRANSACTION READ ONLY")
            early = outcome.settle_position(connection, p, as_of=FINAL + timedelta(seconds=1))
            assert early["status"] == "PENDING" and early["score_outcome"] is None
            verified = outcome.settle_position(connection, p, as_of=NOW)
            assert verified["status"] == "WIN" and verified["net_pnl_per_share"] == 0.498
            assert verified["contract_result"]["source"] == "basketball_forward_result"
            assert verified["independent_result"]["recorded_at"] == utc_iso(NOW)
