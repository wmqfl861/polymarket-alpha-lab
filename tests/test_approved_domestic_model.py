from copy import deepcopy
from datetime import UTC, datetime, timedelta
from hashlib import sha256
import os

import pytest

from polymarket_alpha_lab.papersim import approved_domestic_model as runtime, fixture_predictions as reports
from polymarket_alpha_lab.papersim.football_scan import clubs, prediction_report
from polymarket_alpha_lab.papersim.sports_paper_portfolio_store import jsonb
from tests.test_sports_paper_runtime_adoption import db as db, native as native
from tools.historical_replay import calendar_ready, openligadb_model_inputs as inputs, sync_approved_calendars as sync
from tools.historical_replay.shared_openfootball_consumer import encoded


AT = datetime(2026, 12, 5, 13, 30, tzinfo=UTC)
KICK = AT + timedelta(hours=1)


def schedule(year):
    competition = clubs.COMPETITIONS["bun"]
    teams, matches, results, official = list(range(1,19)), {}, {}, []
    for week in range(34):
        for lane in range(9):
            home, away = teams[lane], teams[-lane-1]
            if week >= 17:
                home, away = away, home
            idx = 9*week+lane+1
            key = str(year*1000 + idx)
            played = year == 2025 or week < 11
            if year == 2025 or week < 11:
                start = datetime(year, 8, 1, 15, tzinfo=UTC) + timedelta(weeks=week)
            else:
                start = KICK + timedelta(weeks=week-11, minutes=lane)
            hg, ag = idx%3, idx%2
            if played:
                results[key] = [0.5+idx%4, 0.6+idx%3, hg, ag]
            match = dict(home_id=str(home), away_id=str(away), home=f"Club {home}", away=f"Club {away}",
                         home_short=f"Club {home}", away_short=f"Club {away}", kickoff=start.isoformat(),
                         round=week+1, state="finished" if played else "scheduled", score=[hg,ag] if played else [])
            matches[key] = match
            official.append(dict(matchID=idx, leagueId=4937, leagueShortcut="bl1", leagueSeason=year,
                team1={"teamId":200+home,"teamName":match["home"]}, team2={"teamId":200+away,"teamName":match["away"]},
                matchIsFinished=played, matchDateTimeUTC=start.isoformat(), group={"groupOrderID":week+1}, goals=[],
                matchResults=[dict(resultTypeID=2,resultTypeKind="After90Minutes",pointsTeam1=hg,pointsTeam2=ag)] if played else []))
        teams = [teams[0],teams[-1],*teams[1:-1]]
    block = dict(calendar=matches, results=results, calendar_sha256=reports._digest(matches),
                 source=clubs._calendar_url(competition,year),
                 calendar_at="2026-12-01T09:00:00Z" if year==2026 else "2026-11-29T09:00:00Z")
    return block, official


@pytest.fixture
def example():
    prior,_ = schedule(2025)
    current, official = schedule(2026)
    key = str(2026*1000+100)
    chosen = current["calendar"][key]
    fixture = dict(id="existing-market",revision=1,league="bun",home=chosen["home"],away=chosen["away"],kickoff=KICK.isoformat())
    info = dict(league="bun",home=fixture["home"],away=fixture["away"],home_alias="",away_alias="",
                kickoff=KICK.isoformat(),state="scheduled",sport="football")
    seasons = {"bun:2025":prior, "bun:2026":current}
    orig = prediction_report.archived_football_prediction(info, as_of=AT, seasons=seasons)
    pub = dict(fixture_id=fixture["id"],revision=1,league="bun",home=info["home"],away=info["away"],
               kickoff=info["kickoff"],sport="football",forecast=orig)
    pub.update(sha256=reports._digest(pub),recorded_at="2026-12-02T23:13:00Z")
    wire = encoded(official)
    body = sha256(wire).hexdigest()
    def receipt(n):
        clock = AT-timedelta(minutes=7 if n==81 else 37)
        return dict(dataset=sync.snapshots.OPENLIGADB_ELEVEN_PIN[0],version="release-"+str(n),manifest_sha256=f"{n:064x}",
            batch_id=n, path=f"versions/{body}/getmatchdata/bl1/2026.json", sha256=body,bytes=len(wire),
            receipt_id="original", source_url="https://api.openligadb.de/getmatchdata/bl1/2026",
            source_competition=dict(league="bun",league_id=4937,shortcut="bl1",season=2026),http_status=200,
            http_receipt_sha256=f"{n:064x}",http_event_receipt_id=calendar_ready.RECEIPT_PREFIX+f"{n:064x}",
            http_requested_at=(clock-timedelta(seconds=2)).isoformat(),http_headers_received_at=(clock-timedelta(seconds=1)).isoformat(),
            http_received_at=clock.isoformat(),center_published_at=(clock+timedelta(seconds=5)).isoformat())
    source=dict(state="fresh",freshness="fresh",reasons=[],identity="same_home_away",clock="exact",unplayed=True,
                kickoff_utc=KICK.isoformat(),reschedule="unchanged",receipt=receipt(81),previous_receipt=receipt(80))
    observation=dict(league="bun",home=info["home"],away=info["away"],kickoff_beijing=KICK.isoformat(),
                     registered_fixture=fixture["id"],sources={"openligadb":source, "openfootball":{"state":"historical","reasons":["expired"]}})
    document=sync.document_for(fixture,observation,AT)
    return fixture,info,document,seasons,official,pub,observation


def construct(example, when=AT):
    fixture, info, document, seasons, official, publication, _ = example
    pairs = inputs._pairs(official,seasons["bun:2026"]["calendar"])
    return inputs.build(fixture,info,document,seasons,pairs,pairs,when,lambda _:publication)


def test_reconstruction_has_ten_variants_and_expires_at_the_original_http_clock(example):
    doc = construct(example)
    forecast = runtime.bound_model(doc,example[0],AT)
    assert forecast["basis"]=="verified_domestic_team_model" and forecast["fotmob_league_id"]=="54"
    assert "model_inputs" not in forecast and "snapshot" not in forecast["models"][0]
    assert all(len(v)==10 for v in forecast["models"][0]["variant_probabilities"].values())
    assert forecast["observed_at"]==doc["calendar_receipt"]["http_received_at"] and forecast["xg_known_by"]==example[5]["recorded_at"]
    expiry=reports._time(doc["valid_until"])
    assert runtime.bound_model(doc,example[0],expiry)
    assert runtime.bound_model(doc,example[0],expiry+timedelta(microseconds=1)) is None
    assert runtime.bound_model(doc,dict(example[0],revision=2),AT) is None
    modified=deepcopy(doc)
    next(iter(modified["model_inputs"]["snapshot"].values()))["dates"][0]["xG"]["h"]+=0.01
    modified["sha256"]=reports._digest({k:v for k,v in modified.items() if k!="sha256"})
    assert runtime.bound_model(modified,example[0],AT) is None


def test_projection_preserves_the_native_five_quotes_and_both_last_five_goal_counts(example):
    document = construct(example)
    forecast = runtime.bound_model(document,example[0],AT)
    actual = runtime._projection(forecast,document,AT)
    _,info,_,seasons,_,publication,_ = example
    current,old = seasons["bun:2026"], seasons["bun:2025"]
    mid = forecast["fotmob_match_id"]
    local = clubs._fixture_model(info | {"fixture_id":mid},current["calendar"][mid],(2026,clubs.COMPETITIONS["bun"]),
                                current,old,reports._time(current["calendar_at"]))
    expected = runtime.feed._model_projection({"model":local,"fixture_id":mid,"kickoff":info["kickoff"],
                     "fotmob_home_id":forecast["fotmob_home_id"],"fotmob_away_id":forecast["fotmob_away_id"]},
                     reports._time(current["calendar_at"]))
    assert actual[1:] == expected[1:] and actual[0]["over_2_5_hits"] == local["over_2_5_hits"]
    histories=document["model_inputs"]["snapshot"]["Bundesliga_2026"]["teams"]
    counts=[sum(g["scored"]+g["missed"]>2.5 for g in histories[i]["history"][-5:]) for i in local["team_ids"]]
    assert actual[0]["team_over_2_5_hits"]==counts and sum(counts)==local["over_2_5_hits"]
    assert forecast["models"][0]["variant_probabilities"]==publication["forecast"]["models"][0]["variant_probabilities"]
    assert actual[0]["sha256"] == local["sha256"] and actual[0]["xg_calendar_at"] == local["observed_at"]


@pytest.mark.parametrize("failure",["missing_match","changed_time","reversed","score","missing_xg","revised_xg","later_publication","pending"])
def test_reject_incomplete_results_late_xg_or_intervening_fixtures(example,failure):
    f,_,_,seasons,official,pub,_=example
    game=next(g for g in official if g["matchIsFinished"] and f["home"] in (g["team1"]["teamName"],g["team2"]["teamName"]))
    key=str(2026000+game["matchID"])
    if failure=="missing_match":official.remove(game)
    elif failure=="changed_time":game["matchDateTimeUTC"]="2026-08-01T16:00:00Z"
    elif failure=="reversed":game["team1"],game["team2"]=game["team2"],game["team1"]
    elif failure=="score":game["matchResults"][0]["pointsTeam1"]+=1
    elif failure=="missing_xg":del seasons["bun:2026"]["results"][key]
    elif failure=="revised_xg":seasons["bun:2026"]["results"][key][0]+=0.1
    elif failure=="later_publication":pub["recorded_at"]=(AT+timedelta(seconds=1)).isoformat()
    elif failure=="pending":
        game["matchDateTimeUTC"]=(AT+timedelta(minutes=4)).isoformat()
        seasons["bun:2026"]["calendar"][key].update(kickoff=game["matchDateTimeUTC"],state="scheduled",score=[])
        game.update(matchIsFinished=False,matchResults=[])
    with pytest.raises(ValueError):
        construct(example)


def test_normal_sync_and_read_share_immutable_inputs_and_revoke_on_changes(example,db,monkeypatch):
    connect,_=db
    fixture,info,_,seasons,official,pub,obs=example
    raw=encoded(official)
    receipt=obs["sources"]["openligadb"]["receipt"]
    entry={k:receipt[k] for k in ("path","bytes","sha256","receipt_id")}
    class Reader:
        catalog={"entries":[]}
        def __init__(self,_):pass
        def manifest(self,*pin,as_of): return {"files":[entry]}
        def read(self,manifest,members,as_of):return {entry["path"]:raw}
    monkeypatch.setattr(sync.evidence,"calendar_evidence",lambda f,t,reader:{"as_of_utc":t,"fixtures":[obs]})
    with connect() as c:
        c.execute("""INSERT INTO football_notify.fixture(id,revision,kickoff,fixture_state,info,watch,highlight,first_seen,last_seen)
                  VALUES (%s,1,%s,'scheduled',%s,true,false,%s,%s)""",(fixture["id"],KICK,jsonb(info),AT,AT))
        sync._pointer(c,"feed/1",{"seasons":seasons})
        key=runtime.history_key(fixture,pub["sha256"])
        sync._pointer(c,key,pub)
        result=sync.synchronize(c,AT,reader_factory=Reader)
        assert result["model_inputs"]=={"stored":1}
        assert runtime.read_model(c,fixture,AT)["probabilities"]==pub["forecast"]["probabilities"]
        forecast, numeric = runtime.read_projection(c, fixture, AT)
        assert numeric[0]["sha256"] == forecast["input_sha256"] and len(numeric[1]) == 10
        assert sync.synchronize(c,AT+timedelta(seconds=1),reader_factory=Reader)["model_inputs"]=={"same_receipt":1}
        c.execute("UPDATE football_notify.fixture SET kickoff=%s WHERE id=%s",(KICK+timedelta(hours=1),fixture["id"]))
        assert runtime.read_model(c,fixture,AT) is None
        assert runtime.read_projection(c,fixture,AT) is None
        c.execute("UPDATE football_notify.fixture SET kickoff=%s WHERE id=%s",(KICK,fixture["id"]))
        c.execute("DELETE FROM football_notify.source_cache WHERE cache_key=%s",(key,))
        assert runtime.read_model(c,fixture,AT) is None
        state=sync.synchronize(c,AT+timedelta(seconds=2),reader_factory=Reader)
        assert state["model_inputs"]=={"no_independently_timed_xg_input_publication":1}
        assert runtime.read_model(c,fixture,AT+timedelta(seconds=2)) is None


@pytest.mark.skipif(os.getenv("POLYMARKET_ALPHA_LAB_READ_DOMESTIC_MODEL_HISTORY") != "1",
                    reason="requires Alpha's ordinary calendar reader and preexisting local football publication history")
def test_published_batch_77_past_window_rebuilds_six_verified_models_and_rejects_four_incomplete_calendars():
    import football_store
    from tools.historical_replay.approved_calendar_evidence import calendar_evidence
    from tools.historical_replay.shared_history_reader import HistoryReader
    ids = [f"gamma:bun:{n}" for n in (90118401,90118402,90118403,90118404,90118405,90118398)]
    ids += [f"gamma:ere:{n}" for n in (90111660,90111661,90111657,90111662)]
    reader = HistoryReader()
    with football_store.connect(read_only=True) as conn, conn.transaction():
        conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
        rows = conn.execute("SELECT id,revision,kickoff,info FROM football_notify.fixture WHERE id=ANY(%s)",(ids,)).fetchall()
        fixtures = [dict(id=r["id"],revision=r["revision"],kickoff=r["kickoff"].isoformat(),
                         **{k:r["info"][k] for k in ("league","home","away")}) for r in rows]
        request = [dict(registered_fixture=f["id"],kickoff_beijing=f["kickoff"],**{k:f[k] for k in ("league","home","away")})
                   for f in fixtures]
        observations = {o["registered_fixture"]:o for o in calendar_evidence(request,AT.isoformat(),reader=reader)["fixtures"]}
        calendars = {f["id"]:sync.document_for(f,observations[f["id"]],AT) for f in fixtures}
        decisions, _ = inputs.evaluate(conn,fixtures,calendars,reader,AT)
    assert set(decisions) == set(ids)
    for fixture in fixtures:
        model, reason = decisions[fixture["id"]]
        if fixture["league"] == "ere":
            assert model is None and reason.startswith("domestic_regulation_result_unverified:")
            continue
        assert reason is None and model["calendar_receipt"]["http_evidence_batch_id"] == 77
        assert reports._time(model["xg_known_by"]) == datetime.fromisoformat("2026-12-02T23:13:00.522810Z")
        assert model["model"]["archive"]["history_count"] == [22,306]
        assert runtime.bound_model(model,fixture,AT)["input_sha256"] == model["xg_publication"]["forecast"]["models"][0]["sha256"]
        projection = runtime._projection(runtime.bound_model(model,fixture,AT),model,AT)
        assert projection is not None and sum(projection[0]["team_over_2_5_hits"]) == projection[0]["over_2_5_hits"]
        expiry = datetime.fromisoformat("2026-12-05T13:42:21.649277Z")
        assert runtime.bound_model(model,fixture,expiry) and runtime.bound_model(model,fixture,expiry+timedelta(microseconds=1)) is None
