from datetime import timedelta
import gzip
from hashlib import sha256
import json
import shutil

import pytest

from polymarket_alpha_lab.papersim import euro_soccer_store as study, fees
from polymarket_alpha_lab.papersim.adapters import polymarket as pm
from polymarket_alpha_lab.papersim.basketball_study import public_data as common
from tests.test_handicap_probabilities import ARCHIVE, fixture_market
from tests.test_handicap_review import soccer_snapshot
from tools.analysis import handicap_paper_outcome as outcome
from tools.analysis.handicap_review import preview


def snapshot(db, content, kind, source, at):
    digest = sha256(content).hexdigest()
    db[digest] = {"content": content, "content_sha256": digest, "byte_length": len(content),
                  "kind": kind, "source": source, "fetched_at": at}
    return digest


def response(db, url, body, at):
    request = outcome.MarketStore.validate_request(url, None)
    key = study._NAMESPACE + "/requests/" + common.document_digest(request)
    body_id = snapshot(db, body if isinstance(body, bytes) else json.dumps(body).encode(), study._RAW, key, at)
    receipt = dict(namespace=study._NAMESPACE, request_key=key, request=request, body_sha256=body_id,
                   requested_at=common.utc_iso(at - timedelta(seconds=1)), received_at=common.utc_iso(at))
    return snapshot(db, json.dumps(receipt).encode(), study._RECEIPT, key, at)


def seal_pregame(tmp_path, fixtures):
    manifest = json.loads((tmp_path / "manifest.json").read_bytes())
    report = preview(tmp_path, fixtures)
    db, seals = {}, {}
    for suffix, value in (("inputs", {"fixtures": fixtures, "manifest": manifest}), ("review", report)):
        key = f"spread-research/v1/{manifest['books']['receipt_sha256']}/{suffix}"
        digest = snapshot(db, study.document_bytes(key, value), study._DOCUMENT, study._document_source(key),
                          common.stamp(report["received_at"]) + timedelta(seconds=1))
        seals[suffix] = {"key": key, "sha256": digest}
    for name, value in (("fixtures", fixtures), ("research-receipt", seals), ("review", report)):
        (tmp_path / f"{name}.json").write_text(json.dumps(value))
    return tmp_path, db


@pytest.fixture
def archive(tmp_path):
    shutil.copytree(ARCHIVE, tmp_path, dirs_exist_ok=True)
    return seal_pregame(tmp_path, [soccer_snapshot()])


def game_result(fixture, score):
    return {"ongoing": False, "general": {"matchId": fixture["fixture_id"], "leagueId": fixture["fotmob_league_id"],
            "homeTeam": {"id": fixture["fotmob_home_id"]}, "awayTeam": {"id": fixture["fotmob_away_id"]},
            "matchTimeUTCDate": fixture["kickoff"]},
            "header": {"status": {"utcTime": fixture["kickoff"], "started": True, "finished": True,
                                  "cancelled": False, "scoreStr": score,
                                  "reason": {"short": "FT", "shortKey": "fulltime_short"}}}}


def run_soccer(archive, score="2 - 0", payout=1, change=None, side="home"):
    directory, db = archive
    fixture, event, market = fixture_market("football")
    kickoff = common.stamp(fixture["kickoff"])
    at = kickoff + timedelta(hours=3)
    market.update(closed=True, umaResolutionStatus="resolved", closedTime=common.utc_iso(at - timedelta(minutes=1)))
    # Terminal outcome order is allowed to change, but a price belongs to its own token.
    pairs = common._contract_pairs(market)[::-1]
    market.update(outcomes=[team for team, _ in pairs], clobTokenIds=[token for _, token in pairs],
                  outcomePrices=[payout if team == fixture["home"] else 1 - payout for team, _ in pairs])
    event["markets"] = [market]
    official = game_result(fixture, score)
    if change:
        change(event, market, official)
    gamma_digest = response(db, pm.GAMMA_EVENTS_URL + "/" + event["id"], event, at)
    official_digest = response(db, outcome._official_urls(fixture)[0], official, at)
    return outcome.settle(directory, market["id"], side, as_of=at, lookup=db.get,
                          gamma_receipt_sha256=gamma_digest, official_receipt_sha256=official_digest)


@pytest.mark.parametrize("score,payout,expected", [("2 - 0", 1, "win"), ("1 - 0", 0, "loss"), ("0 - 0", 0, "loss")])
def test_sealed_one_share_regulation_score_and_terminal_token_agree(archive, score, payout, expected):
    result = run_soccer(archive, score, payout)
    assert result["status"] == "settled" and result["outcome"] == expected
    assert result["payout_per_share"] == payout
    assert result["net_pnl_per_share"] == pytest.approx(payout - .2 - fees.fee_per_share(.2, .05))
    assert result["amount_cny"] == 0 and not result["formal_entry"]


@pytest.mark.parametrize("problem", ["condition", "swapped_tokens", "period", "wrong_fixture", "opposing_score",
                                      "unresolved", "moved_line", "opposing_teams"])
def test_wrong_contract_score_or_period_keeps_pnl_pending(archive, problem):
    def change(event, market, official):
        if problem == "condition":
            market["conditionId"] = "0x" + "4" * 64
        elif problem == "swapped_tokens":
            market["clobTokenIds"].reverse()
        elif problem == "period":
            official["header"]["status"]["halfs"] = {"firstExtraHalfStarted": True}
        elif problem == "wrong_fixture":
            official["general"]["matchId"] = "9"
        elif problem == "opposing_score":
            official["header"]["status"]["scoreStr"] = "0 - 2"
        elif problem == "unresolved":
            market["umaResolutionStatus"] = "proposed"
        elif problem == "moved_line":
            market["line"] = 3.5
        else:
            official["general"]["homeTeam"], official["general"]["awayTeam"] = (
                official["general"]["awayTeam"], official["general"]["homeTeam"])
    result = run_soccer(archive, change=change)
    assert result["status"] == "pending" and result["net_pnl_per_share"] is None


def test_cancellation_needs_prestart_official_state_explicit_terms_and_split_prices(archive):
    def cancelled(event, market, official):
        official["header"]["status"].update(cancelled=True, started=False, finished=False, scoreStr=None)
    result = run_soccer(archive, payout=.5, change=cancelled)
    assert result["outcome"] == "split" and result["payout_per_share"] == .5
    assert result["net_pnl_per_share"] == pytest.approx(.5 - .2 - fees.fee_per_share(.2, .05))
    assert run_soccer(archive, change=cancelled)["status"] == "pending"
    assert outcome._settled_payout(result["fill"], {"state": "cancelled"}, "An abandoned game will resolve 50-50.") is None


def test_failed_direction_and_missing_final_never_receive_a_profit(archive):
    assert run_soccer(archive, side="away")["status"] == "no_entry"
    directory, db = archive
    _, _, market = fixture_market("football")
    result = outcome.settle(directory, market["id"], "home", as_of=common.stamp("2026-12-01T22:00:00Z"), lookup=db.get)
    assert result["status"] == "pending" and result["net_pnl_per_share"] is None


@pytest.mark.parametrize("problem", ["altered_review", "unregistered", "late_seal"])
def test_replay_requires_registered_pregame_research_seal(archive, problem):
    directory, db = archive
    if problem == "altered_review":
        path = directory / "review.json"
        review = json.loads(path.read_bytes())
        review["markets"][0]["sides"][0]["hypothetical_fill"]["entry_price"] = .1
        path.write_text(json.dumps(review))
    elif problem == "unregistered":
        db.clear()
    else:
        for row in db.values():
            row["fetched_at"] = common.stamp("2026-12-01T20:00:00Z")
    with pytest.raises(ValueError, match="replay|missing|registered too late"):
        run_soccer(archive)


@pytest.mark.parametrize("problem", ["unrelated_url", "wrong_clock", "edited_body"])
def test_official_and_terminal_response_provenance(problem):
    at = common.stamp("2026-12-01T23:00:00Z")
    db = {}
    ref = response(db, pm.GAMMA_EVENTS_URL + "/123", {"game": 1}, at)
    url = pm.GAMMA_EVENTS_URL + ("/456" if problem == "unrelated_url" else "/123")
    if problem == "edited_body":
        next(row for row in db.values() if row["kind"] == study._RAW)["content"] = b"{}"
    with pytest.raises(ValueError, match="different source|observation window|digest or length"):
        outcome._response(db.get, ref, [url], at - timedelta(hours=2),
                          at - timedelta(seconds=1) if problem == "wrong_clock" else at)


@pytest.mark.parametrize("league", ["nba", "euroleague", "bkeurocup"])
def test_basketball_signed_side_includes_overtime_and_requires_reconciled_periods(league):
    fixture, _, _ = fixture_market("basketball")
    fixture["league"] = league
    ref = fixture["basketball_official"]
    at = common.stamp(fixture["kickoff"]) + timedelta(hours=3)
    if league == "nba":
        competitors = []
        for side, extra in (("home", 5), ("away", 7)):
            team_id = ref[f"{side}_id"]
            competitors.append({"id": team_id, "homeAway": side, "score": 80 + extra,
                                "team": {"id": team_id, "abbreviation": side.upper()},
                                "linescores": [{"value": n} for n in [20, 20, 20, 20, extra]]})
        competition = {"id": ref["id"], "date": fixture["kickoff"], "competitors": competitors,
                       "status": {"period": 5, "type": {"name": "STATUS_FINAL", "completed": True, "state": "post"}}}
        raw = {"header": {"id": ref["id"], "competitions": [competition]}}
    else:
        code = "E" if league == "euroleague" else "U"
        ref.update(id=f"{code}2026_4", provider="euroleague", home_id="BES", away_id="MAD", season_year=2026)
        raw = {"identifier": ref["id"], "utcDate": fixture["kickoff"], "season": {"year": 2026}, "played": True}
        for name, side, extra in (("local", "home", 5), ("road", "away", 7)):
            raw[name] = {"club": {"code": ref[f"{side}_id"], "name": side},
                         "score": 80 + extra, "partials": {**{f"partials{i}": 20 for i in range(1, 5)},
                                                           "extraPeriods": {"extra1": extra}}}
    url = outcome._official_urls(fixture)[0]
    actual = outcome._official_result(fixture, raw, at, url)
    assert actual == {"state": "final", "home_score": 85, "away_score": 87, "overtime": True}
    assert outcome._settled_payout({"side": "home", "handicap": 1.5}, actual, "") == 0
    assert outcome._settled_payout({"side": "away", "handicap": -1.5}, actual, "") == 1
    if league == "nba":
        competitors[1]["linescores"].pop()
    else:
        season_url = outcome._official_urls(fixture)[1]
        assert outcome._official_result(fixture, {"data": [raw], "total": 1}, at, season_url) == actual
        assert outcome._official_result(fixture, {"data": [raw, raw], "total": 2}, at, season_url) is None
        raw["road"]["partials"]["extraPeriods"] = {}
    assert outcome._official_result(fixture, raw, at, url) is None


def test_vtb_uses_only_matching_season_game_and_explicit_overtime():
    fixture, _, _ = fixture_market("basketball")
    fixture["league"] = "bkvtb"
    ref = fixture["basketball_official"]
    ref.update(provider="vtb", id="76", home_id="18", away_id="19", season_year=2026)
    at = common.stamp(fixture["kickoff"]) + timedelta(hours=3)
    url, = outcome._official_urls(fixture)
    assert url.endswith("/2027/matches?limit=1000")
    raw = {"matchId": 76, "matchTimeUTC": fixture["kickoff"], "season": 2027, "isTimeSet": True,
           "matchStatus": "COMPLETE", "extraPeriodsUsed": True, "competitors": [
               {"teamId": 18, "isHomeCompetitor": True, "scoreString": 84},
               {"teamId": 19, "isHomeCompetitor": False, "scoreString": 83}]}
    page = {"data": [raw], "meta": {"count": 1}}
    actual = outcome._official_result(fixture, page, at, url)
    assert actual == {"state": "final", "overtime": True, "home_score": 84, "away_score": 83}
    del raw["extraPeriodsUsed"]
    assert outcome._official_result(fixture, page, at, url) is None


def test_bbl_registered_club_page_requires_same_game_and_verified_final_periods():
    fixture, _, _ = fixture_market("basketball")
    fixture["league"] = "bkbbl"
    ref = fixture["basketball_official"]
    ref.update(provider=outcome.bbl.PROVIDER, id="1222", home_id="486", away_id="413", season_year=2026)
    raw = {"id": "1222", "competition": "BBL", "status": "OFFICIAL", "seasonId": 2026, "isTBD": False,
           "isHidden": 0, "scheduledTime": fixture["kickoff"], "result": {"latestPeriod": "OT1"}}
    for name, team, extra in (("homeTeam", "486", 7), ("guestTeam", "413", 8)):
        raw[name] = {"teamId": team, "isForeign": False}
        raw["result"][name + "FinalScore"] = 80 + extra
        raw["result"][name + "OT1Score"] = extra
        for i in range(1, 5):
            raw["result"][f"{name}Q{i}Score"] = 20
    page = {"seasonTeam": {"teamId": "486", "seasonId": 2026}, "games": {"items": [raw]}}
    html = ('<script id="__NEXT_DATA__" type="application/json">' + json.dumps({"props": {"pageProps": page}})
            + '</script>').encode()
    urls = outcome._official_urls(fixture)
    kickoff = common.stamp(fixture["kickoff"])
    at = kickoff + timedelta(hours=3)
    db = {}
    receipt = response(db, urls[0], html, at)
    registered_page, clock, url = outcome._response(db.get, receipt, urls, kickoff, at)
    assert outcome._official_result(fixture, registered_page, clock, url) == {
        "state": "final", "overtime": True, "home_score": 87, "away_score": 88}
    assert outcome._official_result(fixture, page, clock, urls[1]) is None
    del raw["result"]["homeTeamOT1Score"]
    assert outcome._official_result(fixture, page, clock, url) is None


@pytest.fixture
def sealed_nba(tmp_path):
    # Add explicit overtime terms to a copy of the archived market, and pre-seal the constructed model.
    shutil.copytree(ARCHIVE, tmp_path, dirs_exist_ok=True)
    fixture, event, _ = fixture_market("basketball")
    manifest_path = tmp_path / "manifest.json"
    manifest = json.loads(manifest_path.read_bytes())
    entry, = (row for row in manifest["markets"] if row["sport"] == "basketball")
    market, = (m for m in event["markets"] if m["id"] == entry["market_id"])
    market["description"] += "\nThe final score includes any overtime periods."
    body = json.dumps(event).encode()
    (tmp_path / "gamma-nba.json.gz").write_bytes(gzip.compress(body, mtime=0))
    receipt_path = tmp_path / "gamma-nba-receipt.json"
    receipt = json.loads(receipt_path.read_bytes())
    receipt["body_sha256"] = entry["body_sha256"] = sha256(body).hexdigest()
    receipt_path.write_text(json.dumps(receipt))
    entry["receipt_sha256"] = sha256(receipt_path.read_bytes()).hexdigest()
    manifest_path.write_text(json.dumps(manifest))
    at = "2026-11-30T06:50:20Z"
    model = fixture["model"]
    model.pop("sha256")
    model.update(observed_at=at, distributions=[[11., 5., 210., 11.]] * len(model["variant_names"]))
    model["sha256"] = common.document_digest(model)
    signed = {"fixture": fixture, "observed_at": at}
    directory, db = seal_pregame(tmp_path, [{**signed, "sha256": common.document_digest(signed)}])
    return directory, db, fixture, event, market


def test_sealed_nba_spread_final_with_overtime_and_fee(sealed_nba):
    directory, db, fixture, event, market = sealed_nba
    final_at = common.stamp(fixture["kickoff"]) + timedelta(hours=3)
    market.update(closed=True, umaResolutionStatus="resolved", closedTime=common.utc_iso(final_at - timedelta(minutes=1)))
    market["outcomePrices"] = [float(team == fixture["home"]) for team, _ in common._contract_pairs(market)]
    ref = fixture["basketball_official"]
    teams = []
    for side, extra in (("home", 9), ("away", 5)):
        team_id = ref[f"{side}_id"]
        teams.append({"id": team_id, "homeAway": side, "team": {"id": team_id, "abbreviation": side.upper()},
                      "score": 80 + extra, "linescores": [{"value": v} for v in (20, 20, 20, 20, extra)]})
    competition = {"id": ref["id"], "date": fixture["kickoff"], "competitors": teams,
                   "status": {"period": 5, "type": {"name": "STATUS_FINAL", "completed": True, "state": "post"}}}
    official = {"header": {"id": ref["id"], "competitions": [competition]}}
    result = outcome.settle(directory, market["id"], "home", lookup=db.get, as_of=final_at,
                            gamma_receipt_sha256=response(db, pm.GAMMA_EVENTS_URL + "/" + event["id"], event, final_at),
                            official_receipt_sha256=response(db, outcome._official_urls(fixture)[0], official, final_at))
    assert result["status"] == "settled" and result["outcome"] == "win"
    assert result["official_result"] == {"state": "final", "home_score": 89, "away_score": 85, "overtime": True}
    assert result["fill"]["handicap"] == -3.5
    assert result["net_pnl_per_share"] == pytest.approx(1 - .50 - fees.fee_per_share(.50, .05))


@pytest.mark.parametrize("case", ["cancelled", "abandoned", "delayed", "missing_period", "period_started",
                                  "nonzero_score", "recorded_play", "awarded", "terminal_disagrees"])
def test_nba_zero_period_cancellation_needs_the_same_contract_split(sealed_nba, case):
    directory, db, fixture, event, market = sealed_nba
    at = common.stamp(fixture["kickoff"]) - timedelta(minutes=30)
    market.update(closed=True, umaResolutionStatus="resolved", closedTime=common.utc_iso(at - timedelta(minutes=1)),
                  outcomePrices=[1, 0] if case == "terminal_disagrees" else [.5, .5])
    ref = fixture["basketball_official"]
    teams = [{"id": ref[f"{side}_id"], "homeAway": side, "score": "0", "linescores": [],
              "team": {"id": ref[f"{side}_id"], "abbreviation": side.upper()}} for side in ("home", "away")]
    name = {"abandoned": "STATUS_ABANDONED", "delayed": "STATUS_DELAYED"}.get(case, "STATUS_CANCELED")
    state = {"type": {"name": name, "state": "post", "completed": False}, "period": 0}
    game = {"id": ref["id"], "date": fixture["kickoff"], "status": state, "competitors": teams}
    official = {"header": {"id": ref["id"], "competitions": [game]}}
    if case == "missing_period":
        del state["period"]
    elif case == "period_started":
        state["period"] = 1
    elif case == "nonzero_score":
        teams[0]["score"] = "1"
    elif case == "recorded_play":
        official["plays"] = [{"text": "Opening tip"}]
    elif case == "awarded":
        game["notes"] = [{"text": "Game awarded by forfeit"}]
    result = outcome.settle(directory, market["id"], "home", lookup=db.get, as_of=at,
                            gamma_receipt_sha256=response(db, pm.GAMMA_EVENTS_URL + "/" + event["id"], event, at),
                            official_receipt_sha256=response(db, outcome._official_urls(fixture)[0], official, at))
    if case == "cancelled":
        assert result["outcome"] == "split" and result["payout_per_share"] == .5
        assert result["official_result"] == {"state": "cancelled"}
        assert result["net_pnl_per_share"] == pytest.approx(-fees.fee_per_share(.5, .05))
    else:
        assert result["status"] == "pending" and result["net_pnl_per_share"] is None
