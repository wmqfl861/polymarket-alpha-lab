"""Bind registered domestic xG inputs to a fresh, independently published full-season calendar."""

from collections import Counter, defaultdict
from hashlib import sha256

from polymarket_alpha_lab.papersim import fixture_predictions as reports
from polymarket_alpha_lab.papersim.approved_domestic_model import FORMAT, PREFIX, bound_model, read_model
from polymarket_alpha_lab.papersim.football_admission.calendar import COMPETITIONS
from polymarket_alpha_lab.papersim.football_scan import clubs, prediction_report
from tools.historical_replay import calendar_ready, calendar_snapshot as calendars
from tools.historical_replay.openfootball_calendar_check import club_name, instant


LEAGUES = frozenset(("bun", "ere"))
ERRORS = (ValueError, KeyError, IndexError, TypeError, AttributeError, OverflowError)


def _require(condition, reason):
    if not condition:
        raise ValueError(reason)


def _identity(document, fixture):
    info = fixture.get("info", fixture)
    return (document["fixture_id"] == fixture["id"] and type(document["revision"]) is int
            and document["revision"] == fixture["revision"] and reports._time(document["kickoff"]) == reports._time(fixture["kickoff"])
            and document["league"] in LEAGUES and all(document[k] == info[k] for k in ("league", "home", "away")))


def _lookup(connection, key):
    row = connection.execute("SELECT payload FROM football_notify.source_cache WHERE cache_key=%s", (key,)).fetchone()
    return row["payload"] if row else None


def _original_publication(connection, fixture, input_sha, at):
    start = f"{reports.PREFIX}history/{fixture['id']}/{fixture['revision']}/"
    row = connection.execute("""
        SELECT payload FROM football_notify.source_cache
        WHERE cache_key >= %s AND cache_key < %s AND cache_key=%s || (payload->>'sha256')
          AND payload#>>'{forecast,basis}'='archived_team_model' AND payload#>>'{forecast,models,0,sha256}'=%s
          AND CASE WHEN pg_input_is_valid(payload->>'recorded_at','timestamptz') THEN
                  (payload->>'recorded_at')::timestamptz <= %s ELSE false END
        ORDER BY (payload->>'recorded_at')::timestamptz,cache_key LIMIT 1
        """, (start, start+"g", start, input_sha, at)).fetchone()
    _require(row, "no_independently_timed_xg_input_publication")
    return row["payload"]


def _published_model(publication, fixture, at):
    _require(_identity(publication, fixture)
             and reports._digest({k:v for k,v in publication.items() if k not in {"sha256", "recorded_at"}}) == publication["sha256"]
             and instant(publication["recorded_at"]) <= at < reports._time(fixture["kickoff"])
             and publication["forecast"]["basis"] == "archived_team_model", "invalid_xg_publication")
    model, = publication["forecast"]["models"]
    _require(model["basis"] == "archived_team_model" and model["model_version"] == prediction_report.MODEL_VERSION_SOCCER
             and model["archive"]["calendar_scope"] == "domestic_league_only"
             and instant(model["observed_at"]) <= instant(publication["recorded_at"]), "wrong_xg_model_or_publication_clock")
    return model


def _fresh(document, fixture, now):
    view = calendars.bound_snapshot(document, fixture, now)
    _require(view is not None, "invalid_model_calendar_binding")
    source = view["sources"]["openligadb"]
    _require(source.get("state") == "fresh" and source.get("freshness") == "fresh" and source.get("reschedule") == "unchanged",
             "calendar_expired_changed_or_unverified")
    route = calendars.OPENLIGADB_SEASONS[document["league"]].source_path
    _require(all(r["source_url"] == "https://api.openligadb.de/"+route for r in (source["receipt"], source["previous_receipt"])),
             "model_requires_full_season_calendar")
    return source


def _season(reader, receipt, league, cutoff):
    pin = (receipt["dataset"], receipt["version"], receipt["manifest_sha256"])
    manifest = reader.manifest(*pin, as_of=cutoff)
    member, = [m for m in manifest["files"] if m["path"] == receipt["path"]]
    raw = reader.read(manifest, [member], as_of=cutoff)[member["path"]]
    _require(all(member[k] == receipt[k] for k in ("bytes", "sha256", "receipt_id")) and len(raw) == receipt["bytes"]
             and sha256(raw).hexdigest() == receipt["sha256"], "model_calendar_original_mismatch")
    return calendar_ready.verify_body(raw, league, calendars.OPENLIGADB_SEASONS[league].source_path)


def _pairs(official, rolling):
    public_teams, model_teams = defaultdict(set), defaultdict(set)
    for match in official:
        for side in ("team1", "team2"):
            team = match[side]
            public_teams[team["teamId"]].update(club_name(team.get(k, "")) for k in ("teamName", "shortName"))
    by_pair = {}
    for mid, row in rolling.items():
        for side in ("home", "away"):
            model_teams[row[side+"_id"]].update(club_name(row.get(k, "")) for k in (side, side+"_short"))
        by_pair[(row["home_id"], row["away_id"])] = mid
    mapped = {}
    for team, labels in public_teams.items():
        matches = [key for key, names in model_teams.items() if (labels-{""}) & names]
        _require(len(matches) == 1, "unverified_cross_provider_team")
        mapped[team] = matches[0]
    _require(len(public_teams) == len(model_teams) == len(set(mapped.values())) == 18
             and len(rolling) == len(by_pair) == 306, "incomplete_domestic_schedule")
    result = {}
    for game in official:
        pair = (mapped[game["team1"]["teamId"]], mapped[game["team2"]["teamId"]])
        mid = by_pair.get(pair)
        _require(mid and mid not in result, "missing_or_ambiguous_domestic_pair")
        result[mid] = game
    _require(result.keys() == rolling.keys(), "missing_domestic_match")
    return result


def _final(game):
    scores = [r for r in game["matchResults"] if r.get("resultTypeID") == 2 and r.get("resultTypeKind") == "After90Minutes"]
    if len(scores) != 1:
        return None
    score = [scores[0]["pointsTeam1"], scores[0]["pointsTeam2"]]
    return score if all(type(n) is int and n >= 0 for n in score) else None


def _audit(official, previous, current, match_id, team_ids, as_of, kickoff):
    verified, changes, schedule = {}, [], []
    for mid, row in sorted(current["calendar"].items(), key=lambda pair:(instant(official[pair[0]]["matchDateTimeUTC"]), pair[0])):
        if not set(team_ids).intersection((row["home_id"], row["away_id"])):
            continue
        actual, old = official[mid], previous[mid]
        clocks = [instant(s) for s in (actual["matchDateTimeUTC"], old["matchDateTimeUTC"], row["kickoff"])]
        _require(actual["matchID"] == old["matchID"], "openligadb_historical_fixture_identity_changed")
        _require((actual["team1"]["teamId"], actual["team2"]["teamId"]) == (old["team1"]["teamId"], old["team2"]["teamId"]),
                 "openligadb_fixture_orientation_changed")
        start = clocks[0]
        future_change = len(set(clocks)) != 1
        if future_change:
            _require(min(clocks) > kickoff, "rescheduled_match_in_model_window:"+mid)
            changes.append({"fotmob_id": mid, "openligadb_id": actual["matchID"], "openligadb_utc": clocks[0].isoformat(),
                            "preceding_openligadb_utc": clocks[1].isoformat(), "fotmob_utc": clocks[2].isoformat()})
        if start <= as_of:
            _require(actual["matchIsFinished"] and row["state"] == "finished" and _final(actual) == row["score"],
                     "domestic_regulation_result_unverified:"+mid)
            result = clubs._known_result(current["results"].get(mid), row)
            _require(result is not None, "missing_domestic_xg:"+mid)
            verified[mid] = row
        else:
            _require(not actual["matchIsFinished"] and row["state"] == "scheduled", "domestic_future_state_unverified:"+mid)
            if mid == match_id:
                _require(start == kickoff and actual["goals"] == [] and actual["matchResults"] == [],
                         "target_start_or_status_changed")
            else:
                _require(start > kickoff, "another_domestic_fixture_before_target:"+mid)
        schedule.append([mid, actual["matchID"], row["home_id"], row["away_id"], start.isoformat(), actual["matchIsFinished"]])
    counts = Counter(side for r in schedule for side in (r[2], r[3]) if side in team_ids)
    _require(all(counts[i] == 34 for i in team_ids) and any(r[0] == match_id for r in schedule), "incomplete_team_schedule")
    return verified, sorted(schedule), sorted(changes, key=lambda r:r["fotmob_id"])


def _snapshot(current, prior, completed, teams, as_of):
    eligible = clubs._finished(prior["calendar"], as_of)
    _require(len(eligible) == 306 and len(prior["calendar"]) == 306
             and all(clubs._known_result(prior["results"].get(mid), game) is not None for mid, game in eligible.items()),
             "previous_season_xg_or_score_incomplete")
    return clubs._block(eligible, prior["results"], teams), clubs._block(completed, current["results"], teams)


def build(fixture, info, calendar, seasons, official, previous, as_of, find_publication):
    """Construct a receipt only if the complete historical input reproduces a separately timed publication."""
    source = {k:v for k,v in _fresh(calendar, fixture, as_of).items() if k != "age_seconds"}
    league = fixture["league"]
    target = reports._time(fixture["kickoff"])
    _require(instant(info["kickoff"]) == target and info["league"] == league and info["state"] == "scheduled"
             and all(info[k] == fixture[k] for k in ("home", "away")), "domestic_fixture_identity_changed")
    year = clubs._season(target)
    current, prior = (seasons[f"{league}:{n}"] for n in (year, year-1))
    match = clubs._match_fixture({"home_alias":"", "away_alias":""} | info, current["calendar"])
    _require(match is not None, "model_fixture_not_uniquely_matched")
    mid, row = match
    teams = [row["home_id"],row["away_id"]]
    completed, schedule, changes = _audit(official, previous, current, mid, teams, as_of, target)
    older, recent = _snapshot(current, prior, completed, teams, as_of)
    competition = COMPETITIONS[league]
    snapshot = {f"{competition.model_league}_{year-1}":older, f"{competition.model_league}_{year}":recent}
    inputs = {"fixture_id":mid, "kickoff":info["kickoff"], "snapshot":snapshot}
    fingerprint = reports._digest(inputs)
    publication = find_publication(fingerprint)
    model = _published_model(publication, fixture, as_of)
    rebuilt = prediction_report.archived_football_prediction(info, as_of=as_of, seasons=seasons)
    _require(rebuilt.get("models") == [model] and model["sha256"] == fingerprint
             and model["archive"]["match_id"] == mid and model["archive"]["team_ids"] == teams
             and model["archive"]["history_count"] == [len(completed), 306], "independent_xg_input_digest_mismatch")
    document = {"format":FORMAT, "fixture_id":fixture["id"], "revision":fixture["revision"], "league":league,
                "home":fixture["home"], "away":fixture["away"], "kickoff":target.isoformat(), "evaluated_at":as_of.isoformat(),
                "valid_until":source["valid_until"], "calendar_sha256":calendar["sha256"], "calendar_source":source,
                "calendar_receipt":source["receipt"], "previous_calendar_receipt":source["previous_receipt"],
                "xg_publication_sha256":publication["sha256"], "xg_known_by":publication["recorded_at"],
                "xg_calendar_at":model["observed_at"], "xg_publication":publication, "input_sha256":fingerprint,
                "model_inputs":inputs, "model":model, "fotmob_match_id":mid, "fotmob_home_id":teams[0],
                "fotmob_away_id":teams[1], "fotmob_league_id":str(competition.fotmob_id),
                "team_schedule":schedule, "later_kickoff_differences":changes}
    return {**document, "sha256":reports._digest(document)}


def evaluate(connection, fixtures, calendar_documents, reader, now):
    """Assess scheduled fixtures whose full-season source is fresh at this evaluation."""
    fresh, decisions = {}, {}
    for fixture in fixtures:
        if fixture["league"] not in LEAGUES:
            continue
        try:
            fresh[fixture["id"]] = _fresh(calendar_documents[fixture["id"]], fixture, now)
        except ERRORS:
            continue
    if not fresh:
        return {}, None
    until = max(instant(s["valid_until"]) for s in fresh.values())
    rows = connection.execute("""SELECT id,info FROM football_notify.fixture WHERE id=ANY(%s)""", (list(fresh),))
    infos = {row["id"]:row["info"] for row in rows}
    cache = _lookup(connection, "feed/1") or {}
    verified = {}
    for fixture in fixtures:
        key, league = fixture["id"], fixture["league"]
        if key not in fresh:
            continue
        try:
            now_season = clubs._season(reports._time(fixture["kickoff"]))
            seasons = cache["seasons"]
            calendar = seasons[f"{league}:{now_season}"]["calendar"]
            paired = []
            for which in ("receipt", "previous_receipt"):
                receipt = fresh[key][which]
                ref = (league, receipt["dataset"], receipt["version"], receipt["manifest_sha256"], receipt["path"], receipt["sha256"])
                if ref not in verified:
                    verified[ref] = _pairs(_season(reader, receipt, league, now.isoformat()), calendar)
                paired.append(verified[ref])
            result = build(fixture, infos[key], calendar_documents[key], seasons, *paired, now,
                           lambda sha:_original_publication(connection, fixture, sha, now))
            _require(bound_model(result, fixture, now), "model_receipt_readback_invalid")
            decisions[key] = (result, None)
        except (*ERRORS, RuntimeError) as error:
            decisions[key] = (None, str(error) if isinstance(error, ValueError) else "model_original_unavailable")
    return decisions, until
