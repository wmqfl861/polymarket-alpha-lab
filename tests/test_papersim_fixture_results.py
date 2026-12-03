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

    def cancel(source):
        stopped = deepcopy(source)
        status = {"period": 0, "type": {"name": "STATUS_CANCELED", "state": "post", "completed": False}}
        stopped["status"] = stopped["competitions"][0]["status"] = status
        return stopped

    cancelled = cancel(pre)
    (terminal,) = read([cancelled], [cancelled])
    assert terminal[1]["state"] == "cancelled" and terminal[1]["home_score"] is None
    assert read([cancelled], [post]) == []
    assert read([cancelled], [cancelled], TIP) == []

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


def ongoing_fixture_evidence(connection, fixture):
    import base64
    import gzip
    import json
    from hashlib import sha256

    from polymarket_alpha_lab.papersim import espn_fixture_results as ongoing
    from polymarket_alpha_lab.papersim.basketball_study.public_data import (
        document_digest,
    )

    def save_wire(value):
        raw = json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode()
        digest = sha256(raw).hexdigest()
        save(
            connection,
            ongoing.WIRE_PREFIX + digest,
            {
                "encoding": "gzip+base64",
                "bytes": len(raw),
                "sha256": digest,
                "body": base64.b64encode(gzip.compress(raw, mtime=0)).decode(),
            },
        )
        return digest, len(raw)

    def save_observation(form, route, value, at):
        wire, size = save_wire(value)
        endpoint = f"https://site.api.espn.com/apis/site/v2/sports/soccer/eng.1/{route}?"
        query = "event=200" if route == "summary" else "dates=20261124&limit=100"
        receipt, _ = save_wire(
            {
                "url": endpoint + query,
                "bytes": size,
                "sha256": wire,
                "requested_at": utc_iso(at - timedelta(microseconds=3)),
                "received_at": utc_iso(at),
            }
        )
        form.update(
            {route + "_sha256": wire, route + "_receipt_sha256": receipt, route + "_observed_at": utc_iso(at)}
        )

    identity = {
        "fixture_id": fixture["id"],
        "revision": 1,
        "league": "epl",
        "kickoff": utc_iso(TIP),
        "home": "Home",
        "away": "Away",
        "espn_league": "eng.1",
        "espn_league_id": "700",
        "official_event_id": "200",
        "home_id": "7",
        "away_id": "8",
    }
    league = {
        "id": "700",
        "slug": "eng.1",
        "uid": "s:600~l:700",
        "name": "English Premier League",
        "isTournament": False,
    }
    uid = "s:600~l:700~e:200"
    pre = identity | {"basis": "espn_research_binding", "recorded_at": utc_iso(BEFORE + timedelta(minutes=1))}
    post = identity | {
        "basis": "espn_research_final",
        "research_only": True,
        "result_scope": results.FULL_TIME,
        "home_score": 2,
        "away_score": 1,
        "observed_at": utc_iso(FINAL),
        "recorded_at": utc_iso(FILED),
    }
    for form, at, final in ((pre, BEFORE, False), (post, FINAL, True)):
        typ = (
            {
                "id": "28",
                "name": "STATUS_FULL_TIME",
                "state": "post",
                "completed": True,
                "detail": "FT",
                "shortDetail": "FT",
            }
            if final
            else {
                "id": "1",
                "name": "STATUS_SCHEDULED",
                "state": "pre",
                "completed": False,
                "detail": "Scheduled",
                "shortDetail": "Scheduled",
            }
        )
        status = {"type": typ, "period": 2 if final else 0}
        sides = []
        for orientation, tid, school, goals in (("home", "7", "Home", 2), ("away", "8", "Away", 1)):
            sides.append(
                {
                    "id": tid,
                    "homeAway": orientation,
                    "score": str(goals if final else 0),
                    "team": {
                        "id": tid,
                        "displayName": school,
                        "name": school,
                        "shortDisplayName": school,
                        "abbreviation": school.upper(),
                    },
                }
            )
        competition = {
            "id": "200",
            "uid": uid + "~c:200",
            "timeValid": True,
            "date": utc_iso(TIP),
            "neutralSite": False,
            "status": status,
            "competitors": sides,
        }
        event = {
            "id": "200",
            "uid": uid,
            "date": utc_iso(TIP),
            "status": status,
            "competitions": [competition],
            "season": {"type": 1, "year": 2026},
        }
        summary = {
            "format": {"regulation": {"periods": 2, "clock": 2700, "slug": "half"}},
            "header": {
                "timeValid": True,
                "id": "200",
                "uid": uid,
                "league": league,
                "competitions": [competition],
                "season": {"type": 1, "year": 2026},
            },
        }
        save_observation(form, "scoreboard", {"leagues": [league], "events": [event]}, at - timedelta(seconds=2))
        save_observation(form, "summary", summary, at)
    post["binding_sha256"] = document_digest(pre)
    base = f"/{fixture['id']}/1"
    save(connection, ongoing.PREFIX + "binding" + base, pre)
    save(connection, ongoing.PREFIX + "verified" + base, post)
    return pre, post


def test_ongoing_espn_final_requires_original_wire_and_binding_and_retains_manual_path(db):
    from polymarket_alpha_lab.papersim import espn_fixture_results as ongoing

    connect, _ = db
    f = fixture()
    key = (f["id"], 1)
    suffix = "/" + f["id"] + "/1"
    with connect() as con:
        pre, post = ongoing_fixture_evidence(con, f)
        final = results.retained_results(con, [f], FILED)[key]
        assert final["state"] == "final" and (final["home_score"], final["away_score"]) == (2, 1)
        assert final["binding_sha256"] == post["binding_sha256"] and final["research_only"] is True
        before = results.retained_results(con, [f], FILED - timedelta(microseconds=1))[key]
        assert before["state"] == "no_verified_final" and "home_score" not in before
        for change in (
            {"away_score": 8},
            {"home_id": "9"},
            {"espn_league_id": "740"},
            {"binding_sha256": "f" * 64},
            {"scoreboard_observed_at": utc_iso(BEFORE)},
            {"revision": 2},
        ):
            save(con, ongoing.PREFIX + "verified" + suffix, post | change)
            bad = results.retained_results(con, [f], FILED)[key]
            assert bad["state"] == "conflict" and "home_score" not in bad
        save(con, ongoing.PREFIX + "verified" + suffix, post)
        save(
            con,
            ongoing.WIRE_PREFIX + pre["summary_sha256"],
            {"encoding": "gzip+base64", "sha256": pre["summary_sha256"], "bytes": 999, "body": "bad base64"},
        )
        assert results.retained_results(con, [f], FILED)[key]["state"] == "conflict"


def test_ongoing_espn_status_reports_source_failures_and_progress_only_in_the_two_leagues(db):
    from polymarket_alpha_lab.papersim import espn_fixture_results as ongoing

    connect, _ = db
    f = fixture()
    key = (f["id"], 1)
    la = f | {"id": "other", "info": f["info"] | {"id": "other", "league": "lal"}}
    unrelated = f | {"id": "third", "info": f["info"] | {"id": "third", "league": "bun"}}
    stub = {
        "fixture_id": f["id"],
        "revision": 1,
        "kickoff": utc_iso(TIP),
        "league": "epl",
        "home": "Home",
        "away": "Away",
        "observed_at": utc_iso(FINAL),
        "recorded_at": utc_iso(FILED),
        "home_score": 9,
        "away_score": 9,
    }
    status_key = ongoing.PREFIX + "status/" + f["id"] + "/1"
    with connect() as con:
        for state in (
            "scheduled",
            "in_progress",
            "postponed",
            "cancelled",
            "no_binding",
            "source_failure",
            "conflict",
            "final",
        ):
            save(con, status_key, stub | {"state": state})
            result = results.retained_results(con, [f], FILED)[key]
            assert result["state"] == ("no_verified_final" if state == "final" else state)
            assert result["description"] and "home_score" not in result
        assert results.retained_results(con, [f], FILED - timedelta(seconds=1)) == {}
        save(con, status_key, stub | {"home": "wrong", "state": "in_progress"})
        assert results.retained_results(con, [f], FILED)[key]["state"] == "conflict"
        save(
            con,
            ongoing.PREFIX + "source-pause",
            {
                "state": "paused",
                "reason": "http_refused",
                "scope": "epl_lal_espn_research_finals",
                "observed_at": utc_iso(FINAL),
                "recorded_at": utc_iso(FILED),
                "http_status": 403,
            },
        )
        out = results.retained_results(con, [la, unrelated], FILED)
        assert set(out) == {("other", 1)} and out["other", 1]["state"] == "source_failure"
        assert out["other", 1]["http_status"] == 403


def test_upcoming_espn_tracking_reads_only_visible_pregame_status_and_binding(db):
    from polymarket_alpha_lab.papersim import espn_fixture_results as ongoing
    from polymarket_alpha_lab.papersim.basketball_study.public_data import document_digest

    connect, _ = db
    f = fixture() | {"first_seen": BEFORE - timedelta(days=1)}
    key = (f["id"], 1)
    suffix = f"/{f['id']}/1"
    future = f | {"id": "seen-later", "first_seen": TIP, "info": f["info"] | {"id": "seen-later"}}
    unrelated = f | {"id": "untracked", "info": f["info"] | {"id": "untracked", "league": "bun"}}
    with connect() as con:
        pre, _ = ongoing_fixture_evidence(con, f)
        stamp = BEFORE + timedelta(minutes=2)
        scheduled = results._instant(pre["recorded_at"])
        assert scheduled < stamp < TIP
        absent = ongoing.upcoming_status(con, [f], BEFORE)[key]
        assert absent["binding_state"] == "awaiting_binding" and "official_id" not in absent
        track = ongoing.upcoming_status(con, [f, unrelated, future], stamp)
        assert list(track) == [key] and track[key]["state"] == "not_started"
        assert track[key]["binding_state"] == "bound" and track[key]["collection_state"] == "scheduled"
        assert (
            "home_score" not in track[key]
            and "away_score" not in track[key]
            and track[key]["official_id"] == "200"
        )
        doc = {k: pre[k] for k in ("fixture_id", "revision", "kickoff", "league", "home", "away")}
        postpone = doc | {
            "state": "postponed",
            "reason": "schedule_changed",
            "observed_at": utc_iso(stamp),
            "recorded_at": utc_iso(stamp),
            "home_score": 8,
            "away_score": 9,
        }
        historical = (
            ongoing.PREFIX + "status-history" + suffix + "/" + utc_iso(stamp) + "/" + document_digest(postpone)
        )
        save(con, historical, postpone)
        save(
            con,
            ongoing.PREFIX + "status" + suffix,
            doc | {"state": "in_progress", "observed_at": utc_iso(TIP), "recorded_at": utc_iso(TIP)},
        )
        track = ongoing.upcoming_status(con, [f], stamp)[key]
        assert (
            track["collection_state"] == "postponed"
            and track["binding_state"] == "bound"
            and "home_score" not in track
        )
        assert ongoing.upcoming_status(con, [f], TIP) == {}
        save(
            con,
            ongoing.PREFIX + "source-pause",
            {
                "state": "paused",
                "reason": "html_response",
                "scope": "epl_lal_espn_research_finals",
                "observed_at": utc_iso(BEFORE),
                "recorded_at": utc_iso(BEFORE),
                "http_status": 200,
            },
        )
        assert ongoing.upcoming_status(con, [f], BEFORE)[key]["collection_state"] == "source_failure"
        save(con, ongoing.PREFIX + "binding" + suffix, pre | {"home": "wrong"})
        assert ongoing.upcoming_status(con, [f], stamp)[key]["collection_state"] == "conflict"


def test_score_reader_hawaii_apostrophes_keep_exact_tip_both_teams_and_uniqueness():
    from polymarket_alpha_lab.papersim.basketball_scan import college_result_archive as archive

    f = fixture("cbb")
    f["info"].update(home="San Diego Toreros", away="Hawaii Rainbow Warriors")
    event = {
        "id": "51",
        "kickoff": utc_iso(TIP),
        "home_id": "1",
        "away_id": "2",
        "state": "final",
        "neutral": False,
        "home_names": ["San Diego Toreros"],
        "away_names": ["Hawai'i Rainbow Warriors"],
    }
    for rendered in ("Hawai'i", "Hawai’i", "Hawaiʻi", "Hawaiʼi"):
        games = {"51": (event | {"away_names": [rendered + " Rainbow Warriors"]}, {})}
        assert archive._score_fixture(f["info"], games, TIP, ("final",))["id"] == "51"
    assert (
        archive._score_fixture(f["info"], {"51": (event, {}), "52": (event | {"id": "52"}, {})}, TIP, ("final",))
        is None
    )
    assert (
        archive._score_fixture(
            f["info"] | {"home": "San Diego State Aztecs"}, {"51": (event, {})}, TIP, ("final",)
        )
        is None
    )
    assert archive._score_fixture(f["info"], {"51": (event, {})}, TIP + timedelta(minutes=1), ("final",)) is None
    assert (
        archive._score_fixture(
            f["info"], {"51": (event | {"away_names": ["Hawai-i Rainbow Warriors"]}, {})}, TIP, ("final",)
        )
        is None
    )


def test_college_cancelled_report_is_terminal_without_scores_and_refuses_conflicting_scores(db, monkeypatch):
    from polymarket_alpha_lab.papersim.basketball_scan import college_result_archive as archive

    connect, _ = db
    f = fixture("cbb")
    key = (f["id"], 1)
    cancelled = {
        "id": "99",
        "state": "cancelled",
        "home_id": "1",
        "away_id": "2",
        "home_score": None,
        "away_score": None,
    }
    receipt = {"final_observed_at": utc_iso(FINAL), "pregame_sha256": "a" * 64, "final_sha256": "b" * 64}
    monkeypatch.setattr(archive, "retained", lambda *args: [(key, cancelled, receipt)])
    with connect() as con:
        report = results.retained_results(con, [f], FILED)[key]
        assert report["state"] == "cancelled" and report["verified"] and "home_score" not in report

        def registered(*args):
            yield (
                key,
                {
                    "basis": "college_registered_final",
                    "state": "final",
                    "home_score": 70,
                    "away_score": 55,
                    "official_id": "99",
                    "home_id": "1",
                    "away_id": "2",
                    "observed_at": utc_iso(FINAL),
                },
            )

        monkeypatch.setattr(results, "_college", registered)
        conflict = results.retained_results(con, [f], FILED)[key]
        assert conflict["state"] == "conflict" and "away_score" not in conflict
