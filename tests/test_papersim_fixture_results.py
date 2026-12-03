from datetime import UTC, datetime, timedelta

from polymarket_alpha_lab.papersim import fixture_results as results
from polymarket_alpha_lab.papersim.basketball_study.public_data import utc_iso
from polymarket_alpha_lab.papersim.sports_paper_portfolio_store import jsonb
from polymarket_alpha_lab.papersim.sports_settlement import college
from tests.test_sports_paper_runtime_adoption import db as db
from tests.test_sports_paper_runtime_adoption import native as native

TIP = datetime(2026, 11, 24, 18, tzinfo=UTC)
BEFORE = TIP - timedelta(hours=1)
FINAL = TIP + timedelta(hours=2)
FILED = FINAL + timedelta(minutes=10)


def fixture(league="epl"):
    key = "fixture-" + league
    info = {
        "sport": "football" if league == "epl" else "basketball",
        "league": league,
        "id": key,
        "home": "Home",
        "away": "Away",
        "kickoff": utc_iso(TIP),
    }
    return {"id": key, "revision": 1, "kickoff": TIP, "info": info}


def save(con, key, doc):
    con.execute(
        """INSERT INTO football_notify.source_cache(cache_key,payload) VALUES(%s,%s)
                   ON CONFLICT(cache_key) DO UPDATE SET payload=excluded.payload""",
        (key, jsonb(doc)),
    )


def insert_match_result(con, f, score=(2, 1)):
    ref = {
        "fixture_id": "100",
        "team_ids": ["10", "20"],
        "token_id": "9",
        "condition_id": "c",
        "rule": results.FULL_TIME,
        "source_status": "FT",
    }
    con.execute(
        """
        INSERT INTO football_notify.football_forward_contract
        (fixture_key,fixture_revision,market_id,outcome,kickoff,league,fixture_id,team_ids,provider_league_id,
         market_kind,side,condition_id,token_id,rule,source_url,evidence)
        VALUES(%s,1,'m','Home',%s,'epl','100',ARRAY['10','20'],'47','match_winner','home','c','9',%s,'test','{}')
        """,
        (f["id"], TIP, results.FULL_TIME),
    )
    con.execute(
        """
        INSERT INTO football_notify.football_forward_result
        (fixture_key,fixture_revision,market_id,outcome,kickoff,model_version,observed_at,state,won,home_goals,
         away_goals,source_url,evidence)
        VALUES(%s,1,'m','Home',%s,'model',%s,'resolved',false,%s,%s,
               'https://www.fotmob.com/api/data/matchDetails?matchId=100',%s)
        """,
        (f["id"], TIP, FINAL, *score, jsonb(ref)),
    )


def sealed_prematch_and_final(f):
    identity = {"fixture_id": f["id"], "revision": 1, "kickoff": utc_iso(TIP)}
    pre = identity | {
        "basis": "sealed_pregame_research",
        "espn_at": utc_iso(BEFORE),
        "espn_sha256": "c" * 64,
        "recorded_at": utc_iso(FINAL),
    }
    post = identity | {
        "basis": "espn_research_final",
        "league": "epl",
        "espn_league": "eng.1",
        "home": "Home",
        "away": "Away",
        "home_score": 2,
        "away_score": 1,
        "result_scope": results.FULL_TIME,
        "official_event_id": "200",
        "home_id": "7",
        "away_id": "8",
        "scoreboard_sha256": "a" * 64,
        "summary_sha256": "b" * 64,
        "prematch_summary_sha256": "c" * 64,
        "prematch_summary_observed_at": utc_iso(BEFORE),
        "scoreboard_observed_at": utc_iso(FINAL - timedelta(seconds=3)),
        "summary_observed_at": utc_iso(FINAL),
        "observed_at": utc_iso(FINAL),
        "recorded_at": utc_iso(FILED),
    }
    return pre, post


def test_research_result_requires_bound_pregame_evidence_and_file_time(db):
    connect, _ = db
    f = fixture()
    key = (f["id"], f["revision"])
    pre, post = sealed_prematch_and_final(f)
    with connect() as con:
        a = results.RESEARCH_PREFIX + f["id"] + "/1"
        b = results.PREGAME_PREFIX + f["id"] + "/1"
        save(con, a, post)
        assert results.retained_results(con, [f], FILED) == {}
        save(con, b, pre)
        assert results.retained_results(con, [f], FILED - timedelta(seconds=1)) == {}
        match = results.retained_results(con, [f], FILED)[key]
        assert (match["home_score"], match["away_score"], match["basis"], match["research_only"]) == (
            2,
            1,
            "espn_research_final",
            True,
        )
        for change in (
            {"prematch_summary_sha256": "e" * 64},
            {"revision": 2},
            {"home": "Away"},
            {"summary_observed_at": utc_iso(BEFORE)},
            {"home_id": "8"},
            {"home_score": True},
            {"kickoff": utc_iso(TIP + timedelta(days=1))},
        ):
            save(con, a, post | change)
            assert results.retained_results(con, [f], FILED) == {}
        save(con, a, post)
        assert results.retained_results(con, [f | {"revision": 2}], FILED) == {}


def test_football_uses_verified_score_regardless_of_bet_direction_and_flags_conflict(db):
    connect, _ = db
    f = fixture()
    f["info"].update(fixture_id="100", fotmob_home_id="10", fotmob_away_id="20", fotmob_league_id="47")
    key = (f["id"], 1)
    with connect() as con:
        insert_match_result(con, f)
        final = results.retained_results(con, [f], FILED)[key]
        assert (final["basis"], final["home_score"], final["away_score"]) == ("football_forward_final", 2, 1)
        assert results.retained_results(con, [f | {"info": f["info"] | {"fotmob_away_id": "21"}}], FILED) == {}
        assert results.retained_results(con, [f], FINAL - timedelta(microseconds=1)) == {}
        pre, post = sealed_prematch_and_final(f)
        save(con, results.PREGAME_PREFIX + f["id"] + "/1", pre)
        save(con, results.RESEARCH_PREFIX + f["id"] + "/1", post | {"home_score": 3})
        conflict = results.retained_results(con, [f], FILED)[key]
        assert conflict["state"] == "conflict" and "home_score" not in conflict and len(conflict["sources"]) == 2
        save(con, results.RESEARCH_PREFIX + f["id"] + "/1", post)
        assert results.retained_results(con, [f], FILED)[key] == final


def test_nba_scoreboard_without_paper_bet_requires_frozen_home_away_id_and_event(db):
    connect, _ = db
    f = fixture("nba")
    key = (f["id"], 1)
    bound = {
        "id": "50",
        "provider": "espn:nba",
        "state": "scheduled",
        "neutral": False,
        "kickoff": utc_iso(TIP),
        "home_id": "1",
        "away_id": "2",
        "home_code": "ATL",
        "away_code": "BOS",
        "schedule_observed_at": utc_iso(BEFORE),
    }
    f["info"]["basketball_official"] = bound
    game = bound | {"state": "final", "home_score": 98, "away_score": 97}
    cache = {"nba_boards": {"2026-11-24": {"observed_at": utc_iso(FINAL), "fixtures": [game]}}}
    raw = {
        "event_id": "50",
        "neutral": False,
        "started": utc_iso(TIP),
        "final_observed_at": utc_iso(FINAL),
        "home": "ATL",
        "away": "BOS",
        "home_pts": 98,
        "away_pts": 97,
    }
    with connect() as con:
        save(con, "basketball/1", cache | {"nba_final_games": {"50": raw}})
        assert results.retained_results(con, [f], FINAL)[key]["basis"] == "basketball_official_board"
        assert results.retained_results(con, [f], BEFORE) == {}
        save(con, "basketball/1", {"nba_final_games": {"50": raw}})
        assert results.retained_results(con, [f], FINAL)[key]["basis"] == "nba_retained_final"
        save(con, "basketball/1", cache | {"nba_final_games": {"50": raw | {"home_pts": 101}}})
        assert results.retained_results(con, [f], FINAL)[key]["state"] == "conflict"
        for change in ({"id": "60"}, {"home_id": "3"}, {"kickoff": utc_iso(TIP + timedelta(days=1))}):
            save(
                con,
                "basketball/1",
                {"nba_boards": {"day": {"observed_at": utc_iso(FINAL), "fixtures": [game | change]}}},
            )
            assert results.retained_results(con, [f], FILED) == {}


def test_college_result_uses_frozen_revision_team_ids_and_correction_time_without_pricing(db):
    connect, _ = db
    f = fixture("cwbb")
    key = (f["id"], 1)
    original = {
        "id": "45",
        "state": "final",
        "home_score": 56,
        "away_score": 65,
        "home_id": "10",
        "away_id": "20",
        "provider_home_id": "10",
        "observed_at": utc_iso(FINAL),
        "source": results.ESPN_BASKETBALL + "womens-college-basketball/scoreboard?dates=20261124",
    }
    corrected = original | {
        "away_score": 64,
        "observed_at": utc_iso(FILED),
        "previous_official_results": [original],
    }
    with connect() as con:
        con.execute(
            """INSERT INTO football_notify.college_basketball_forecast
            (model_version,fixture_key,revision,league,kickoff,observed_at,official_id,home_id,away_id,neutral,
             ratings_through,home_probability,source_url,result)
            VALUES(%s,%s,1,'cwbb',%s,%s,'45','10','20',false,%s,0.5,'test',%s)""",
            (college.VERSION, f["id"], TIP, BEFORE, TIP.date() - timedelta(days=2), jsonb(corrected)),
        )
        assert results.retained_results(con, [f], FINAL - timedelta(seconds=1)) == {}
        assert results.retained_results(con, [f], FINAL)[key]["away_score"] == 65
        assert results.retained_results(con, [f], FILED)[key]["away_score"] == 64
        assert results.retained_results(con, [f | {"revision": 2}], FILED) == {}
        con.execute(
            "UPDATE football_notify.college_basketball_forecast SET result=%s",
            (jsonb(original | {"away_id": "25"}),),
        )
        assert results.retained_results(con, [f], FILED) == {}


def test_archived_college_final_rechecks_pregame_identity_time_neutral_and_unique_match():
    from copy import deepcopy
    from hashlib import sha256

    from polymarket_alpha_lab.papersim.basketball_scan import college_result_archive

    f = fixture("cbb")
    f["info"].update(home="Northern Eagles", away="Southern Bulls")
    f.update(first_seen=BEFORE - timedelta(minutes=4), last_seen=BEFORE)
    key = (f["id"], 1)

    def event(final):
        kind = (
            {"name": "STATUS_FINAL", "state": "post", "completed": True}
            if final
            else {"name": "STATUS_SCHEDULED", "state": "pre", "completed": False}
        )
        status = {"type": kind, "period": 2 if final else 0}
        members = []
        for side, tid, school, mascot, score in (
            ("home", "11", "Southern", "Bulls", "59"),
            ("away", "22", "Northern", "Eagles", "70"),
        ):
            team = {
                "id": tid,
                "displayName": school + " " + mascot,
                "shortDisplayName": school,
                "location": school,
                "name": mascot,
                "abbreviation": school[:3],
            }
            members.append({"homeAway": side, "id": tid, "team": team, "score": score if final else None})
        match = {"id": "80", "date": utc_iso(TIP), "neutralSite": True, "status": status, "competitors": members}
        return {
            "id": "80",
            "date": utc_iso(TIP),
            "status": status,
            "season": {"year": college.SEASON, "type": 2},
            "competitions": [match],
        }

    class Archive:
        def __init__(self, before, after):
            self.payloads = []
            self.versions = []
            for time, case in ((BEFORE, before), (FINAL, after)):
                if case is None:
                    continue
                hs = sha256(str(case).encode()).hexdigest()
                ref = {
                    "sha256": hs,
                    "receipt_sha256": sha256(hs.encode()).hexdigest(),
                    "received_at": utc_iso(time),
                }
                self.versions.append((ref, {}))
                self.payloads.append({"leagues": [{"slug": "mens-college-basketball"}], "events": case})

        def by_request(self, request, start, end):
            if "dates=20261124" not in request["url"]:
                return []
            self.request = request
            return [
                pair for pair in self.versions if start <= datetime.fromisoformat(pair[0]["received_at"]) < end
            ]

        def response(self, ref):
            index = next(i for i, (candidate, _) in enumerate(self.versions) if candidate == ref)
            return {"request": self.request}, self.payloads[index]

    pre, post = event(False), event(True)

    def read(a, b, when=FILED):
        return college_result_archive.scores(Archive(a, b), {key: f}, when)

    (matched,) = read([pre], [post])
    assert matched[0] == key and matched[1]["neutral"] is True
    assert (matched[1]["home_id"], matched[1]["home_score"], matched[1]["away_score"]) == ("22", 70, 59)
    assert matched[2]["pregame_sha256"] != matched[2]["final_sha256"]
    assert read(None, [post]) == [] and read([pre], [post], TIP) == []

    class DamagedArchive(Archive):
        def response(self, ref):
            raise ValueError("digest mismatch")

    errors = []
    assert college_result_archive.scores(DamagedArchive([pre], [post]), {key: f}, FILED, errors=errors) == []
    assert errors == [
        {
            "source": "college_scoreboard_archive",
            "reason": "archive_invalid",
            "fixture_id": key[0],
            "revision": key[1],
        }
    ]
    other = deepcopy(post)
    other["id"] = other["competitions"][0]["id"] = "81"
    assert read([pre], [other]) == [] and read([pre], [post, other]) == []
    swapped = deepcopy(post)
    swapped["competitions"][0]["neutralSite"] = False
    assert read([pre], [swapped]) == []
    changed = deepcopy(post)
    changed["competitions"][0]["competitors"][0].update(id="31")
    changed["competitions"][0]["competitors"][0]["team"]["id"] = "31"
    assert read([pre], [changed]) == []


def test_isolated_database_never_reads_production_archive_but_verified_archive_errors_stay_visible(
    db, monkeypatch, tmp_path
):
    from polymarket_alpha_lab.papersim.basketball_scan import (
        college_result_archive as archive,
    )

    f = fixture("cwbb") | {"first_seen": BEFORE, "last_seen": BEFORE}
    key = (f["id"], 1)
    connect, _ = db
    with connect() as con:

        def unexpected_connection(*args):
            raise AssertionError("isolated fixture must not connect to the live archive")

        monkeypatch.setattr(archive, "connect_managed", unexpected_connection)
        errors = []
        assert results.retained_results(con, [f], FILED, errors=errors) == {} and errors == []
        monkeypatch.setattr(archive, "_registered_caller", lambda con: True)
        monkeypatch.setenv("PAL_PREDICTION_STUDY_ROOT", str(tmp_path / "absent"))
        answer = results.retained_results(con, [f], FILED, errors=errors)[key]
        assert answer["state"] == "archive_unavailable" and "home_score" not in answer
        assert errors == answer["source_issues"]

        proof = {
            "id": "45",
            "state": "final",
            "home_score": 66,
            "away_score": 65,
            "home_id": "10",
            "away_id": "20",
            "provider_home_id": "10",
            "observed_at": utc_iso(FINAL),
            "source": results.ESPN_BASKETBALL + "womens-college-basketball/scoreboard?dates=20261124",
            "previous_official_results": None,
        }
        con.execute(
            """INSERT INTO football_notify.college_basketball_forecast
            (model_version,fixture_key,revision,league,kickoff,observed_at,official_id,home_id,away_id,neutral,
             ratings_through,home_probability,source_url,result)
            VALUES(%s,%s,1,'cwbb',%s,%s,'45','10','20',false,%s,0.5,'test',%s)""",
            (college.VERSION, f["id"], TIP, BEFORE, TIP.date() - timedelta(days=2), jsonb(proof)),
        )
        assert results.retained_results(con, [f], FILED)[key]["state"] == "final"
        assert results.retained_results(con, [f], FILED)[key]["source_issues"] == errors

        soccer = fixture()
        save(con, results.RESEARCH_PREFIX + soccer["id"] + "/1", None)
        save(con, results.PREGAME_PREFIX + soccer["id"] + "/1", ["incorrect format"])
        assert len(results.retained_results(con, [f, soccer], FILED)) == 1
