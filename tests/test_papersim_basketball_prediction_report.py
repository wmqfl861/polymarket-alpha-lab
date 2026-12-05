from datetime import UTC, date, datetime, timedelta

import pytest

from polymarket_alpha_lab.papersim.basketball_scan import college_prediction_gaps as gaps, models, prediction_report as report
from polymarket_alpha_lab.papersim.basketball_study.public_data import utc_iso
from polymarket_alpha_lab.papersim.sports_paper_portfolio_store import jsonb
from polymarket_alpha_lab.papersim.sports_settlement import basketball, college
from polymarket_alpha_lab.papersim.sports_settlement.models import quote
from tests.test_sports_paper_runtime_adoption import db as db, native as native


NOW = datetime(2026, 11, 25, 16, tzinfo=UTC)
TIP = NOW + timedelta(hours=1)


def fixture(league):
    return {"id": "fixture-" + league, "sport": "basketball", "league": league, "kickoff": utc_iso(TIP),
            "state": "scheduled", "home": "home", "away": "away", "model_status": "research_only"}


def model_fixture(league):
    info = fixture(league)
    official = {"kickoff": info["kickoff"], "id": "12", "provider": "espn:nba" if league == "nba" else "euroleague",
                "home_id": "1", "away_id": "2", "state": "scheduled"}
    info["basketball_official"] = official
    if league == "nba":
        info["model"] = models.model_document(info, official, models.NBA_VERSION, {
            "variant_names": list(models.nba_model.VARIANT_NAMES),
            "distributions": [[2, 12, 210, 14]] * len(models.nba_model.VARIANT_NAMES)}, NOW)
        info["nba_ratings_model"] = models.model_document(info, official, models.NBA_RATINGS_VERSION, {
            "variant_names": list(models.ratings.VARIANT_NAMES),
            "distributions": [[3, 12, 215, 14]] * len(models.ratings.VARIANT_NAMES),
            "input_cutoff": utc_iso(NOW - timedelta(hours=2)), "input_sha256": "1" * 64}, NOW)
    else:
        info["model"] = models.model_document(info, official, models.EURO_VERSION, {
            "variant_names": ["baseline", "registered-candidate"], "moneyline": [.40, .64],
            "distributions": [[1, 11, 175, 16], [2, 12, 176, 18]]}, NOW)
    return info


def test_registered_nba_models_survive_a_no_recommendation_and_use_real_total_lines_only():
    info = model_fixture("nba")
    market = {"market_id": "123", "condition_id": "0x" + "a" * 64, "market_kind": "total", "line": 217.5,
              "team_side": None, "settlement_scope": basketball.EXPLICIT_OT, "contract_digest": "b" * 64,
              "fixture_key": info["id"], "kickoff": info["kickoff"], "direct_contract_verified": True,
              "direct_contract_observed_at": utc_iso(NOW)}
    info["basketball_contracts"] = [market, market | {"line": 218.5, "direct_contract_verified": False},
                                    market | {"line": 220.5, "fixture_key": "another-game"}]
    result = report.basketball_predictions(info, as_of=NOW)
    assert result["reason"] == "research_only" and len(result["models"]) == 2
    assert result["probabilities"] == result["models"][1]["probabilities"]
    for row, document in zip(result["models"], (info["model"], info["nba_ratings_model"]), strict=True):
        expected = quote(document, "match_winner", None, "home")["model_median"]
        assert row["probabilities"] == pytest.approx({"home": expected, "away": 1 - expected})
        assert [item["line"] for item in row["totals"]] == [217.5]
        assert row["totals"][0]["over"] == quote(document, "total", 217.5, "over")["model_median"]


def test_euro_candidate_and_pregame_time_and_digest_validation():
    info = model_fixture("euroleague")
    assert report.basketball_predictions(info, as_of=NOW)["probabilities"] == {"home": .64, "away": .36}
    assert report.basketball_predictions(info, as_of=NOW - timedelta(seconds=1))["reason"] == "model_observed_time_invalid"
    assert report.basketball_predictions(info, as_of=TIP)["reason"] == "fixture_not_pregame"
    info["model"]["sha256"] = "a" * 64
    assert report.basketball_predictions(info, as_of=NOW)["probabilities"] == {}


@pytest.mark.parametrize(("league", "provider"), [
    ("bkligend", "acb"), ("bkseriea", "legabasket"), ("bkfr1", "chorale-roanne"),
    ("bkfr2", "stade-rochelais"), ("bkcl", "fiba-bcl"),
])
def test_registered_european_calendar_is_reported_when_model_fixture_is_unverified(league, provider):
    info = fixture(league) | {"reason": "independent_provider_unavailable"}
    result = report.basketball_predictions(info, as_of=NOW)
    assert result["probabilities"] == {} and result["models"] == []
    assert result["reason"] == "independent_fixture_missing"
    assert result["evidence"] == {
        "registered_calendar_provider": provider,
        "required_model_inputs": ["verified_fixture_and_teams", "verified_home_or_neutral_venue",
                                  "pregame_history_bound_to_same_teams"],
        "scan_reason": "independent_provider_unavailable",
    }


def test_college_requires_exact_fixture_and_recent_ratings_without_substituting_market_odds():
    info = fixture("cwbb")
    frozen = {"model_version": college.VERSION, "fixture_key": info["id"], "league": "cwbb", "kickoff": TIP,
              "observed_at": NOW, "official_id": "10", "home_id": "1", "away_id": "2", "neutral": True,
              "ratings_through": date(2026, 11, 23), "home_probability": .64}
    assert report.basketball_predictions(info, as_of=NOW, college_forecast=frozen)["probabilities"] == {"home": .64, "away": .36}
    for change in ({"fixture_key": "other"}, {"home_id": "2"}, {"ratings_through": date(2026, 11, 24)},
                   {"ratings_through": date(2026, 11, 21)}, {"observed_at": NOW + timedelta(seconds=2)}):
        assert report.basketball_predictions(info, as_of=NOW, college_forecast=frozen | change)["probabilities"] == {}
    assert report.basketball_predictions(info, as_of=NOW)["reason"] == "college_forecast_missing"


def test_college_scoreboard_joins_verified_school_abbreviation_and_mascot_on_the_same_team():
    from polymarket_alpha_lab.papersim.sports_settlement import college_forward

    def competitor(side, team_id, school, abbr, nickname):
        return {"id": team_id, "homeAway": side,
                "team": {"id": team_id, "location": school, "name": nickname, "abbreviation": abbr,
                         "shortDisplayName": school, "displayName": f"{school} {nickname}"}}

    status = {"type": {"name": "STATUS_SCHEDULED", "state": "pre", "completed": False}}
    comp = {"id": "80", "date": utc_iso(TIP), "neutralSite": False, "status": status,
            "competitors": [competitor("home", "11", "Long Island", "LIU", "Sharks"),
                            competitor("away", "22", "UNC Wilmington", "UNCW", "Seahawks")]}
    raw = {"leagues": [{"slug": "mens-college-basketball"}],
           "events": [{"id": comp["id"], "date": comp["date"], "status": status,
                       "season": {"year": college.SEASON, "type": 2}, "competitions": [comp]}]}
    day = college.season_day(TIP)
    board = college_forward.parse_scoreboard("cbb", day, "scoreboard", raw, NOW, limit=1000)
    games = {"80": (board["games"]["80"], board)}
    info = {"league": "cbb", "home": "LIU Sharks", "away": "UNCW Seahawks"}
    assert college_forward._matching_fixture(info, games, TIP)["home_id"] == "11"
    assert college_forward._matching_fixture(info | {"home": "UNCW Sharks"}, games, TIP) is None
    assert college_forward._matching_fixture(info, games, TIP + timedelta(minutes=1)) is None
    assert college_forward._matching_fixture(info, games | {"81": games["80"]}, TIP) is None


def test_college_readback_reprices_no_games_and_keeps_forecasts_and_fixture_gaps_distinct(db):
    connect, _ = db
    rows = []
    for name in ("modeled", "waiting", "other-revision"):
        info = fixture("cwbb") | {"id": name}
        rows.append({"id": name, "revision": 1, "kickoff": TIP, "info": info})
    seed = {"version": college.VERSION, "registered_at": utc_iso(NOW - timedelta(days=4)),
            "leagues": {"cwbb": {"through": str(college.SEED_THROUGH), "ratings": {"1": [0, 7], "2": [0, 7]}}}}
    gap = {"fixture_key": "waiting", "revision": 1, "kickoff": utc_iso(TIP), "league": "cwbb",
           "reason": "team_history_sparse"}
    diagnostic = {"model_version": college.VERSION, "observed_at": utc_iso(NOW),
                  "forecast_gaps": [gap, gap | {"fixture_key": "other-revision", "revision": 2}]}
    with connect() as connection:
        for key, payload in ((college.KEY, seed), (report.LATEST_COLLEGE, diagnostic)):
            connection.execute("INSERT INTO football_notify.source_cache(cache_key,payload) VALUES(%s,%s)",
                               (key, jsonb(payload)))
        # Retain a future correction that was unavailable at NOW. A gap in day 23 must leave the old forecast intact.
        for day in (21, 22, 23):
            observed = NOW + timedelta(minutes=1) if day == 23 else NOW - timedelta(days=1)
            connection.execute("INSERT INTO football_notify.college_basketball_day VALUES(%s,%s,%s,%s)",
                               ("cwbb", date(2026, 11, day), observed, jsonb([[utc_iso(NOW.replace(day=day)),
                                                                                "1", "2", True, 85, 60]])))
        connection.execute("""
            INSERT INTO football_notify.college_basketball_forecast
            (model_version,fixture_key,revision,league,kickoff,observed_at,official_id,home_id,away_id,
             neutral,ratings_through,home_probability,source_url)
            VALUES(%s,'modeled',1,'cwbb',%s,%s,'10','1','2',true,%s,0.5,'public-test')
            """, (college.VERSION, TIP, NOW - timedelta(days=3), college.SEED_THROUGH))
        frozen = report.college_forecasts(connection, rows, NOW)
        assert frozen["modeled"]["home_probability"] == .5
        assert report.basketball_predictions(rows[0]["info"], as_of=NOW, college_forecast=frozen["modeled"])["probabilities"] == {}
        assert report.college_focus_inputs(connection, rows, NOW) == {}
        later = NOW + timedelta(minutes=2)
        current = report.college_forecasts(connection, rows, later)
        assert current["modeled"]["source"] == "registered_model_current_ratings"
        assert current["modeled"]["home_probability"] > .5
        assert current["modeled"]["ratings_through"] == date(2026, 11, 23)
        assert current["modeled"]["observed_at"] == NOW + timedelta(minutes=1)
        assert report.college_forecasts(connection, rows, later + timedelta(minutes=2)) == current
        assert "other-revision" not in current
        assert report.basketball_predictions(rows[1]["info"], as_of=later, college_forecast=current["waiting"])["reason"] == "team_history_sparse"
        assert connection.execute("SELECT home_probability FROM football_notify.college_basketball_forecast").fetchone()["home_probability"] == .5
        assert report.college_focus_inputs(connection, rows, later) == {"modeled": {
            "official_id": "10", "home_id": "1", "away_id": "2", "neutral": True, "model_version": college.VERSION,
            "home_probability": current["modeled"]["home_probability"], "ratings_through": date(2026, 11, 23),
            "model_observed_at": NOW + timedelta(minutes=1), "source_url": "public-test",
        }}
        connection.execute("UPDATE football_notify.college_basketball_forecast SET result=%s", (jsonb({"state": "final"}),))
        assert report.college_focus_inputs(connection, rows, later) == {}


def test_college_focus_requires_the_same_scheduled_fixture_teams_and_pregame_scoreboard(monkeypatch):
    info = fixture("cbb")
    row = {"id": info["id"], "revision": 2, "kickoff": TIP, "info": info}
    board = {"source": "retained-public-board", "sha256": "a" * 64, "receipt_sha256": "b" * 64, "received_at": utc_iso(NOW)}
    evidence = {"official_id": "11", "official_home_id": "3", "official_away_id": "5", "scoreboards": [board]}
    saved = {"fixture_key": row["id"], "revision": 2, "kickoff": TIP, "league": "cbb", "model_version": college.VERSION,
             "ratings_through": "2026-11-23", "observed_at": NOW, "checked_at": NOW, "valid_until": TIP,
             "official_id": "11", "home_id": "3", "away_id": "5", "neutral": False, "home_probability": .66,
             "source": "registered_model_sealed_scoreboard", "evidence": evidence}
    db_rows = {row["id"]: saved}
    monkeypatch.setattr(report, "college_forecasts", lambda _db, fixtures, _as_of, *, pending_only:
                        db_rows if pending_only and fixtures else {})
    assert report.college_focus_inputs(None, [row], NOW)[row["id"]]["source_url"] == board["source"]
    for change in ({"revision": 1}, {"fixture_key": "other"}, {"home_id": "7"}, {"neutral": None},
                   {"observed_at": NOW + timedelta(seconds=1)}, {"valid_until": NOW}, {"home_probability": 1},
                   {"source": "market_reference"}, {"source_url": "different-board"}, {"evidence": {}},
                   {"evidence": evidence | {"scoreboards": [board | {"received_at": utc_iso(TIP)}]}}):
        db_rows[row["id"]] = saved | change
        assert report.college_focus_inputs(None, [row], NOW) == {}
    db_rows[row["id"]] = saved | {"evidence": evidence | {"scoreboards": [board, board | {"source": "other-public-board"}]}}
    assert report.college_focus_inputs(None, [row], NOW)[row["id"]]["source_url"] is None
    assert report.college_focus_inputs(None, [row | {"info": info | {"state": "cancelled"}}], NOW) == {}
    assert report.college_focus_inputs(None, [row], TIP) == {}


def test_natural_scan_exposes_per_fixture_gap_then_sealed_recheck_expires_at_original_revision(db, monkeypatch):
    from polymarket_alpha_lab.papersim.basketball_study.cache import save_cache
    from polymarket_alpha_lab.papersim.football_scan.service import replace_fixture
    from polymarket_alpha_lab.papersim.sports_settlement import college_forward, database

    connect, _ = db
    with connect() as connection:
        connection.execute("SET search_path = football_notify, pg_catalog")
        now = database.db_now(connection)
        tip = now + timedelta(hours=2)
        day = college.season_day(tip)
        through = college.season_day(now) - timedelta(days=2)
        info = {"id": "college-gap-test", "league": "cbb", "sport": "basketball", "home": "North Eagles",
                "away": "South Bulls", "state": "scheduled", "watch": False, "kickoff": utc_iso(tip)}
        match = {"id": "90", "home_id": "101", "away_id": "102", "kickoff": info["kickoff"], "state": "scheduled",
                 "neutral": False, "home_names": [info["home"]], "away_names": [info["away"]]}
        board = {"url": "scoreboard", "observed_at": now - timedelta(minutes=2), "invalid_days": set(), "games": {"90": match}}
        registry = {"version": college.VERSION, "registered_at": utc_iso(now - timedelta(days=4)),
                    "leagues": {lg: {"through": through.isoformat(), "ratings": {"101": [0, 6], "102": [0, 4]}}
                                for lg in college.LEAGUES}}
        save_cache(connection, college.KEY, registry)
        replace_fixture(connection, info, tip, now)
        monkeypatch.setattr(college, "SEED_THROUGH", through)
        monkeypatch.setattr(college_forward, "board", lambda league, date_, clock, deadline:
                            board if league == "cbb" and date_ == day else board | {"games": {}})
        natural = college_forward.collect(connection, now=now)
        assert natural["gaps"] == {"team_history_sparse": 1}
        assert natural["forecast_gaps"] == [{"fixture_key": info["id"], "revision": 1, "league": "cbb",
                                             "kickoff": info["kickoff"], "reason": "team_history_sparse"}]
        refs = {("cbb", day): {"sha256": "a" * 64, "receipt_sha256": "b" * 64, "received_at": utc_iso(board["observed_at"])}}
        monkeypatch.setattr(gaps, "_sealed_scoreboards", lambda *_: ({("cbb", day): board}, refs))
        [evidence] = gaps.refresh(connection, None, now, hours=24, persist=True)
        assert evidence["reason"] == "team_history_sparse"
        assert evidence["evidence"]["rated_games"] == {"home": 6, "away": 4}
        row = {"id": info["id"], "revision": 1, "info": info, "kickoff": tip}
        saved = report.college_forecasts(connection, [row], now)
        assert saved[row["id"]]["evidence"]["scoreboards"] == [refs["cbb", day]]
        expired = report.college_forecasts(connection, [row], now + database.FIXTURE_FRESHNESS)[row["id"]]
        assert expired["reason"] == "college_diagnostic_refresh_due" and expired["last_evidence"]["reason"] == "team_history_sparse"
        assert report.college_forecasts(connection, [row | {"revision": 2}], now) == {}


def test_periodic_diagnostic_budget_and_throttle_leave_other_business_records_usable(db, tmp_path, monkeypatch):
    from subprocess import TimeoutExpired

    connect, _ = db
    study = tmp_path / "local-study"
    private = study / ".local" / "postgres"
    with connect() as connection:
        now = gaps.database.db_now(connection)
        assert gaps.maintain(connection, now, study_root=study)["state"] == "study_unavailable"
        assert gaps.maintain(connection, now, study_root=study)["state"] == "not_due"
        private.mkdir(parents=True)
        (private / "instance.json").write_text("{}")
        def interrupted(*args, **kwargs):
            assert 0 < kwargs["timeout"] <= 0.2
            raise TimeoutExpired("college_diagnostics", kwargs["timeout"])

        monkeypatch.setattr(gaps.subprocess, "run", interrupted)
        next_tick = now + gaps.INTERVAL
        assert gaps.maintain(connection, next_tick, budget_seconds=.2, study_root=study)["state"] == "time_budget"
        assert gaps.maintain(connection, next_tick, study_root=study)["state"] == "not_due"
        assert connection.execute("SELECT 1 AS ok").fetchone()["ok"] == 1
