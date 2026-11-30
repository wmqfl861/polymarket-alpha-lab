"""Read already captured NBA evidence for research feedback and same-game model scoring."""

from __future__ import annotations

import math
import re
from collections import Counter, defaultdict
from contextlib import closing, nullcontext
from datetime import UTC, date, datetime, timedelta
from statistics import fmean

from .basketball_study.daily import CACHE
from .basketball_study.models import ET
from .basketball_study.public_data import (
    document_digest,
    numeric_id,
    record,
    stamp,
    utc_iso,
)
from .sports_paper_portfolio_store import StoreError
from .sports_settlement.basketball import (
    _news_source,
    _verified_model,
    validate_news_baseline,
)
from .sports_settlement.forward import STUDY
from .sports_settlement.models import NBA_RATINGS_VERSION, NBA_VERSION, quote
from .store_psycopg import connect_sports_paper_peer, optional_driver_errors

MAX_EVIDENCE = 8
RELATIONS = """
SELECT coalesce(has_table_privilege(to_regclass('football_notify.basketball_forward_snapshot'),'SELECT'),false) AS shots,
       coalesce(has_table_privilege(to_regclass('football_notify.basketball_forward_result'),'SELECT'),false) AS results,
       coalesce(has_table_privilege(to_regclass('football_notify.source_cache'),'SELECT'),false) AS cache,
       coalesce(has_table_privilege(to_regclass('football_notify.job'),'SELECT'),false) AS notes
"""
SHOTS = """
WITH occurrences AS (
    SELECT DISTINCT ON (coalesce(s.fixture->'basketball_official'->>'id',s.fixture_key),s.kickoff)
           s.fixture_key,s.fixture_revision,s.kickoff,s.started_at,s.captured_at,
           s.fixture->>'id' AS embedded_key,s.fixture->>'kickoff' AS fixture_tip,
           s.fixture->'basketball_official' AS official,s.fixture->'model' AS baseline,
           s.fixture->'nba_ratings_model' AS ratings,s.fixture->'basketball_news_baseline' AS news
    FROM football_notify.basketball_forward_snapshot s
    WHERE s.study_key=%(study)s AND s.league='nba' AND s.phase='forward'
      AND s.kickoff >= %(start)s AND s.kickoff <= %(through)s AND s.captured_at<=%(cut)s
      AND s.started_at>=s.kickoff-interval '30 minutes' AND s.started_at<=s.captured_at
      AND s.captured_at<s.kickoff-interval '20 minutes'
    ORDER BY coalesce(s.fixture->'basketball_official'->>'id',s.fixture_key),s.kickoff,s.captured_at,s.sample_id
)
SELECT * FROM occurrences ORDER BY kickoff DESC,fixture_key,fixture_revision LIMIT %(limit)s
"""
FINALS = """
SELECT r.fixture_key,r.fixture_revision,r.evidence->'official_fixture' AS official,
       min(r.observed_at) AS observed_at
FROM football_notify.basketball_forward_result r
WHERE r.study_key=%(study)s AND r.league='nba' AND r.fixture_key=ANY(%(keys)s)
  AND r.observed_at>%(start)s AND r.observed_at<=%(cut)s AND r.result IN ('win','loss')
  AND r.evidence->>'market_kind'='match_winner'
GROUP BY r.fixture_key,r.fixture_revision,r.evidence->'official_fixture'
ORDER BY observed_at,r.fixture_key,r.fixture_revision LIMIT %(limit)s
"""
CACHED_FINALS = """
SELECT selected.eid, c.payload->'nba_final_games'->selected.eid AS final
FROM football_notify.source_cache c CROSS JOIN unnest(%s::text[]) AS selected(eid)
WHERE c.cache_key=%s AND (c.payload->'nba_final_games') ? selected.eid
"""
NOTES = """
SELECT e->>'fixture_key' AS fixture_key,e->>'revision' AS revision,e->>'kickoff' AS game_tip,
       e->>'official_id' AS eid,e->>'market_id' AS market,e->>'token_id' AS token,
       e->'player_news_review' AS review,j.starts_at,j.accepted_at
FROM football_notify.job j CROSS JOIN LATERAL jsonb_array_elements(
   CASE WHEN jsonb_typeof(j.detail->'evidence')='array' THEN j.detail->'evidence' ELSE '[]'::jsonb END) e
WHERE j.stage='note' AND j.state='accepted' AND j.detail->>'kind'='verified_owner_focus'
  AND j.starts_at>=%(start)s AND j.starts_at<=j.accepted_at AND j.accepted_at<=%(cut)s
  AND e->>'sport'='basketball' AND e->>'league'='NBA' AND e->>'fixture_key'=ANY(%(keys)s)
  AND e ? 'player_news_review'
ORDER BY j.accepted_at DESC,j.key,e->>'official_id',e->>'market_id',e->>'token_id'
LIMIT %(limit)s
"""


def _initial(as_of, lookback_days, max_games):
    return {
        "sport": "basketball",
        "league": "nba",
        "study": STUDY,
        "status": "source_unavailable",
        "as_of": utc_iso(as_of),
        "lookback_days": lookback_days,
        "max_games": max_games,
        "candidate_scope": "nba_registered_team_models_only",
        "coverage": {},
        "model_comparison": None,
        "evidence": [],
        "limitations": [
            "nba_injury_probability_model_uncalibrated",
            "ratings_do_not_use_player_news",
            "nba_evidence_does_not_select_european_soccer_models",
        ],
    }


def _home_probability(info, official, cut, *, ratings):
    model = _verified_model(info, official, cut, ratings=ratings)
    version = NBA_RATINGS_VERSION if ratings else NBA_VERSION
    if model is None or model["model_version"] != version:
        return None
    prediction = quote(model, "match_winner", None, "home")
    if prediction and 0 < prediction["model_median"] < 1:
        return prediction["model_median"]
    return None


def _source_game(row, as_of):
    tip, started, cut = row["kickoff"], row["started_at"], row["captured_at"]
    official = record(row["official"])
    if (
        not tip - timedelta(minutes=30) <= started <= cut < tip - timedelta(minutes=20)
        or cut > as_of
        or row["fixture_key"] != row["embedded_key"]
        or stamp(row["fixture_tip"]) != tip
        or official.get("state") != "scheduled"
        or official.get("provider") != "espn:nba"
        or stamp(official.get("kickoff")) != tip
        or not all(
            isinstance(official.get(k), str) and numeric_id(official[k]) for k in ("id", "home_id", "away_id")
        )
        or official["home_id"] == official["away_id"]
    ):
        return None
    info = {
        "league": "nba",
        "id": row["fixture_key"],
        "kickoff": row["fixture_tip"],
        "basketball_official": official,
        "model": row["baseline"],
        "nba_ratings_model": row["ratings"],
    }
    source = _news_source(info, official)
    schedule_at = stamp(official.get("schedule_observed_at"))
    if official.get("schedule_source") != source or schedule_at is None or schedule_at > cut:
        return None
    news = validate_news_baseline(info, row["news"])
    if news and stamp(news["observed_at"]) > cut:
        news = None
    return {
        "official": official,
        "source": source,
        "tip": tip,
        "cut": cut,
        "news": news,
        "baseline": _home_probability(info, official, cut, ratings=False),
        "ratings": _home_probability(info, official, cut, ratings=True),
    }


def _score(value):
    return isinstance(value, int) and not isinstance(value, bool) and value > 0


def _covers_tip(fact, published, tip):
    if published is None:
        return False
    day = tip.astimezone(ET).date()
    estimate = fact.get("estimated_return_date")
    if estimate is None:
        return published.astimezone(ET).date() == day
    try:
        return date.fromisoformat(estimate) > day
    except (TypeError, ValueError):
        return False


def _outcome(game, results, cached, as_of):
    official, tip = game["official"], game["tip"]
    scores = set()
    for result in results:
        final = record(result["official"])
        if (
            tip < result["observed_at"] <= as_of
            and final.get("state") == "final"
            and stamp(final.get("kickoff")) == tip
            and all(final.get(k) == official[k] for k in ("provider", "id", "home_id", "away_id"))
            and all(_score(final.get(k)) for k in ("home_score", "away_score"))
        ):
            scores.add((final["home_score"], final["away_score"]))
    final = record(cached)
    observed = stamp(final.get("final_observed_at"))
    if (
        observed
        and tip < observed <= as_of
        and final.get("event_id") == official["id"]
        and stamp(final.get("started")) == tip
        and final.get("home") == official.get("home_code")
        and final.get("away") == official.get("away_code")
        and official.get("home_code")
        and official.get("away_code")
        and _score(final.get("home_pts"))
        and _score(final.get("away_pts"))
    ):
        scores.add((final["home_pts"], final["away_pts"]))
    if len(scores) != 1:
        return None
    home, away = scores.pop()
    return home > away if home != away else None


def _verified_role(game, fact, listed_reports, reviewed):
    official = game["official"]
    team, player, side = fact.get("team_id"), fact.get("player_id"), fact.get("team_side")
    published = stamp(fact.get("report_published_at"))
    observed = stamp(fact.get("observed_at"))
    digest = fact.get("availability_snapshot_sha256")
    news = game["news"]
    if (
        side not in ("home", "away")
        or team != official[side + "_id"]
        or not isinstance(player, str)
        or not numeric_id(player)
        or not isinstance(fact.get("player"), str)
        or not 1 <= len(fact["player"].strip()) <= 48
        or fact.get("source") != game["source"]
        or fact.get("source_fixture_id") != official["id"]
        or fact.get("availability") != "out"
        or fact.get("listed_status") != "out"
        or (team, player, "out", published) not in listed_reports
        or published is None
        or observed is None
        or not published <= observed <= reviewed
        or not _covers_tip(fact, published, game["tip"])
        or not isinstance(digest, str)
        or not re.fullmatch(r"[a-f0-9]{64}", digest)
        or (observed == stamp(news["observed_at"]) and digest != news["sha256"])
    ):
        return None

    categories = record(fact.get("roles"))
    if not categories or any(
        k not in {"pointsPerGame", "assistsPerGame"}
        or type(v) not in (int, float)
        or not math.isfinite(v)
        or v <= 0
        for k, v in categories.items()
    ):
        return None
    prev = record(fact.get("last_appearance"))
    played, archived = stamp(prev.get("kickoff")), stamp(prev.get("observed_at"))
    minutes = prev.get("minutes")
    eid = prev.get("id")
    if (
        not isinstance(eid, str)
        or not numeric_id(eid)
        or eid == official["id"]
        or prev.get("source") != _news_source({"league": "nba"}, {"provider": "espn:nba", "id": eid})
        or prev.get("player_id") != player
        or prev.get("team_id") != team
        or not all(isinstance(prev.get(k), str) and numeric_id(prev[k]) for k in ("home_id", "away_id"))
        or team not in (prev["home_id"], prev["away_id"])
        or prev["home_id"] == prev["away_id"]
        or not _score(prev.get("home_score"))
        or not _score(prev.get("away_score"))
        or prev["home_score"] == prev["away_score"]
        or type(prev.get("starter")) is not bool
        or type(minutes) not in (float, int)
        or not 0 < minutes <= 100
        or played is None
        or archived is None
        or not observed - timedelta(days=7) <= played < published
        or not played < archived <= reviewed
    ):
        return None
    if prev.get("appearance_evidence_sha256") != document_digest(
        {k: v for k, v in prev.items() if k != "appearance_evidence_sha256"}
    ):
        return None
    return {
        "athlete_source_id": "espn:nba:athlete:" + player,
        "side": side,
        "offensive_leader": sorted(categories),
        "previous_minutes": minutes,
        "report_published_at": utc_iso(published),
        "previous_appearance_sha256": prev["appearance_evidence_sha256"],
        "previous_game_source": prev["source"],
        "previous_starter": prev["starter"],
    }


def _verified_roles(game, notes, fixture_key):
    """Match selected focus-note receipts to the signed occurrence and its earlier player box."""
    if not game["news"]:
        return []
    listed = {(team, player, status, stamp(at)) for team, player, status, at in game["news"]["reports"]}
    roles, conflicting = {}, set()
    for note in notes:
        review = record(note["review"])
        reviewed = stamp(review.get("observed_at"))
        if (
            note["eid"] != game["official"]["id"]
            or stamp(note["game_tip"]) != game["tip"]
            or reviewed is None
            or not reviewed <= note["starts_at"] <= note["accepted_at"] <= game["cut"]
            or review.get("fixture_key") != fixture_key
            or review.get("market_id") != note["market"]
            or review.get("token_id") != note["token"]
            or not isinstance(review.get("evidence"), list)
        ):
            continue
        for item in review["evidence"][:80]:
            role = _verified_role(game, record(item), listed, reviewed)
            if role is None:
                continue
            athlete = role["athlete_source_id"]
            previous = roles.setdefault(athlete, role)
            # Repeated independent reads have different receipt clocks/hashes even for an identical box.
            for field in (
                "side",
                "offensive_leader",
                "previous_game_source",
                "previous_minutes",
                "previous_starter",
            ):
                if previous[field] != role[field]:
                    conflicting.add(athlete)
                    break
    return [role for athlete, role in sorted(roles.items()) if athlete not in conflicting]


def _metrics(pairs, model):
    if not pairs:
        return None
    return {
        "brier": fmean((p[model] - p["home_win"]) ** 2 for p in pairs),
        "log_loss": fmean(-math.log(p[model] if p["home_win"] else 1 - p[model]) for p in pairs),
    }


def _collect(connection, report, start, as_of, max_games):
    access = connection.execute(RELATIONS).fetchone()
    if not access["shots"]:
        return report
    params = {
        "study": STUDY,
        "start": start,
        "through": as_of + timedelta(minutes=30),
        "cut": as_of,
        "limit": max_games + 1,
    }
    rows = connection.execute(SHOTS, params).fetchall()
    report["status"] = "available" if rows else "no_registered_games"
    coverage = {
        "games_examined": min(len(rows), max_games),
        "window_truncated": len(rows) > max_games,
        "valid_occurrences": 0,
        "signed_status_snapshots": 0,
        "both_teams_list_players": 0,
        "games_with_listed_out": 0,
        "games_with_verified_leader_and_previous_minutes": 0,
        "original_forecasts": 0,
        "ratings_forecasts": 0,
        "verified_outcomes": 0,
        "source_access": access,
    }
    report["coverage"] = coverage
    if not rows:
        return report
    games = {}
    for row in rows[:max_games]:
        game = _source_game(row, as_of)
        if game:
            games[row["fixture_key"], row["fixture_revision"], row["kickoff"]] = game
    coverage["valid_occurrences"] = len(games)
    if not games:
        report["status"] = "no_verified_occurrences"
        return report
    params = params | {"keys": sorted({k for k, _, _ in games}), "limit": 16 * max_games + 1}
    grouped_results, grouped_notes, cached = defaultdict(list), defaultdict(list), {}
    if access["results"]:
        results = connection.execute(FINALS, params).fetchall()
        # Unknown omitted contradictory results cannot certify an outcome.
        if len(results) >= params["limit"]:
            report["limitations"].append("settlement_read_truncated")
        else:
            for r in results:
                grouped_results[r["fixture_key"], r["fixture_revision"]].append(r)
    if access["cache"]:
        ids = [game["official"]["id"] for game in games.values()]
        cached = {r["eid"]: r["final"] for r in connection.execute(CACHED_FINALS, (ids, CACHE)).fetchall()}
    if access["notes"]:
        notes = connection.execute(NOTES, params | {"start": start - timedelta(days=7)}).fetchall()
        if len(notes) >= params["limit"]:
            report["limitations"].append("selected_role_notes_truncated")
        for r in notes[: params["limit"] - 1]:
            grouped_notes[r["fixture_key"], str(r["revision"])].append(r)
    pairs, evidence = [], []
    for (key, rev, _), g in games.items():
        official, news = g["official"], g["news"]
        statuses = Counter((team, status) for team, _, status, _ in news["reports"]) if news else Counter()
        both = len({team for team, _ in statuses}) == 2
        roles = _verified_roles(g, grouped_notes[key, str(rev)], key)
        win = _outcome(g, grouped_results[key, rev], cached.get(official["id"]), as_of)
        coverage["signed_status_snapshots"] += bool(news)
        coverage["both_teams_list_players"] += both
        coverage["games_with_listed_out"] += any(status == "out" for _, status in statuses)
        coverage["games_with_verified_leader_and_previous_minutes"] += bool(roles)
        coverage["original_forecasts"] += g["baseline"] is not None
        coverage["ratings_forecasts"] += g["ratings"] is not None
        coverage["verified_outcomes"] += win is not None
        if win is not None and g["baseline"] is not None and g["ratings"] is not None:
            pairs.append({"home_win": win, "baseline": g["baseline"], "ratings": g["ratings"]})
        eid = official["id"]
        evidence.append(
            {
                "source_id": f"espn:nba:{eid}:t30:{int(g['tip'].timestamp())}",
                "source_url": g["source"],
                "kickoff": utc_iso(g["tip"]),
                "captured_at": utc_iso(g["cut"]),
                "status": "verified_prior_role"
                if roles
                else ("listed_status_only" if news else "availability_unverified"),
                "news_observed_at": news["observed_at"] if news else None,
                "news_sha256": news["sha256"] if news else None,
                "both_teams_list_players": both,
                "listed_out_by_side": {
                    side: statuses[official[side + "_id"], "out"] for side in ("home", "away")
                }
                if news
                else None,
                "verified_roles": roles[:4],
            }
        )
    if not coverage["games_with_verified_leader_and_previous_minutes"]:
        report["limitations"].append("no_verified_player_role_minutes_in_window")
    report["limitations"].append("role_notes_are_selected_not_population_coverage")
    report["evidence"] = sorted(
        evidence,
        key=lambda e: (e["status"] == "verified_prior_role", e["kickoff"], e["source_id"]),
        reverse=True,
    )[:MAX_EVIDENCE]
    report["model_comparison"] = {
        "cohort": "same_game_registered_T30_home_win_with_later_official_score",
        "paired_games": len(pairs),
        NBA_VERSION: _metrics(pairs, "baseline"),
        NBA_RATINGS_VERSION: _metrics(pairs, "ratings"),
    }
    return report


def collect_nba_news_iteration(
    connection=None, *, as_of: datetime, lookback_days: int = 30, max_games: int = 256
) -> dict:
    """Use the caller's sports research peer, or open its registered read-only binding."""
    if not isinstance(as_of, datetime) or as_of.utcoffset() is None:
        raise ValueError("NBA evidence requires an offset-aware as_of")
    if (
        type(lookback_days) is not int
        or not 1 <= lookback_days <= 90
        or type(max_games) is not int
        or not 1 <= max_games <= 512
    ):
        raise ValueError("NBA evidence lookback must be 1–90 days and max_games must be 1–512")
    as_of = as_of.astimezone(UTC)
    report = _initial(as_of, lookback_days, max_games)
    try:
        resource = (
            closing(connect_sports_paper_peer(read_only=True))
            if connection is None
            else nullcontext(connection)
        )
        with resource as peer, peer.transaction():
            return _collect(peer, report, as_of - timedelta(days=lookback_days), as_of, max_games)
    except (StoreError, OSError, *optional_driver_errors()):
        # Driver messages and deployment bindings can contain private host information.
        return _initial(as_of, lookback_days, max_games)
