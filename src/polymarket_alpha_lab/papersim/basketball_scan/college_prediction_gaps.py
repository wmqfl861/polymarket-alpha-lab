"""Revisit missing NCAA forecasts using retained ESPN scoreboards and the registered ratings."""

from collections import Counter
from contextlib import closing
from datetime import UTC, timedelta
from pathlib import Path
from os import environ
from urllib.parse import urlencode
import argparse
import json
import subprocess
import sys
import time

from .. import operating_sports_capture as operating
from ..sports_focus_archive import Originals
from ..sports_paper_portfolio_store import jsonb
from ..sports_settlement import college, college_forward, database
from ..store_psycopg import connect_managed, connect_sports_paper_peer
from .prediction_report import _college_projection, _current_college_ratings, _instant, college_diagnostic_key, college_forecasts

REFRESH_KEY = "basketball/college-prediction-diagnostic-refresh/v1"
INTERVAL = timedelta(minutes=10)


def _sealed_scoreboards(study, fixtures, as_of):
    originals = Originals(study)
    days = {(row["info"]["league"], college.season_day(row["kickoff"]) - timedelta(days=offset))
            for row in fixtures for offset in (0, 1)}
    boards, references = {}, {}
    for league, day in sorted(days):
        params = urlencode({"dates": day.strftime("%Y%m%d"), "limit": 1000, "groups": 50})
        url = f"{operating.ESPN}/{operating.ESPN_CODES[league]}/scoreboard?{params}"
        request = operating.MarketStore.validate_request(url, None)
        retained = originals.by_request(request, as_of - timedelta(days=7), as_of)
        if not retained:
            continue
        ref = retained[-1][0]
        receipt, payload = originals.response(ref)
        if receipt.get("request") != request:
            raise ValueError("college_scoreboard_request_mismatch")
        parsed = college_forward.parse_scoreboard(league, day, url, payload, _instant(ref["received_at"]), limit=1000)
        if parsed is not None:
            boards[league, day] = parsed
            references[league, day] = {"source": url, **ref}
    return boards, references


def _diagnose(fixture, as_of, event_days, references, ratings, through):
    info, tip = fixture["info"], fixture["kickoff"]
    league, day = info["league"], college.season_day(tip)
    games = event_days[league, day]
    match = college_forward._matching_fixture(info, games, tip, as_of=as_of)
    refs = [references[league, d] for d in (day - timedelta(days=1), day) if (league, d) in references]
    evidence = {"scoreboards": refs, "ratings_through": through.isoformat()}
    row = {"fixture_key": fixture["id"], "revision": fixture["revision"], "league": league, "kickoff": tip.isoformat(),
           "model_version": college.VERSION, "checked_at": as_of.isoformat(),
           "valid_until": min(tip, as_of + database.FIXTURE_FRESHNESS).isoformat(), "evidence": evidence}
    if not match:
        reason = "scheduled_team_time_identity_unverified" if (league, day) in references else "board_unavailable"
        return row | {"reason": reason}
    evidence["official_id"] = match["id"]
    evidence["official_home_id"] = match["home_id"]
    evidence["official_away_id"] = match["away_id"]
    identity_observed = _instant(match.get("team_identity_observed_at"))
    if identity_observed:
        evidence["team_identity_observed_at"] = match["team_identity_observed_at"]
    if league not in ratings:
        return row | {"reason": "history_gap"}
    states, observed = ratings[league]
    home, away = match["home_id"], match["away_id"]
    evidence["rated_games"] = {side: states.get(match[side + "_id"], (0, 0))[1] for side in ("home", "away")}
    evidence["minimum_rated_games"] = college.MIN_GAMES
    if not college.eligible(states, home, away):
        return row | {"reason": "team_history_sparse"}
    board = games[match["id"]][1]
    observed = max(observed, board["observed_at"])
    if identity_observed:
        observed = max(observed, identity_observed)
    return row | {"official_id": match["id"], "home_id": home, "away_id": away, "neutral": match["neutral"],
                  "source": "registered_model_sealed_scoreboard", "source_url": board["url"], "observed_at": observed.isoformat(),
                  "ratings_through": through.isoformat(),
                  "home_probability": college.probability(states, home, away, match["neutral"])}


def _missing_fixtures(connection, as_of, hours, only_due):
    if type(hours) is not int or not 1 <= hours <= 72:
        raise ValueError("college_diagnostic_horizon_invalid")
    as_of = _instant(as_of)
    if not as_of:
        raise ValueError("college_diagnostic_time_invalid")
    fixtures = connection.execute("""
        SELECT id, revision, kickoff, info FROM football_notify.fixture
        WHERE info->>'sport'='basketball' AND info->>'league'=ANY(%s) AND fixture_state='scheduled'
          AND kickoff > %s AND kickoff <= %s AND missing_scans < 2 AND last_seen BETWEEN %s AND %s
        ORDER BY kickoff, id
        """, (sorted(college.LEAGUES), as_of, as_of + timedelta(hours=hours), as_of - database.FIXTURE_FRESHNESS, as_of)
    ).fetchall()
    current = college_forecasts(connection, fixtures, as_of)
    missing = []
    for fixture in fixtures:
        known = current.get(fixture["id"], {})
        if "home_probability" in known and _college_projection(fixture["info"], known, as_of, fixture["kickoff"])["probabilities"]:
            continue
        valid_until = _instant(known.get("valid_until"))
        if only_due and (known.get("source") == "latest_college_scan"
                         or valid_until and valid_until >= min(fixture["kickoff"], as_of + INTERVAL)):
            continue
        missing.append(fixture)
    return missing


def refresh(connection, study, as_of, *, hours=24, persist=False, missing=None):
    """Inspect archived data only. Persisting writes fixture-specific diagnostics to the sports research cache."""
    as_of = _instant(as_of)
    if missing is None:
        missing = _missing_fixtures(connection, as_of, hours, only_due=False)
    if not missing:
        return []
    boards, references = _sealed_scoreboards(study, missing, as_of)
    domains = {(f["info"]["league"], college.season_day(f["kickoff"])) for f in missing}
    events = {key: college_forward._event_day(boards, *key)[0] for key in domains}
    through = college.season_day(as_of) - timedelta(days=2)
    ratings = _current_college_ratings(connection, {league for league, _ in domains}, as_of, through)
    diagnostics = []
    for fixture in missing:
        result = _diagnose(fixture, as_of, events, references, ratings, through)
        diagnostics.append(result | {"home": fixture["info"]["home"], "away": fixture["info"]["away"]})
        if persist and result["evidence"]["scoreboards"]:
            connection.execute("""
                INSERT INTO football_notify.source_cache AS cache (cache_key, payload)
                SELECT %s,%s FROM football_notify.fixture
                WHERE id=%s AND revision=%s AND kickoff=%s AND fixture_state='scheduled' AND kickoff>clock_timestamp()
                ON CONFLICT(cache_key) DO UPDATE SET payload=EXCLUDED.payload
                WHERE (cache.payload->>'checked_at')::timestamptz < (EXCLUDED.payload->>'checked_at')::timestamptz
                """, (college_diagnostic_key(fixture["id"], fixture["revision"]), jsonb(result),
                      fixture["id"], fixture["revision"], fixture["kickoff"]))
    return diagnostics


def maintain(connection, now, *, hours=24, budget_seconds=2.0, study_root=None):
    """Run the optional archive check without delaying or rolling back other sports' work."""
    started = time.monotonic()
    now = _instant(now)
    if now is None or type(hours) is not int or not 1 <= hours <= 72 or not 0 < budget_seconds <= 60:
        raise ValueError("invalid college diagnostic window or budget")
    result = {"state": "unavailable"}
    try:
        with connection.transaction():
            # The previous completion and the lock both belong to this optional job.
            lock = connection.execute("SELECT pg_try_advisory_xact_lock(hashtextextended(%s,0)) AS acquired",
                                      (REFRESH_KEY,)).fetchone()
            if not lock["acquired"]:
                return {"state": "busy"}
            previous = connection.execute("SELECT payload FROM football_notify.source_cache WHERE cache_key=%s",
                                          (REFRESH_KEY,)).fetchone()
            last = _instant(previous["payload"].get("attempted_at")) if previous else None
            if last and timedelta(0) <= now - last < INTERVAL:
                return {"state": "not_due"}
            configured = study_root or environ.get("PAL_PREDICTION_STUDY_ROOT")
            if not configured:
                xdg = Path(environ.get("XDG_DATA_HOME", Path.home() / ".local" / "share"))
                configured = xdg / "polymarket-alpha-lab" / "euro-soccer"
            root = Path(configured)
            if not root.is_absolute() or "://" in str(configured) or not (root / ".local/postgres/instance.json").is_file():
                result = {"state": "study_unavailable"}
            else:
                # Only the registered local peer identity is handed to the child. Its own
                # transaction rolls back if time expires; ordinary prediction reads remain independent.
                identity = connection.execute("""
                    SELECT current_database() AS database, current_user AS role,
                           (SELECT nullif(setting,'0')::double precision / 1000
                            FROM pg_settings WHERE name='transaction_timeout')
                           - EXTRACT(epoch FROM clock_timestamp()-xact_start)::double precision AS time_left
                    FROM pg_stat_activity WHERE pid=pg_backend_pid()
                    """).fetchone()
                env = {key: environ[key] for key in ("HOME", "PATH", "LANG", "LC_ALL", "XDG_RUNTIME_DIR",
                                                     "DBUS_SESSION_BUS_ADDRESS") if key in environ}
                env.update(PYTHONPATH=str(Path(__file__).resolve().parents[3]), PYTHONDONTWRITEBYTECODE="1",
                           PAL_PG_DATABASE=identity["database"], PAL_PG_ROLE=identity["role"])
                remaining = budget_seconds - (time.monotonic() - started)
                if identity["time_left"] is not None:
                    remaining = min(remaining, identity["time_left"] - 0.3)
                    if remaining < 0.1:
                        return {"state": "deferred"}
                try:
                    if remaining <= 0:
                        raise subprocess.TimeoutExpired("college_diagnostics", budget_seconds)
                    completed = subprocess.run(
                        [sys.executable, "-B", "-m", f"{__package__}.college_prediction_gaps",
                         "--study-root", str(root), "--hours", str(hours), "--persist", "--only-due"],
                        stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                        env=env, text=True, timeout=remaining, check=False)
                    result = ({"state": "complete", **json.loads(completed.stdout)}
                              if completed.returncode == 0 else {"state": "study_unavailable"})
                except subprocess.TimeoutExpired:
                    result = {"state": "time_budget"}
            connection.execute("""
                INSERT INTO football_notify.source_cache(cache_key,payload) VALUES(%s,%s)
                ON CONFLICT(cache_key) DO UPDATE SET payload=excluded.payload
                """, (REFRESH_KEY, jsonb(result | {"attempted_at": now.isoformat()})))
    except Exception:
        # The normal report reads any available predictions and marks expired evidence for recheck.
        result = {"state": "unavailable"}
    return result | {"elapsed_seconds": round(time.monotonic() - started, 3)}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--study-root", required=True, type=Path)
    parser.add_argument("--hours", default=24, type=int)
    parser.add_argument("--persist", action="store_true")
    parser.add_argument("--only-due", action="store_true", help="Skip fresh diagnostics and print only the counts.")
    args = parser.parse_args()
    results = []
    with closing(connect_sports_paper_peer(read_only=not args.persist)) as sports, sports.transaction():
        as_of = database.db_now(sports)
        missing = _missing_fixtures(sports, as_of, args.hours, args.only_due)
        if missing:
            with closing(connect_managed(args.study_root)) as study, study.transaction():
                study.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
                results = refresh(sports, study, as_of, hours=args.hours, persist=args.persist, missing=missing)
    packet = {"as_of": as_of.astimezone(UTC).isoformat(), "hours": args.hours,
              "counts": dict(Counter(row.get("reason", "forecast") for row in results))}
    if not args.only_due:
        packet["fixtures"] = results
    print(json.dumps(packet, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
