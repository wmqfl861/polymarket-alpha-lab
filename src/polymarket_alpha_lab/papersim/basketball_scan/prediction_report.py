"""Read current basketball forecasts independently of the shortlist and its prices."""

from collections import defaultdict
from datetime import UTC, date, datetime, time, timedelta
from hashlib import sha256
from math import isfinite

from .. import basketball_league_calendars
from ..basketball_study import models
from ..basketball_study.public_data import number, record, rows, stamp, utc_iso
from ..sports_settlement import basketball, college, database
from ..sports_settlement.models import quote
from ..sports_settlement.service import LATEST_COLLEGE


COLLEGE_GAPS = frozenset({"board_unavailable", "scheduled_team_time_identity_unverified",
                         "team_history_sparse", "history_gap", "source_outside_pregame_window"})
COLLEGE_DIAGNOSTICS = "basketball/college-prediction-diagnostic/v1/"


def college_diagnostic_key(fixture_key, revision):
    return COLLEGE_DIAGNOSTICS + sha256(fixture_key.encode()).hexdigest() + "/" + str(revision)


def _instant(value):
    if isinstance(value, datetime):
        return value.astimezone(UTC) if value.utcoffset() is not None else None
    return stamp(value)


def _unavailable(reason):
    return {"probabilities": {}, "models": [], "reason": reason}


def _college_projection(info, saved, as_of, tip):
    if not saved:
        return _unavailable("college_forecast_missing")
    if saved.get("reason") == "college_diagnostic_refresh_due":
        return _unavailable("college_diagnostic_refresh_due") | {"last_evidence": saved["last_evidence"]}
    if "checked_at" in saved:
        checked, valid_until = _instant(saved["checked_at"]), _instant(saved.get("valid_until"))
        if not checked or not valid_until or not checked <= as_of < min(tip, valid_until):
            return _unavailable("college_diagnostic_expired")
    if saved.get("reason") in COLLEGE_GAPS:
        if (saved.get("fixture_key") == info.get("id") and saved.get("league") == info.get("league")
                and _instant(saved.get("kickoff")) == tip):
            result = _unavailable(saved["reason"])
            if "evidence" in saved:
                result["evidence"] = saved["evidence"]
            return result
        return _unavailable("college_forecast_missing")
    observed = _instant(saved.get("observed_at"))
    through = saved.get("ratings_through")
    if isinstance(through, str):
        try:
            through = date.fromisoformat(through)
        except ValueError:
            return _unavailable("college_ratings_cutoff_invalid")
    if (saved.get("model_version") != college.VERSION or saved.get("fixture_key") != info.get("id")
            or saved.get("league") != info.get("league") or _instant(saved.get("kickoff")) != tip
            or not all(saved.get(key) for key in ("official_id", "home_id", "away_id"))
            or saved["home_id"] == saved["away_id"] or type(saved.get("neutral")) is not bool):
        return _unavailable("college_forecast_identity_mismatch")
    if not observed or observed > as_of or observed >= tip:
        return _unavailable("college_forecast_time_invalid")
    first_day = college.season_day(as_of) - timedelta(days=3)
    if type(through) is not date or not first_day <= through <= college.season_day(observed) - timedelta(days=2):
        return _unavailable("college_ratings_cutoff_stale_or_invalid")
    home = saved.get("home_probability")
    if type(home) not in (float, int) or not 0 <= home <= 1:
        return _unavailable("college_probability_invalid")
    probabilities = {"home": home, "away": 1 - home}
    cutoff = datetime.combine(through + timedelta(days=4), time.min, college.ET)
    model = {"model_version": college.VERSION, "observed_at": utc_iso(observed),
             "ratings_through": through.isoformat(), "valid_until": utc_iso(min(tip, cutoff)), "probabilities": probabilities,
             "source": saved.get("source", "sealed_college_forecast"), "official_id": saved["official_id"]}
    return {"probabilities": probabilities, "models": [model], "reason": "research_only"}


def _total_lines(info, as_of):
    last_verified = {}
    for contract in rows(info.get("basketball_contracts")):
        line = number(contract.get("line"))
        if (contract.get("market_kind") == "total" and contract.get("team_side") is None
                and contract.get("settlement_scope") == basketball.EXPLICIT_OT and line is not None and line > 0
                and basketball._fresh_managed_contract(info, contract, as_of)):
            observed = _instant(contract["direct_contract_observed_at"])
            last_verified[line] = max(observed, last_verified.get(line, observed))
    return sorted((line, utc_iso(observed + basketball._MODEL_AGE)) for line, observed in last_verified.items())


def basketball_predictions(info, *, as_of, college_forecast=None):
    """Project the fixture's original registered models, whether or not they were recommended."""
    as_of, tip = _instant(as_of), _instant(info.get("kickoff"))
    if not as_of or not tip or not info.get("id") or info.get("sport") != "basketball":
        return _unavailable("basketball_fixture_identity_invalid")
    if as_of >= tip or info.get("state") != "scheduled":
        return _unavailable("fixture_not_pregame")
    league = info.get("league")
    if league in college.LEAGUES:
        return _college_projection(info, college_forecast, as_of, tip)
    if league not in basketball.RESEARCH_LEAGUES:
        return _unavailable("unsupported_league")
    official = record(info.get("basketball_official"))
    if (official.get("state") != "scheduled" or _instant(official.get("kickoff")) != tip
            or not all(official.get(key) for key in ("provider", "id", "home_id", "away_id"))
            or official["home_id"] == official["away_id"]):
        if league in basketball_league_calendars.READERS and league not in basketball.INDEPENDENT_LEAGUES:
            gap = _unavailable("independent_fixture_missing")
            gap["evidence"] = {
                "registered_calendar_provider": basketball_league_calendars.PROVIDERS[league],
                "required_model_inputs": ["verified_fixture_and_teams", "verified_home_or_neutral_venue",
                                          "pregame_history_bound_to_same_teams"],
            }
            if info.get("reason") in {"independent_provider_unavailable", "independent_fixture_missing"}:
                gap["evidence"]["scan_reason"] = info["reason"]
            return gap
        return _unavailable(info.get("reason") if info.get("reason") in
                            {"independent_provider_unavailable", "independent_fixture_missing"}
                            else "independent_fixture_missing")
    entries = []
    diagnostics = []
    expected = [("model", models.NBA_VERSION if league == "nba" else models.EURO_VERSION)]
    if league == "nba":
        expected.append(("nba_ratings_model", models.NBA_RATINGS_VERSION))
    lines = _total_lines(info, as_of)
    for key, version in expected:
        document = record(info.get(key))
        observed = _instant(document.get("observed_at"))
        reason = None
        if not document:
            reason = info.get("model_status") if info.get("model_status") == "model_history_partial" else "model_unavailable"
        elif observed is None or observed > as_of or observed >= tip:
            reason = "model_observed_time_invalid"
        elif as_of - observed > basketball._MODEL_AGE:
            reason = "model_expired"
        elif (document.get("model_version") != version
              or not basketball._verified_model(info, official, as_of, ratings=key == "nba_ratings_model")):
            reason = "model_identity_or_evidence_invalid"
        if reason:
            diagnostics.append({"model_version": version, "reason": reason})
            continue
        if "moneyline" in document and (
            not isinstance(document["moneyline"], list) or len(document["moneyline"]) != len(document["distributions"])
            or any(type(value) not in (int, float) or not 0 <= value <= 1 for value in document["moneyline"])
        ):
            diagnostics.append({"model_version": version, "reason": "model_probability_invalid"})
            continue
        home = quote(document, "match_winner", None, "home")
        away = quote(document, "match_winner", None, "away")
        if not home or not away:
            diagnostics.append({"model_version": version, "reason": "model_probability_invalid"})
            continue
        entry = {"model_version": version, "observed_at": utc_iso(observed),
                 "valid_until": utc_iso(min(tip, observed + basketball._MODEL_AGE)),
                 "source_sha256": document["sha256"],
                 "probabilities": {"home": home["model_median"], "away": away["model_median"]}}
        for source, name in (("expected_total", "expected_total_points"), ("expected_margin", "expected_home_margin")):
            value = document.get(source)
            if type(value) in (int, float) and isfinite(value):
                entry[name] = value
        entry["totals"] = [{"line": line, "over": quote(document, "total", line, "over")["model_median"],
                            "under": quote(document, "total", line, "under")["model_median"],
                            "contract_valid_until": until} for line, until in lines]
        entries.append(entry)
    # The existing NBA watch projection preferentially displays the ratings version.
    result = {"probabilities": entries[-1]["probabilities"] if entries else {}, "models": entries,
              "reason": (info.get("model_status") or "model_available") if entries else diagnostics[0]["reason"]}
    if diagnostics:
        result["model_gaps"] = diagnostics
    return result


def _current_college_ratings(connection, leagues, as_of, target):
    registration_row = connection.execute(
        "SELECT payload FROM football_notify.source_cache WHERE cache_key = %s", (college.KEY,)
    ).fetchone()
    registry = record(registration_row["payload"]) if registration_row else {}
    registered = _instant(registry.get("registered_at"))
    if registry.get("version") != college.VERSION or not registered or registered > as_of:
        return {}
    daily = defaultdict(dict)
    for row in connection.execute("""
            SELECT league, day, observed_at, scores FROM football_notify.college_basketball_day
            WHERE league = ANY(%s) AND day > %s AND day <= %s AND observed_at <= %s
            ORDER BY league, day
            """, (sorted(leagues), college.SEED_THROUGH, target, as_of)):
        daily[row["league"]][row["day"]] = row
    result = {}
    for league in leagues:
        seed = record(record(registry.get("leagues")).get(league))
        if seed.get("through") != college.SEED_THROUGH.isoformat() or not isinstance(seed.get("ratings"), dict):
            continue
        ratings, day, inputs_at = dict(seed["ratings"]), college.SEED_THROUGH, registered
        while day < target and day + timedelta(days=1) in daily[league]:
            next_day = day + timedelta(days=1)
            source = daily[league][next_day]
            scores = source["scores"]
            if not isinstance(scores, list) or any(
                not isinstance(game, list) or len(game) != 6 or not (started := _instant(game[0]))
                or college.season_day(started) != next_day or started >= source["observed_at"]
                or type(game[3]) is not bool or not all(isinstance(team, str) and team for team in game[1:3])
                or game[1] == game[2] or any(type(n) is not int or n < 0 for n in game[4:]) or game[4] == game[5]
                for game in scores
            ):
                break
            college.update_day(ratings, scores)
            inputs_at = max(inputs_at, source["observed_at"])
            day = next_day
        if day == target:
            result[league] = ratings, inputs_at
    return result


def college_forecasts(connection, fixtures, as_of, *, pending_only=False):
    """Read frozen, version-matched college forecasts and refresh expired ratings in memory."""
    as_of = _instant(as_of)
    wanted = {row.get("id") or row.get("fixture_key"): row for row in fixtures
              if record(row.get("info")).get("league") in college.LEAGUES}
    if not wanted or not as_of:
        return {}
    ready = connection.execute("SELECT to_regclass('football_notify.college_basketball_forecast') AS relation").fetchone()
    if not ready["relation"]:
        return {}
    forecasts = {}
    focus_fields = ", source_url, result IS NOT NULL AS has_result" if pending_only else ""
    for row in connection.execute(f"""
            SELECT fixture_key, revision, kickoff, league, model_version, observed_at, official_id,
                   home_id, away_id, neutral, ratings_through, home_probability{focus_fields}
            FROM football_notify.college_basketball_forecast
            WHERE fixture_key = ANY(%s) AND model_version = %s AND observed_at <= %s AND kickoff > %s
            """, (list(wanted), college.VERSION, as_of, as_of)):
        fixture = wanted.get(row["fixture_key"])
        if (fixture and row["revision"] == fixture["revision"] and row["league"] == fixture["info"].get("league")
                and _instant(row["kickoff"]) == _instant(fixture["kickoff"])):
            if pending_only and row["has_result"]:
                del wanted[row["fixture_key"]]
            else:
                forecasts[row["fixture_key"]] = dict(row)
    target = college.season_day(as_of) - timedelta(days=2)
    outdated = [row for row in forecasts.values() if row["ratings_through"] < target]
    if outdated:
        ratings = _current_college_ratings(connection, {row["league"] for row in outdated}, as_of, target)
        for row in outdated:
            league_inputs = ratings.get(row["league"])
            if league_inputs:
                states, inputs_at = league_inputs
                if not college.eligible(states, row["home_id"], row["away_id"]):
                    continue
                row.update(home_probability=college.probability(states, row["home_id"], row["away_id"], row["neutral"]),
                           observed_at=max(row["observed_at"], inputs_at), ratings_through=target,
                           source="registered_model_current_ratings")
    missing = {key for key, fixture in wanted.items()
               if not _college_projection(fixture["info"], forecasts.get(key), as_of, _instant(fixture["kickoff"]))["probabilities"]}
    if missing:
        cache = connection.execute(
            "SELECT payload FROM football_notify.source_cache WHERE cache_key = %s", (LATEST_COLLEGE,)
        ).fetchone()
        previous = record(cache["payload"]) if cache else {}
        when = _instant(previous.get("observed_at"))
        if (when and timedelta(0) <= as_of - when <= database.FIXTURE_FRESHNESS
                and previous.get("model_version") == college.VERSION):
            for gap in rows(previous.get("forecast_gaps")):
                key = gap.get("fixture_key")
                if key in missing and (gap.get("revision"), gap.get("league"), _instant(gap.get("kickoff"))) == (
                        wanted[key]["revision"], wanted[key]["info"]["league"], _instant(wanted[key]["kickoff"])
                ) and gap.get("reason") in COLLEGE_GAPS:
                    forecasts[key] = dict(gap, source="latest_college_scan", checked_at=utc_iso(when),
                                          valid_until=utc_iso(min(_instant(wanted[key]["kickoff"]), when + database.FIXTURE_FRESHNESS)))
        keys = [college_diagnostic_key(key, wanted[key]["revision"]) for key in missing]
        for row in connection.execute(
                "SELECT cache_key, payload FROM football_notify.source_cache WHERE cache_key = ANY(%s)", (keys,)):
            diagnostic = record(row["payload"])
            key = diagnostic.get("fixture_key")
            if key not in missing:
                continue
            fixture = wanted[key]
            checked, valid_until = _instant(diagnostic.get("checked_at")), _instant(diagnostic.get("valid_until"))
            if not (row["cache_key"] == college_diagnostic_key(key, fixture["revision"])
                    and diagnostic.get("revision") == fixture["revision"] and diagnostic.get("model_version") == college.VERSION
                    and diagnostic.get("league") == fixture["info"]["league"] and checked and valid_until
                    and _instant(diagnostic.get("kickoff")) == _instant(fixture["kickoff"])
                    and checked <= as_of < _instant(fixture["kickoff"])):
                continue
            if as_of >= valid_until:
                if key not in forecasts:
                    forecasts[key] = {"reason": "college_diagnostic_refresh_due", "last_evidence": {
                        "reason": diagnostic.get("reason"), "checked_at": diagnostic["checked_at"],
                        "valid_until": diagnostic["valid_until"], "fixture_key": key, "revision": fixture["revision"]}}
            elif ("home_probability" in diagnostic or key not in forecasts
                  or forecasts[key].get("source") != "latest_college_scan"):
                forecasts[key] = diagnostic
    return forecasts


def college_focus_inputs(connection, fixtures, as_of):
    """Return registered pregame probabilities for the shortlist's independent live ESPN identity check."""
    as_of = _instant(as_of)
    if not as_of:
        return {}
    eligible = []
    for row in fixtures:
        info = record(row.get("info"))
        tip = _instant(row.get("kickoff"))
        if (info.get("sport") == "basketball" and info.get("league") in college.LEAGUES
                and row.get("id") and info.get("id") == row["id"] and info.get("state") == "scheduled"
                and type(row.get("revision")) is int and row["revision"] > 0
                and tip and tip > as_of and _instant(info.get("kickoff")) == tip):
            eligible.append(row)
    forecasts = college_forecasts(connection, eligible, as_of, pending_only=True)
    result = {}
    for row in eligible:
        saved = forecasts.get(row["id"])
        if not saved or saved.get("revision") != row["revision"]:
            continue
        projected = _college_projection(row["info"], saved, as_of, _instant(row["kickoff"]))
        home = projected["probabilities"].get("home")
        if home is None or not 0 < home < 1:
            continue
        source_url = saved.get("source_url")
        if saved.get("source") == "registered_model_sealed_scoreboard":
            evidence = record(saved.get("evidence"))
            checked = _instant(saved.get("checked_at"))
            if not checked or any(evidence.get(proof) != saved[field] for proof, field in (
                    ("official_id", "official_id"), ("official_home_id", "home_id"), ("official_away_id", "away_id"))):
                continue
            boards = [receipt for receipt in rows(evidence.get("scoreboards")) if receipt.get("source")
                      and database.is_hex(receipt.get("sha256")) and database.is_hex(receipt.get("receipt_sha256"))
                      and (received := _instant(receipt.get("received_at"))) and received <= checked]
            if not boards or (source_url and source_url not in {ref["source"] for ref in boards}):
                continue
            # Older receipts may retain two slates without naming the one that contained this game.
            # In that case the caller takes the source from its verified live match.
            if not source_url:
                matched = boards if len(boards) == 1 else [ref for ref in boards if _instant(ref["received_at"]) == _instant(saved["observed_at"])]
                if len(matched) == 1:
                    source_url = matched[0]["source"]
        elif not source_url or saved.get("source") not in (None, "registered_model_current_ratings"):
            continue
        result[row["id"]] = {
            **{key: saved[key] for key in ("official_id", "home_id", "away_id", "neutral", "model_version")},
            "home_probability": home, "ratings_through": date.fromisoformat(projected["models"][0]["ratings_through"]),
            "model_observed_at": _instant(saved["observed_at"]), "source_url": source_url,
        }
    return result
