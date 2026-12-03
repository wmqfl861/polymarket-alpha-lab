"""Read fixture-level final scores from existing sports records without settling positions."""

import re
from collections import defaultdict

from .basketball_scan import college_result_archive
from .basketball_scan.prediction_report import _instant
from .basketball_study.public_data import numeric_id, record, utc_iso
from .basketball_study.public_data import rows as object_rows
from .football_admission.calendar import details_url
from .sports_settlement import college

RESEARCH_PREFIX = "sports/research-fixture-result/v1/verified/"
PREGAME_PREFIX = "sports/prediction-report/v1/sealed/"
ESPN_FOOTBALL = {"epl": "eng.1", "lal": "esp.1"}
ESPN_BASKETBALL = "https://site.api.espn.com/apis/site/v2/sports/basketball/"
PROFESSIONAL_PROVIDERS = {
    "nba": "espn:nba",
    "euroleague": "euroleague",
    "bkeurocup": "euroleague",
    "bkbbl": "easycredit-bbl",
    "bkvtb": "vtb",
}
FULL_TIME = "regulation_90_plus_stoppage"
BASKETBALL_TIME = "full_game_including_overtime"
PRIORITY = (
    "football_forward_final",
    "college_registered_final",
    "basketball_forward_final",
    "basketball_official_board",
    "nba_retained_final",
    "espn_research_final",
    "college_sealed_scoreboards",
)


def _same_fixture(fixture, candidate):
    return (
        candidate.get("fixture_id") == fixture["id"]
        and type(candidate.get("revision")) is int
        and candidate["revision"] == fixture["revision"]
        and _instant(candidate.get("kickoff")) == fixture["kickoff"]
    )


def _proof(fixture, now, *, basis, official_id, home_id, away_id, home, away, observed, source):
    observed = _instant(observed)
    football = fixture["info"].get("sport", "football") == "football"
    if (
        not observed
        or not fixture["kickoff"] < observed <= now
        or not official_id
        or not home_id
        or not away_id
        or home_id == away_id
        or type(home) is not int
        or type(away) is not int
        or min(home, away) < 0
        or (not football and (min(home, away) == 0 or home == away))
    ):
        return None
    return {
        "state": "final",
        "verified": True,
        "basis": basis,
        "home_score": home,
        "away_score": away,
        "official_id": official_id,
        "home_id": home_id,
        "away_id": away_id,
        "observed_at": utc_iso(observed),
        "source": source,
        "result_scope": FULL_TIME if football else BASKETBALL_TIME,
    }


def _football(connection, fixtures, now):
    if not fixtures:
        return
    rows = connection.execute(
        """
        SELECT DISTINCT r.fixture_key, r.fixture_revision, r.kickoff, r.home_goals, r.away_goals,
               r.observed_at, r.source_url, c.league, c.fixture_id, c.team_ids, c.provider_league_id
        FROM football_notify.football_forward_result r
        JOIN football_notify.football_forward_contract c USING(fixture_key,fixture_revision,kickoff,market_id,outcome)
        WHERE r.fixture_key=ANY(%s) AND r.state='resolved'
          AND r.observed_at>r.kickoff AND r.observed_at<=%s
          AND r.evidence->>'source_status'='FT' AND r.evidence->>'rule'=%s AND c.rule=%s
          AND r.evidence->>'fixture_id'=c.fixture_id AND r.evidence->'team_ids'=to_jsonb(c.team_ids)
          AND r.evidence->>'token_id'=c.token_id AND r.evidence->>'condition_id'=c.condition_id
        """,
        ([key[0] for key in fixtures], now, FULL_TIME, FULL_TIME),
    )
    for row in rows:
        key = (row["fixture_key"], row["fixture_revision"])
        fixture = fixtures.get(key)
        if not fixture or row["kickoff"] != fixture["kickoff"]:
            continue
        info = fixture["info"]
        teams = row["team_ids"]
        if (
            row["league"] != info.get("league")
            or row["fixture_id"] != info.get("fixture_id")
            or row["provider_league_id"] != info.get("fotmob_league_id")
            or teams != [info.get("fotmob_home_id"), info.get("fotmob_away_id")]
            or len(teams) != 2
            or not all(numeric_id(v) for v in (row["fixture_id"], *teams))
            or row["source_url"] != details_url(row["fixture_id"])
        ):
            continue
        yield (
            key,
            _proof(
                fixture,
                now,
                basis="football_forward_final",
                official_id=row["fixture_id"],
                home_id=teams[0],
                away_id=teams[1],
                home=row["home_goals"],
                away=row["away_goals"],
                observed=row["observed_at"],
                source="football_forward_result",
            ),
        )


def _college(connection, fixtures, now):
    if not fixtures:
        return
    for row in connection.execute(
        """
        SELECT fixture_key, revision, kickoff, league, official_id, home_id, away_id, neutral, observed_at, result
        FROM football_notify.college_basketball_forecast
        WHERE fixture_key=ANY(%s) AND model_version=%s AND result IS NOT NULL
        """,
        ([key[0] for key in fixtures], college.VERSION),
    ):
        key = (row["fixture_key"], row["revision"])
        fixture = fixtures.get(key)
        if (
            not fixture
            or fixture["kickoff"] != row["kickoff"]
            or row["league"] != fixture["info"]["league"]
            or row["observed_at"] >= row["kickoff"]
            or not all(numeric_id(row[k]) for k in ("official_id", "home_id", "away_id"))
        ):
            continue
        current = record(row["result"])
        versions = object_rows(current.get("previous_official_results")) + [current]
        # Explicit source corrections supersede their earlier version only once observed.
        for doc in reversed(versions):
            received = _instant(doc.get("observed_at"))
            if not received or received > now:
                continue
            if (
                doc.get("state") != "final"
                or doc.get("id") != row["official_id"]
                or doc.get("home_id") != row["home_id"]
                or doc.get("away_id") != row["away_id"]
                or doc.get("provider_home_id")
                not in ((row["home_id"], row["away_id"]) if row["neutral"] else (row["home_id"],))
                or not str(doc.get("source", "")).startswith(
                    ESPN_BASKETBALL + college.LEAGUES[row["league"]][0] + "-college-basketball/scoreboard?"
                )
            ):
                break
            yield (
                key,
                _proof(
                    fixture,
                    now,
                    basis="college_registered_final",
                    official_id=doc["id"],
                    home_id=doc["home_id"],
                    away_id=doc["away_id"],
                    home=doc.get("home_score"),
                    away=doc.get("away_score"),
                    observed=received,
                    source="college_basketball_forecast.result",
                ),
            )
            break


def _bound_professional(fixture):
    info = fixture["info"]
    official = record(info.get("basketball_official"))
    seen = _instant(official.get("schedule_observed_at"))
    if (
        seen
        and seen < fixture["kickoff"]
        and _instant(official.get("kickoff")) == fixture["kickoff"]
        and info["league"] in PROFESSIONAL_PROVIDERS
        and official.get("provider") == PROFESSIONAL_PROVIDERS[info["league"]]
        and type(official.get("neutral")) is bool
        and official.get("state") == "scheduled"
        and all(isinstance(official.get(field), str) and official[field] for field in ("id", "home_id", "away_id"))
        and official["home_id"] != official["away_id"]
    ):
        return official
    return {}


def _professional(connection, fixtures, now):
    if not fixtures:
        return
    bounds = {k: _bound_professional(f) for k, f in fixtures.items()}
    by_id = defaultdict(list)
    for key, bound in bounds.items():
        if bound:
            by_id[(fixtures[key]["info"]["league"], bound["id"])].append(key)
    if not by_id:
        return
    rows = connection.execute(
        """
        SELECT DISTINCT fixture_key, fixture_revision, league, evidence->'official_fixture' AS game,
                        observed_at FROM football_notify.basketball_forward_result
        WHERE fixture_key=ANY(%s) AND observed_at<=%s
        """,
        ([key[0] for key in fixtures], now),
    )
    games = [
        (
            r["league"],
            record(r["game"]),
            r["observed_at"],
            "basketball_forward_final",
            (r["fixture_key"], r["fixture_revision"]),
        )
        for r in rows
    ]
    # Read the scoreboards themselves. A slate can contain unpriced games.
    cache = (
        connection.execute(
            """
        SELECT payload->'boards' AS europe, payload->'nba_boards' AS nba,
               (SELECT jsonb_object_agg(event.key,event.value) FROM jsonb_each(CASE WHEN jsonb_typeof(payload->'nba_final_games')='object'
                                                                                   THEN payload->'nba_final_games' ELSE '{}'::jsonb END) event
                WHERE event.key=ANY(%s)) AS nba_finals
        FROM football_notify.source_cache WHERE cache_key='basketball/1'
        """,
            ([event_id for league, event_id in by_id if league == "nba"],),
        ).fetchone()
        or {}
    )
    for group in ("europe", "nba"):
        for board_key, board in record(cache.get(group)).items():
            league = "nba" if group == "nba" else board_key
            for game in object_rows(record(board).get("fixtures")):
                if isinstance(game.get("id"), str) and (league, game["id"]) in by_id:
                    games.append((league, game, board.get("observed_at"), "basketball_official_board", None))
    for league, game, observed, basis, required_key in games:
        if game.get("state") != "final" or not isinstance(game.get("id"), str):
            continue
        for key in by_id.get((league, game.get("id")), []):
            fixture, bound = fixtures[key], bounds[key]
            if (
                required_key
                and required_key != key
                or _instant(game.get("kickoff")) != fixture["kickoff"]
                or game.get("provider") != bound["provider"]
                or game.get("neutral") is not bound["neutral"]
                or any(game.get(field) != bound[field] for field in ("home_id", "away_id"))
            ):
                continue
            yield (
                key,
                _proof(
                    fixture,
                    now,
                    basis=basis,
                    official_id=game["id"],
                    home_id=game["home_id"],
                    away_id=game["away_id"],
                    home=game.get("home_score"),
                    away=game.get("away_score"),
                    observed=observed,
                    source="basketball_forward_result" if required_key else "basketball/1",
                ),
            )
    for event_id, raw_final in record(cache.get("nba_finals")).items():
        final = record(raw_final)
        for key in by_id.get(("nba", event_id), []):
            bound, fixture = bounds[key], fixtures[key]
            if (
                final.get("event_id") == event_id
                and bound.get("provider") == "espn:nba"
                and final.get("neutral") is bound["neutral"]
                and _instant(final.get("started")) == fixture["kickoff"]
                and bound.get("home_code")
                and bound.get("away_code")
                and final.get("home") == bound["home_code"]
                and final.get("away") == bound["away_code"]
            ):
                yield (
                    key,
                    _proof(
                        fixture,
                        now,
                        basis="nba_retained_final",
                        official_id=event_id,
                        home_id=bound["home_id"],
                        away_id=bound["away_id"],
                        home=final.get("home_pts"),
                        away=final.get("away_pts"),
                        observed=final.get("final_observed_at"),
                        source="basketball/1.nba_final_games",
                    ),
                )


def _research(connection, fixtures, now):
    if not fixtures:
        return
    keys = {RESEARCH_PREFIX + f"{k[0]}/{k[1]}": k for k in fixtures}
    for row in connection.execute(
        """
        SELECT f.cache_key, f.payload, p.payload AS prematch FROM football_notify.source_cache f
        JOIN football_notify.source_cache p ON p.cache_key=%s || substr(f.cache_key, %s)
        WHERE f.cache_key=ANY(%s)
        """,
        (PREGAME_PREFIX, len(RESEARCH_PREFIX) + 1, list(keys)),
    ):
        key = keys[row["cache_key"]]
        fixture, doc, pre = fixtures[key], record(row["payload"]), record(row["prematch"])
        info, kickoff = fixture["info"], fixture["kickoff"]
        recorded, pre_recorded = _instant(doc.get("recorded_at")), _instant(pre.get("recorded_at"))
        board, summary, observed = (
            _instant(doc.get(k)) for k in ("scoreboard_observed_at", "summary_observed_at", "observed_at")
        )
        pre_observed = _instant(doc.get("prematch_summary_observed_at"))
        digests = [doc.get(k) for k in ("scoreboard_sha256", "summary_sha256", "prematch_summary_sha256")]
        if (
            not _same_fixture(fixture, doc)
            or not _same_fixture(fixture, pre)
            or any(doc.get(k) != info[k] for k in ("home", "away", "league"))
            or doc.get("espn_league") != ESPN_FOOTBALL[info["league"]]
            or pre.get("basis") != "sealed_pregame_research"
            or doc.get("basis") != "espn_research_final"
            or doc.get("result_scope") != FULL_TIME
            or not all(isinstance(h, str) and re.fullmatch(r"[0-9a-f]{64}", h) for h in digests)
            or len(set(digests)) != 3
            or pre.get("espn_sha256") != digests[2]
            or not (pre_observed and pre_observed == _instant(pre.get("espn_at")) and pre_observed < kickoff)
            or not (
                board
                and summary
                and observed
                and kickoff < min(board, summary)
                and max(board, summary) == observed
            )
            or not (recorded and pre_recorded and max(observed, pre_recorded) <= recorded <= now)
            or not all(numeric_id(doc.get(k)) for k in ("official_event_id", "home_id", "away_id"))
        ):
            continue
        proof = _proof(
            fixture,
            now,
            basis="espn_research_final",
            official_id=doc["official_event_id"],
            home_id=doc["home_id"],
            away_id=doc["away_id"],
            home=doc.get("home_score"),
            away=doc.get("away_score"),
            observed=observed,
            source="sealed_espn_scoreboard_and_summary",
        )
        if proof:
            yield (
                key,
                proof
                | {
                    "recorded_at": utc_iso(recorded),
                    "research_only": True,
                    "scoreboard_sha256": digests[0],
                    "summary_sha256": digests[1],
                },
            )


def retained_results(connection, fixtures, now, *, errors=None):
    """Map (fixture ID, revision) to a verified final or an explicit conflict. The read is side-effect free."""
    now = _instant(now)
    if not now:
        raise ValueError("fixture_result_time_invalid")
    sports, college_fixtures, pro, research = {}, {}, {}, {}
    for row in fixtures:
        info, tip = record(row.get("info")), _instant(row.get("kickoff"))
        if (
            not tip
            or tip >= now
            or not row.get("id")
            or type(row.get("revision")) is not int
            or info.get("id") != row["id"]
            or _instant(info.get("kickoff")) != tip
            or not info.get("league")
            or not info.get("home")
            or not info.get("away")
            or info["home"] == info["away"]
        ):
            continue
        key, fixture = (row["id"], row["revision"]), dict(row, kickoff=tip)
        if info.get("sport", "football") == "football":
            sports[key] = fixture
            if info["league"] in ESPN_FOOTBALL:
                research[key] = fixture
        elif info.get("sport") == "basketball":
            (college_fixtures if info["league"] in college.LEAGUES else pro)[key] = fixture
    candidates = defaultdict(list)
    for read, inputs in (
        (_football, sports),
        (_college, college_fixtures),
        (_professional, pro),
        (_research, research),
    ):
        for key, proof in read(connection, inputs, now):
            if proof:
                candidates[key].append(proof)
    from .espn_fixture_results import ongoing_results

    statuses = {}
    for key, status in ongoing_results(connection, research, now).items():
        if status["state"] == "final":
            candidates[key].append(status)
        else:
            statuses[key] = status
    registered = {key: proofs[0] for key, proofs in candidates.items() if key in college_fixtures}
    archive_issues = []
    for key, game, evidence in college_result_archive.retained(
        connection, college_fixtures, now, registered, archive_issues
    ):
        if game["state"] == "cancelled":
            statuses[key] = {
                "state": "cancelled",
                "verified": True,
                "research_only": True,
                "basis": "college_sealed_scoreboards",
                "reason": "registered_official_game_cancelled",
                "description": "ESPN 同场记分板确认取消，未产生终场比分。",
                "official_id": game["id"],
                "home_id": game["home_id"],
                "away_id": game["away_id"],
                "observed_at": evidence["final_observed_at"],
                **evidence,
            }
            continue
        proof = _proof(
            college_fixtures[key],
            now,
            basis="college_sealed_scoreboards",
            official_id=game["id"],
            home_id=game["home_id"],
            away_id=game["away_id"],
            home=game["home_score"],
            away=game["away_score"],
            observed=evidence["final_observed_at"],
            source="retained_espn_college_scoreboards",
        )
        if proof:
            candidates[key].append(proof | evidence | {"research_only": True})
    out = {}
    for key, proofs in candidates.items():
        if len({(p["home_score"], p["away_score"]) for p in proofs}) > 1:
            out[key] = {
                "state": "conflict",
                "verified": False,
                "reason": "retained_final_scores_conflict",
                "sources": sorted({p["basis"] for p in proofs}),
            }
        else:
            out[key] = min(proofs, key=lambda p: (PRIORITY.index(p["basis"]), _instant(p["observed_at"])))
    for key, status in statuses.items():
        if key in out and out[key]["state"] == "final" and status["state"] in {"postponed", "cancelled"}:
            out[key] = {
                "state": "conflict",
                "verified": False,
                "reason": "retained_terminal_states_conflict",
                "description": "已封存的终场比分与此场的延期或取消记录冲突。",
                "sources": [out[key]["basis"], status["basis"]],
            }
        elif key not in out or status["state"] == "conflict":
            out[key] = status
        else:
            out[key]["research_collection"] = status
    for issue in archive_issues:
        key = (issue["fixture_id"], issue["revision"])
        if errors is not None:
            errors.append(issue)
        if key in out:
            out[key]["source_issues"] = [issue]
        else:
            out[key] = {"state": issue["reason"], "verified": False, "source_issues": [issue]}
    return out
