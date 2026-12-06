"""Football scan and queue from the registered football_daily source."""
from __future__ import annotations

from collections import Counter
from . import database as store
from .calendar_access import CalendarAccess
from ..sports_paper_portfolio_store import jsonb as Jsonb
from .public_data import CONFIRMED_BASELINE, CONFIRMED_OPENED_AT, INITIAL_CONFIRMED_LINEUP, MODELED_LEAGUES
from datetime import UTC, datetime, timedelta
import json
import re
import unicodedata


SCAN_HOURS = 72
STATES = {"scheduled", "cancelled", "postponed", "started"}
BASKETBALL_BASELINE = "basketball_news_baseline"
SPORT_LABELS = {"football": "足球", "basketball": "篮球"}
LEGACY_DATE = (2026, 11, 22)
LEGACY_FIXTURES = {
    "5868133": ((13, 0), ("8634", "10205"), ("Barcelona", "巴塞罗那"), ("Villarreal", "比利亚雷亚尔")),
    "5781804": ((13, 30), ("8593", "10217"), ("Ajax", "阿贾克斯"), ("ADO Den Haag", "ADO 海牙")),
    "5802993": ((16, 15), ("8689", "9851"), ("Lorient", "洛里昂"), ("Rennes", "Stade Rennais", "雷恩")),
    "5795521": ((16, 30), ("8650", "10260"), ("Liverpool", "利物浦"), ("Manchester United", "Man United", "曼联")),
    "5802994": ((19, 45), ("8592", "8682"), ("Marseille", "Olympique Marseille", "Olympique de Marseille", "马赛"), ("Le Mans", "勒芒")),
}


def utc_iso(at):
    return at.astimezone(UTC).isoformat().replace("+00:00", "Z")


def text_line(value, cap=90):
    if not isinstance(value, str):
        return ""
    value = " ".join(value.split())
    value = "".join(ch for ch in value if unicodedata.category(ch)[0] != "C")
    return value if len(value) <= cap else value[:cap - 1] + "…"


def normalized_team(value):
    if not isinstance(value, str):
        return ""
    value = unicodedata.normalize("NFKD", value).casefold()
    parts = re.findall(r"[^\W_]+", "".join(ch for ch in value if not unicodedata.combining(ch)))
    return "".join(part for part in parts if part not in {"afc", "fc", "cf", "1901"})


def team_pair_matches(left, right):
    for side in ("home", "away"):
        keys = (f"fotmob_{side}_id", f"{side}_id")
        direct = next((key for key in keys if left.get(key) and right.get(key)), None)
        if direct:
            if str(left[direct]) != str(right[direct]):
                return False
        else:
            left_names = {normalized_team(left.get(key)) for key in (side, f"{side}_alias")}
            right_names = {normalized_team(right.get(key)) for key in (side, f"{side}_alias")}
            if not (left_names & right_names) - {""}:
                return False
    return True


def historical_kickoff(pin):
    return datetime(*LEGACY_DATE, *pin[0], tzinfo=UTC)


def historical_owner(info, kickoff):
    if info.get("sport", "football") != "football":
        return None
    for fixture_id, pin in LEGACY_FIXTURES.items():
        if kickoff != historical_kickoff(pin):
            continue
        fotmob_id = info.get("fixture_id")
        if fotmob_id and str(fotmob_id) != fixture_id:
            continue
        actual_teams = tuple(str(info[key]) for key in ("fotmob_home_id", "fotmob_away_id") if info.get(key))
        if len(actual_teams) == 2:
            if actual_teams == pin[1]:
                return fixture_id
            continue
        home = {normalized_team(info.get("home")), normalized_team(info.get("home_alias"))}
        away = {normalized_team(info.get("away")), normalized_team(info.get("away_alias"))}
        if home.intersection(map(normalized_team, pin[2])) and away.intersection(map(normalized_team, pin[3])):
            return fixture_id
    return None


def validated_observations(fixtures, start, end):
    valid, rejected = [], 0
    for item in fixtures:
        try:
            if not isinstance(item, dict):
                raise ValueError("invalid fixture")
            kickoff = store.timestamp(item.get("kickoff"))
            if not start <= kickoff < end:
                continue
            if not isinstance(item.get("id"), str) or not item["id"] or len(item["id"]) > 240:
                raise ValueError("invalid fixture key")
            if not text_line(item.get("home")) or not text_line(item.get("away")):
                raise ValueError("invalid teams")
            if not isinstance(item.get("league"), str) or not item["league"]:
                raise ValueError("invalid competition")
            if item.get("sport", "football") not in SPORT_LABELS:
                raise ValueError("invalid sport")
            if item.get("state", "scheduled") not in STATES:
                raise ValueError("invalid fixture state")
            payload = dict(item)
            for reserved in ("review_context", CONFIRMED_BASELINE, "review_verified_move", "_paper_scopes", BASKETBALL_BASELINE):
                payload.pop(reserved, None)
            payload["kickoff"] = utc_iso(kickoff)
            encoded = json.dumps(payload, ensure_ascii=False, allow_nan=False).encode("utf-8")
            if len(encoded) > 256_000 or b"\\u0000" in encoded:
                raise ValueError("invalid fixture encoding")
            valid.append((payload, kickoff))
        except (ValueError, TypeError, OverflowError):
            rejected += 1
    return valid, rejected


def limited_stats(value, depth=0):
    if isinstance(value, dict) and depth < 3:
        return {text_line(key, 48): limited_stats(val, depth + 1) for key, val in list(value.items())[:30]}
    if isinstance(value, (bool, int)) or value is None:
        return value
    return text_line(value, 96) if isinstance(value, str) else None


def scan_summary(stats, fixtures, rejected, *, modeled_leagues=MODELED_LEAGUES, model_keys=("model",)):
    acquisition_partial = stats.get("partial") is not False or rejected != 0
    scheduled_model_fixtures = [
        item for item, _ in fixtures
        if item.get("league") in modeled_leagues and item.get("state", "scheduled") == "scheduled"
    ]

    def has_model(item):
        return any(isinstance(item.get(key), dict) and bool(item[key]) for key in model_keys)

    modeled_fixtures = sum(has_model(item) for item in scheduled_model_fixtures)
    required_fixtures = len(scheduled_model_fixtures)
    missing_fixtures = required_fixtures - modeled_fixtures
    model_partial = stats.get("model_partial") is True
    if required_fixtures == 0:
        model_state = "partial" if model_partial else "not_applicable"
    elif modeled_fixtures == 0:
        model_state = "blocked"
    elif model_partial or missing_fixtures:
        model_state = "partial"
    else:
        model_state = "complete"

    if acquisition_partial:
        state = "partial"
    elif model_state == "blocked":
        state = "blocked"
    elif model_state == "partial":
        state = "degraded"
    else:
        state = "complete"

    return {
        "state": state,
        "partial": acquisition_partial,
        "acquisition_state": "partial" if acquisition_partial else "complete",
        "model_partial": model_partial or missing_fixtures > 0,
        "model_state": model_state,
        "model_coverage": {
            "required": required_fixtures,
            "modeled": modeled_fixtures,
            "missing": missing_fixtures,
            "status": model_state,
        },
        "research_xg_modeled": sum(bool(item.get("pitchapi_research_model")) for item in scheduled_model_fixtures),
        "missing_model_reasons": dict(Counter(
            text_line(item.get("reason_code") or item.get("model_status") or item.get("reason") or "unknown")
            for item in scheduled_model_fixtures if not has_model(item)
        )),
        "calendar_source": limited_stats(stats.get("calendar_source")),
        "fixtures": len(fixtures),
        "leagues": len({item.get("league") for item, _ in fixtures}),
        "modeled": sum(has_model(item) for item, _ in fixtures),
        "highlighted": sum(item.get("highlight") is True for item, _ in fixtures),
        "matched": sum(bool(item.get("fixture_id")) for item, _ in fixtures),
        "rejected": rejected + (stats.get("rejected") if type(stats.get("rejected")) is int else 0),
        "window_start": limited_stats(stats.get("window_start")),
        "window_end": limited_stats(stats.get("window_end")),
        "sources": limited_stats(stats.get("sources")),
    }


def stage_windows(kickoff, watch, legacy_owner):
    advance_end = 90 if watch or legacy_owner else 15
    windows = [("advance", 180, advance_end)]
    if watch or legacy_owner:
        windows.extend((("t90", 90, 30), ("t30", 30, 0 if legacy_owner else 15)))
    windows.append(("safety", 15, 0))
    return [(stage, kickoff - timedelta(minutes=start), kickoff - timedelta(minutes=end)) for stage, start, end in windows]


def find_fixture(connection, info, kickoff):
    sport = info.get("sport", "football")
    row = connection.execute(
        "SELECT f.* FROM fixture_alias a JOIN fixture f ON f.id = a.fixture_key WHERE a.source_id = %s",
        (info["id"],),
    ).fetchone()
    if row:
        if row["info"].get("sport", "football") != sport:
            raise store.StoreError("fixture_alias_sport_mismatch")
        return row
    fotmob_id = str(info["fixture_id"]) if info.get("fixture_id") else ""
    rows = connection.execute(
        """
        SELECT * FROM fixture WHERE coalesce(info->>'sport', 'football') = %s
          AND (kickoff = %s OR (%s <> '' AND info->>'fixture_id' = %s AND kickoff > %s))
        """,
        (sport, kickoff, fotmob_id, fotmob_id, kickoff - timedelta(days=7)),
    ).fetchall()
    matching = [row for row in rows if row["info"].get("league") == info.get("league") and team_pair_matches(row["info"], info)]
    return matching[0] if len(matching) == 1 else None


def invalidate_jobs(connection, old, reason):
    connection.execute(
        """
        UPDATE job SET state = 'suppressed', reason = %s, lease_token = NULL, lease_until = NULL
        WHERE fixture_key = %s AND revision = %s AND state IN ('pending', 'leased')
        """,
        (reason, old["id"], old["revision"]),
    )


def replace_fixture(connection, info, kickoff, observed, *, old=None):
    old = old if old is not None else find_fixture(connection, info, kickoff)
    state = info.get("state", "scheduled")
    same_teams = old is not None and team_pair_matches(old["info"], info)
    same_clock = old is not None and old["kickoff"] == kickoff
    verified_move = old["info"].get("review_verified_move") if same_teams else None
    if (verified_move and state == "scheduled" and verified_move["previous"] == utc_iso(kickoff)
            and not info.get("review_verified_move") and not info.get("fixture_id")):
        # Wait for the schedule listing or an independent match to catch up with the verified move.
        return old
    if same_teams and same_clock and old["fixture_state"] != "scheduled" and state == "scheduled":
        # An active Gamma listing alone cannot overturn an explicit fixture-status check.
        state = old["fixture_state"]
    unchanged = same_teams and same_clock and old["fixture_state"] == state
    data = dict(info, kickoff=utc_iso(kickoff), state=state)
    data.pop(CONFIRMED_BASELINE, None)
    data.pop(CONFIRMED_OPENED_AT, None)
    data.pop(INITIAL_CONFIRMED_LINEUP, None)
    data.pop(BASKETBALL_BASELINE, None)
    if unchanged and old["info"].get("research") and not data.get("research"):
        for field in ("research", "fixture_id", "fotmob_home_id", "fotmob_away_id", "fotmob_league_id"):
            if field in old["info"]:
                data.setdefault(field, old["info"][field])
    if unchanged and old["info"].get("review_context") and not data.get("review_context"):
        data["review_context"] = old["info"]["review_context"]
    if unchanged and old["info"].get(CONFIRMED_BASELINE):
        data[CONFIRMED_BASELINE] = old["info"][CONFIRMED_BASELINE]
        if CONFIRMED_OPENED_AT in old["info"]:
            data[CONFIRMED_OPENED_AT] = old["info"][CONFIRMED_OPENED_AT]
        if INITIAL_CONFIRMED_LINEUP in old["info"]:
            data[INITIAL_CONFIRMED_LINEUP] = old["info"][INITIAL_CONFIRMED_LINEUP]
    if unchanged and data.get("sport") == "basketball" and old["info"].get(BASKETBALL_BASELINE):
        from .basketball import validate_news_baseline

        baseline_info = data
        if not data.get("basketball_official") and old["info"].get("id") == data["id"]:
            baseline_info = old["info"]
        baseline = validate_news_baseline(baseline_info, old["info"][BASKETBALL_BASELINE])
        if baseline:
            data[BASKETBALL_BASELINE] = baseline
    if unchanged and verified_move and not data.get("review_verified_move"):
        data["review_verified_move"] = verified_move
    if not unchanged:
        data.pop("review_context", None)
    if same_teams and not same_clock:
        model = data.get("model")
        if not isinstance(model, dict) or model.get("kickoff") != utc_iso(kickoff):
            data.pop("model", None)
    legacy_id = historical_owner(data, kickoff)
    highlighted = data.get("highlight") is True or legacy_id is not None or bool(unchanged and old["highlight"])
    watch = state == "scheduled" and (highlighted or data.get("watch") is True or bool(unchanged and old["watch"]))
    identity = old["id"] if old else info["id"]
    revision = old["revision"] + int(not unchanged) if old else 1
    first_seen = old["first_seen"] if unchanged else observed
    if data.get("fixture_source") == "pitchapi" and isinstance(data.get("pitchapi_calendar"), dict):
        data["pitchapi_calendar"] = {**data["pitchapi_calendar"], "fixture_revision": revision}
    if "pitchapi_lineup_observation" in data or (unchanged and "pitchapi_lineup_observation" in old["info"]):
        from .pitchapi_lineups import bind_revision

        bind_revision(data, old, revision, observed, unchanged=unchanged)
    saved = connection.execute(
        """
        INSERT INTO fixture (id, revision, kickoff, fixture_state, info, watch, highlight, first_seen, last_seen, legacy_id)
        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
        ON CONFLICT (id) DO UPDATE SET
          revision = excluded.revision, kickoff = excluded.kickoff, fixture_state = excluded.fixture_state,
          info = excluded.info, watch = excluded.watch, highlight = excluded.highlight,
          first_seen = excluded.first_seen, last_seen = excluded.last_seen, missing_scans = 0, legacy_id = excluded.legacy_id
        RETURNING *
        """,
        (identity, revision, kickoff, state, Jsonb(data), watch, highlighted, first_seen, observed, legacy_id),
    ).fetchone()
    connection.execute("INSERT INTO fixture_alias VALUES (%s, %s) ON CONFLICT DO NOTHING", (info["id"], saved["id"]))
    if old is not None and not unchanged:
        invalidate_jobs(connection, old, "fixture_schedule_or_identity_changed")
    if state == "scheduled":
        for stage, start, end in stage_windows(kickoff, watch, legacy_id):
            if observed < end:
                store.add_job(connection, stage, start, end, fixture=saved,
                              legacy_window=bool(legacy_id and stage in {"t90", "t30"}))
            elif stage == "advance":
                connection.execute(
                    """UPDATE job SET state = 'expired', reason = 'later_stage_open', lease_token = NULL, lease_until = NULL
                       WHERE fixture_key = %s AND revision = %s AND stage = 'advance' AND state IN ('pending', 'leased')""",
                    (saved["id"], saved["revision"]),
                )
    return saved


def scan(connection, *, preview=False, pitchapi_connection=None):
    from .public_data import discover

    store.binding(connection)
    if not preview and not store.lock_scan(connection):
        return {"state": "another_scan_running"}
    started = store.db_now(connection)
    end = started + timedelta(hours=SCAN_HOURS)
    try:
        access = CalendarAccess(store.CalendarEvents(connection), preview=preview)
        items, stats = discover(started, hours=SCAN_HOURS, source_cache=store.source_cache(connection),
                                calendar_access=access, pitchapi_connection=None if preview else pitchapi_connection)
        if not preview and pitchapi_connection is None:
            stats["sources"] = {**(stats.get("sources") or {}), "pitchapi_archive": {
                "state": "error", "reason": "pitchapi_archive_database_unavailable",
            }}
        observations, rejected = validated_observations(items, started, end)
        summary = scan_summary(stats, observations, rejected)
    except Exception:
        if not preview:
            store.save_scan_state(connection, started, store.db_now(connection), "failed", {"error": "public_discovery_unavailable"})
        raise store.StoreError("public_discovery_unavailable") from None
    result = "complete" if summary["state"] == "complete" else "partial"
    if preview:
        return summary
    with connection.transaction():
        store.lock_queue(connection)
        observed = store.db_now(connection)
        seen = [replace_fixture(connection, info, kickoff, observed)["id"] for info, kickoff in observations if kickoff > observed]
        if not summary["partial"]:
            connection.execute(
                """
                UPDATE fixture SET missing_scans = least(2, missing_scans + 1)
                WHERE kickoff > %s AND kickoff < %s AND fixture_state = 'scheduled'
                 AND coalesce(info->>'sport', 'football') = 'football'
                 AND last_seen < %s AND NOT (id = ANY(%s))
                """,
                (observed, end, started, seen),
            )
        store.save_source_cache(connection, stats.get("source_cache"))
        store.save_scan_state(connection, started, observed, result, summary)
    return summary
