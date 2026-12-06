"""Per-fixture reporting from the pregame scans. This module never calls a feed or a sender."""
from __future__ import annotations

from collections import Counter
from datetime import UTC, datetime, timedelta
import hashlib
import json

from .euro_soccer_sources import LEAGUES as EURO_STUDY
from .football_admission.calendar import COMPETITIONS as ACTIVE_FOOTBALL, MODEL_AGE
from .football_evidence.database import is_hex
from .football_evidence.research import COMPETITIONS as RESEARCH_FOOTBALL, FORECAST_AGE
from .sports_settlement.basketball import RESEARCH_LEAGUES as RESEARCH_BASKETBALL
from .sports_paper_portfolio_store import jsonb


PREFIX = "sports/prediction-report/v1/"
HORIZON = 72


def _iso(at):
    return at.astimezone(UTC).isoformat()


def _time(value):
    if isinstance(value, str):
        try:
            value = datetime.fromisoformat(value)
        except ValueError:
            return None
    return value if isinstance(value, datetime) and value.utcoffset() is not None else None


def _digest(document):
    body = json.dumps(document, ensure_ascii=False, allow_nan=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(body.encode()).hexdigest()


def _published_pregame(connection, fixtures, now, *, team_only=False):
    """Read each cutoff assessment or the last published pregame team model."""
    if not fixtures:
        return {}
    wanted = {f["id"]: f for f in fixtures}
    suffixes = [f"{f['id']}/{f['revision']}/" for f in fixtures]
    # The original content index stores its first publication. The clock index also covers recurrences.
    rows = connection.execute("""
        SELECT wanted.id, published.payload
          FROM unnest(%(ids)s::text[], %(suffixes)s::text[], %(kickoffs)s::timestamptz[]) AS wanted(id,suffix,kickoff)
          CROSS JOIN LATERAL (
            SELECT jsonb_set(h.payload, '{recorded_at}', to_jsonb(e.at)) AS payload
              FROM (
                SELECT b.payload->>'sha256' AS digest, b.payload->>'recorded_at' AS at, 0 AS ordinal
                  FROM football_notify.source_cache b
                 WHERE b.cache_key >= %(history)s || wanted.suffix AND b.cache_key < %(history)s || wanted.suffix || 'g'
                   AND b.cache_key = %(history)s || wanted.suffix || (b.payload->>'sha256')
                UNION ALL
                SELECT t.payload->>'sha256', t.payload->>'recorded_at', (t.payload->>'sequence')::int
                  FROM football_notify.source_cache t
                 WHERE t.cache_key >= %(changes)s || wanted.suffix AND t.cache_key < %(changes)s || wanted.suffix || ':'
                   AND t.cache_key = %(changes)s || wanted.suffix || (t.payload->>'recorded_at') || '/' || (t.payload->>'sequence')
              ) e
              JOIN football_notify.source_cache h ON h.cache_key = %(history)s || wanted.suffix || e.digest
             WHERE h.payload->>'sha256'=e.digest AND e.digest ~ '^[a-f0-9]{64}$'
               AND (NOT %(team_only)s OR (h.payload#>>'{forecast,basis}' NOT IN ('unavailable','market_reference')
                                          AND h.payload#>'{forecast,probabilities}' <> '{}'::jsonb))
               AND CASE WHEN pg_input_is_valid(e.at,'timestamptz') THEN
                     e.at::timestamptz <= %(now)s AND e.at::timestamptz < wanted.kickoff ELSE false END
             ORDER BY e.at::timestamptz DESC, e.ordinal DESC, h.cache_key LIMIT 1
          ) published
        """, {"ids": list(wanted), "suffixes": suffixes, "kickoffs": [f["kickoff"] for f in fixtures],
              "history": PREFIX + "history/", "changes": PREFIX + "publication/", "team_only": team_only, "now": now})
    retained = {}
    for item in rows:
        key, document = item["id"], item["payload"]
        fixture = wanted[key]
        content = {k: v for k, v in document.items() if k not in {"sha256", "recorded_at"}}
        if _bound(fixture, document) and _time(document.get("recorded_at")) and document["sha256"] == _digest(content):
            retained[key] = document
    return retained


def _forecast_at_cutoff(published, now):
    """Reapply time bounds to a forecast whose fixture was overwritten by a later scan."""
    if not published:
        return _empty("fixture_updated_after_cutoff")
    forecast = published["forecast"]
    if forecast["basis"] in {"verified_domestic_team_model", "epl_score_research"}:
        tip = _time(published.get("kickoff"))
        observed = _time(forecast.get("observed_at"))
        expiry = _time(forecast.get("valid_until"))
        if not (tip and observed and expiry and observed <= now <= expiry and now < tip):
            return _empty("published_model_expired")
        quote = forecast.get("market_reference")
        if quote and not (_time(quote.get("valid_until")) and now < _time(quote["valid_until"])):
            return {k: v for k, v in forecast.items() if k != "market_reference"}
        return forecast
    if forecast.get("basis") == "archived_european_research_baseline":
        from .euro_soccer_markets import capture_slot

        tip = _time(published.get("kickoff"))
        models = forecast.get("models") or []
        if not tip or not models:
            return _empty("european_study_observation_unavailable")
        slot = capture_slot(tip, now)
        expired = slot is None or any(model.get("slot") != slot for model in models)
        return dict(forecast, report_only=True, expired=expired)
    if _time(published["recorded_at"]) == now:
        return forecast
    if forecast["basis"] == "market_reference":
        expiry = _time(forecast.get("valid_until"))
        return forecast if expiry and now < expiry else _empty("market_reference_expired")
    models = forecast.get("models", [])
    valid = []
    for model in models:
        expiry = _time(model.get("valid_until"))
        if expiry and (now > expiry or (now == expiry and "ratings_through" in model)):
            continue
        age = {"attached_team_model": MODEL_AGE, "registered_research_forecast": FORECAST_AGE}.get(model.get("basis"))
        if age is not None:
            observed = _time(model.get("observed_at"))
            if not observed or not observed <= now <= observed + age:
                continue
        if "totals" in model:
            totals = [line for line in model["totals"] if (until := _time(line.get("contract_valid_until")))
                      and now <= until]
            if len(totals) != len(model["totals"]):
                model = dict(model, totals=totals)
        valid.append(model)
    if len(valid) < len(models):
        if not valid:
            return _empty("published_model_expired")
        selected = valid[0] if "model_version" in forecast else valid[-1]
        result = dict(forecast, models=valid, probabilities=selected["probabilities"])
        if "model_version" in result:
            result["model_version"] = selected["model_version"]
        return result
    if valid != models:
        return dict(forecast, models=valid)
    return forecast


def _rows(connection, now, hours, past_hours, catch_up=False):
    # Start at the fixture register, including the research leagues whose watch flag is false.
    return connection.execute(
        """
        WITH missed AS (
            SELECT old.id FROM football_notify.fixture old
              LEFT JOIN football_notify.source_cache done
                ON done.cache_key=%(prefix)s || 'current/' || old.id || '/' || old.revision::text
             WHERE %(catch_up)s AND old.kickoff < %(start)s AND old.first_seen < old.kickoff
               AND (done.cache_key IS NULL OR (done.payload->>'scope'='reference'
                 AND done.payload#>>'{forecast,basis}' IN ('unavailable','market_reference')
                 AND (NOT done.payload ? 'published_team_evidence_checked'
                   OR (NOT done.payload ? 'forward_evidence_checked' AND
                      (EXISTS (SELECT 1 FROM football_notify.football_forward_observation o
                              WHERE o.fixture_key=old.id AND o.fixture_revision=old.revision
                                AND o.kickoff=old.kickoff AND o.model_probability IS NOT NULL AND o.observed_at<old.kickoff)
                   OR EXISTS (SELECT 1 FROM football_notify.basketball_forward_snapshot b
                              WHERE b.fixture_key=old.id AND b.fixture_revision=old.revision
                                AND b.kickoff=old.kickoff AND b.captured_at<old.kickoff))))))
             ORDER BY old.kickoff DESC, old.id LIMIT 64
        )
        SELECT f.id, f.revision, f.kickoff, f.fixture_state, f.info, f.watch, f.first_seen, f.last_seen,
               c.payload AS saved, replay.payload AS replay, market.payload AS market_reference,
               wire.payload->>'sha256' AS market_wire_sha256, attempt.payload AS market_check,
               alias.source_id AS registered_source_id
          FROM football_notify.fixture f
          LEFT JOIN football_notify.fixture_alias alias ON alias.source_id=f.info->>'id' AND alias.fixture_key=f.id
          LEFT JOIN football_notify.source_cache c
            ON c.cache_key = %(prefix)s || 'current/' || f.id || '/' || f.revision::text
          LEFT JOIN football_notify.source_cache replay
            ON replay.cache_key = %(prefix)s || 'sealed/' || f.id || '/' || f.revision::text
          LEFT JOIN football_notify.source_cache market
            ON market.cache_key = %(prefix)s || 'market/' || f.id || '/' || f.revision::text
          LEFT JOIN football_notify.source_cache wire
            ON wire.cache_key = %(prefix)s || 'market-wire/' || (market.payload->>'sha256')
          LEFT JOIN football_notify.source_cache attempt
            ON attempt.cache_key = %(prefix)s || 'market-attempt/' || f.id || '/' || f.revision::text
         WHERE ((f.kickoff >= %(start)s AND f.kickoff < %(end)s) OR f.id IN (SELECT id FROM missed))
           AND f.first_seen <= %(now)s
         ORDER BY f.kickoff, f.id
        """, {"prefix": PREFIX, "catch_up": catch_up, "start": now - timedelta(hours=past_hours),
              "end": now + timedelta(hours=hours), "now": now},
    ).fetchall()


def _decisions(connection, fixtures, now):
    """Only the original workflow can establish a formal recommendation."""
    keys = [f["id"] for f in fixtures]
    reviews = connection.execute(
        """
        SELECT DISTINCT ON (j.fixture_key, j.revision) j.fixture_key, j.revision, j.stage,
               evidence->>'reason_code' AS reason, evidence->>'coverage' AS coverage,
               evidence->>'outcome' AS outcome, (evidence->>'recorded_at')::timestamptz AS reviewed
          FROM football_notify.job j JOIN football_notify.fixture f
            ON f.id=j.fixture_key AND f.revision=j.revision
          CROSS JOIN LATERAL jsonb_array_elements(j.detail->'pregame_review_history') evidence
         WHERE j.fixture_key=ANY(%(keys)s) AND j.stage IN ('t90','t30')
           AND (evidence->>'recorded_at')::timestamptz <= %(now)s
           AND (evidence->>'recorded_at')::timestamptz < f.kickoff
         ORDER BY j.fixture_key, j.revision, reviewed DESC, j.starts_at DESC
        """, {"keys": keys, "now": now},
    ).fetchall()
    positions = connection.execute(
        """
        SELECT fixture_key, fixture_revision AS revision, direction, model_version,
               opened_at AS issued_at, valid_until, 1 AS position_priority
          FROM football_notify.sports_portfolio_position
         WHERE fixture_key=ANY(%s) AND opened_at <= %s AND opened_at < kickoff
        UNION ALL
        SELECT r.fixture_key, r.fixture_revision,
               coalesce(r.evidence->>'direction', r.evidence->>'market_label', r.market_id || ' / ' || r.outcome),
               r.model_version, r.issued_at, r.valid_until, 0 AS position_priority
          FROM football_notify.football_forward_recommendation r
         WHERE r.fixture_key=ANY(%s) AND r.issued_at <= %s AND r.issued_at < r.kickoff
        ORDER BY position_priority, issued_at
        """, (keys, now, keys, now),
    ).fetchall()
    return ({(r["fixture_key"], r["revision"]): r for r in reviews},
            {(r["fixture_key"], r["revision"]): r for r in positions})


def _research_watches(connection, fixtures, now):
    # A zero-stake watch has its own receipt and expiry, independent of the paper recommendation.
    from .sports_paper_portfolio import decimal_odds

    rows = connection.execute(
        """
        SELECT DISTINCT ON (e->>'fixture_key', e->>'revision') e->>'fixture_key' AS fixture_key,
               e->>'revision' AS revision, e->>'direction' AS direction, e->>'quoted_at' AS quoted_at,
               e->>'valid_until' AS valid_until, j.starts_at, a.state AS platform_state, a.submitted_at,
               a.confirmed_at AS confirmed_at, e->>'kickoff' AS kickoff, e->>'market_label' AS market_label,
               e->'price' AS entry_price, e->'fee_rate' AS fee_rate
          FROM football_notify.job j
          CROSS JOIN LATERAL jsonb_array_elements(j.detail->'evidence') e
          LEFT JOIN football_notify.attempt a ON a.key=j.attempt_key
         WHERE j.stage='note' AND j.detail->>'kind'='verified_owner_focus'
           AND j.starts_at <= %s AND e->>'fixture_key'=ANY(%s) AND e->>'revision' ~ '^[0-9]+$'
           AND (e->>'quoted_at')::timestamptz <= %s
           AND (e->>'kickoff')::timestamptz > j.starts_at
         ORDER BY e->>'fixture_key', e->>'revision', j.starts_at DESC
        """, (now, [f["id"] for f in fixtures], now),
    )
    result = {}
    by_revision = {(f["id"], f["revision"]): f for f in fixtures}
    for r in rows:
        key = (r["fixture_key"], int(r["revision"]))
        fixture = by_revision.get(key)
        if not fixture or _time(r["kickoff"]) != fixture["kickoff"]:
            continue
        confirmed = r["confirmed_at"] if r["confirmed_at"] and r["confirmed_at"] <= now else None
        submitted = bool(r["submitted_at"] and r["submitted_at"] <= now)
        watch = {
            "direction": r["direction"], "quoted_at": r["quoted_at"], "valid_until": r["valid_until"],
            "recorded_at": _iso(r["starts_at"]), "platform_confirmed_at": _iso(confirmed) if confirmed else None,
            "platform_state": "accepted" if confirmed and r["platform_state"] == "accepted" else
                              ("unconfirmed" if submitted else "no_submission_at_cutoff"),
        }
        if r["market_label"]:
            watch["market_label"] = r["market_label"]
        try:
            watch["decimal_odds_with_fee"] = float(decimal_odds(r["entry_price"], r["fee_rate"]))
        except ValueError:
            pass
        result[key] = watch
    return result


def _scope(row):
    info = row["info"]
    league = info.get("league")
    if info.get("sport") == "basketball":
        registered = league in RESEARCH_BASKETBALL or league in {"cbb", "cwbb"}
    else:
        registered = league in ACTIVE_FOOTBALL or league in RESEARCH_FOOTBALL or league in EURO_STUDY
    if registered or row["watch"] or info.get("highlight") or info.get("model") or info.get("research"):
        return "reference"
    return "discovery"


def _watch_quote_state(watch, fixture, now):
    quoted, expires = _time(watch.get("quoted_at")), _time(watch.get("valid_until"))
    if not quoted or not expires or not quoted <= now or not quoted < expires <= fixture["kickoff"]:
        return "unverified"
    if now >= expires or fixture["last_seen"] <= now and fixture["fixture_state"] != "scheduled":
        return "expired"
    return "current"


def _decision(row, forecast, review, official, now):
    if official:
        return {"status": "recommended" if row["fixture_state"] == "scheduled"
                and now < official["valid_until"] and now < row["kickoff"]
                else "previously_recommended", "reason": "formal_paper_record",
                "direction": official["direction"], "model_version": official["model_version"],
                "issued_at": _iso(official["issued_at"]), "valid_until": _iso(official["valid_until"])}
    if review:
        return {"status": "not_recommended", "reason": review["reason"] or review["outcome"],
                "outcome": review["outcome"], "stage": review["stage"], "coverage": review["coverage"],
                "reviewed_at": _iso(review["reviewed"])}
    if row["fixture_state"] in {"cancelled", "postponed", "started"}:
        reason = row["fixture_state"]
    elif row["kickoff"] <= now:
        reason = "no_recorded_pregame_decision"
    elif _scope(row) == "discovery":
        reason = "outside_registered_models"
    elif forecast["basis"] == "epl_score_research":
        reason = "epl_score_research_only"
    elif row["info"].get("sport", "football") == "football" and row["info"].get("league") in EURO_STUDY:
        reason = forecast.get("team_model_reason") if forecast["basis"] == "market_reference" else None
        if not forecast["probabilities"]:
            reason = forecast.get("reason_code") or forecast.get("reason")
        reason = reason or "research_only"
    elif not forecast["probabilities"]:
        reason = forecast.get("reason_code") or forecast["reason"]
    elif (row["info"].get("sport", "football") == "football" and not row["info"].get("fixture_id")
          and forecast["basis"] != "verified_domestic_team_model"):
        reason = "independent_fixture_missing"
    elif forecast["basis"] == "market_reference":
        reason = "market_reference_only"
    elif row["info"].get("league") in {"cbb", "cwbb"} or row["info"].get("model_status") == "research_only":
        reason = "research_only"
    elif row["kickoff"] - now > timedelta(minutes=90):
        reason = "before_formal_review_window"
    else:
        reason = "no_completed_formal_review"
    return {"status": "not_recommended", "reason": reason}


def _empty(reason):
    return {"basis": "unavailable", "probabilities": {}, "models": [], "reason": reason}


def _published_decision(row, published, forecast, review, position, now):
    if review or position:
        return _decision(row, forecast, review, position, now)
    decision = published["decision"]
    reason = decision["reason"]
    if reason == "before_formal_review_window" and row["kickoff"] - now <= timedelta(minutes=90):
        reason = "no_completed_formal_review"
    if not forecast["probabilities"] and published["forecast"]["probabilities"] and reason in {
        "market_reference_only", "research_only", "epl_score_research_only", "before_formal_review_window", "no_completed_formal_review"
    }:
        reason = forecast.get("reason_code") or forecast["reason"]
    return dict(decision, reason=reason)


def _market(row, now):
    from .prediction_market_reference import valid_reference
    packet = row.get("market_reference") or {}
    return packet if valid_reference(packet, row, now) else None


def _retained_forecast(row, college, now):
    info = row["info"]
    replay = row.get("replay") or {}
    captured, filed = _time(replay.get("observed_at")), _time(replay.get("recorded_at"))
    if (_bound(row, replay) and captured and filed and captured < row["kickoff"] <= filed <= now
            and replay.get("basis") == "sealed_pregame_research" and replay.get("reconstructed_after_kickoff")
            and is_hex(replay.get("source_report_sha256")) and is_hex(replay.get("model_file_sha256"))
            and replay.get("models") and all(is_hex(m.get("sha256")) and _time(m.get("observed_at")) and
                                            _time(m["observed_at"]) <= captured for m in replay["models"])):
        return replay
    prior = row.get("saved") or {}
    saved = prior.get("forecast") if (_bound(row, prior) and _time(prior.get("recorded_at"))
                                       and _time(prior["recorded_at"]) <= now) else None
    if saved and saved.get("probabilities") and saved["basis"] != "market_reference":
        return saved
    frozen = college.get(row["id"])
    if frozen and _time(frozen.get("observed_at")) and _time(frozen["observed_at"]) < row["kickoff"]:
        from .basketball_scan.prediction_report import basketball_predictions
        game = {"id": row["id"], "sport": "basketball", "league": info.get("league"),
                "state": "scheduled", "kickoff": _iso(row["kickoff"])}
        forecast = basketball_predictions(game, as_of=_time(frozen["observed_at"]), college_forecast=frozen)
        if forecast["probabilities"]:
            return dict(forecast, basis="retained_pregame_model", reconstructed_after_kickoff=True)
    if row["last_seen"] >= row["kickoff"]:
        return saved or _empty("no_retained_pregame_forecast")
    # Reproduce an already captured model at its original evidence time. Never use game results here.
    if info.get("sport") == "basketball":
        from .basketball_scan.prediction_report import basketball_predictions
        forecast = basketball_predictions(info, as_of=row["last_seen"])
    else:
        from .football_scan.prediction_report import football_predictions
        forecast = football_predictions(info, as_of=row["last_seen"])
    if forecast["probabilities"]:
        return dict(forecast, basis="retained_pregame_model", reconstructed_after_kickoff=True)
    return saved or _empty("no_retained_pregame_forecast")


def _bound(row, document):
    return (document.get("fixture_id") == row["id"] and type(document.get("revision")) is int
            and document["revision"] == row["revision"]
            and _time(document.get("kickoff")) == row["kickoff"])


def _forecast(row, now, college, seasons, research_cache=None, study=None, *, connection=None):
    info = row["info"]
    if row["kickoff"] <= now:
        return _retained_forecast(row, college, now)
    if row["last_seen"] > now:
        return _empty("fixture_updated_after_cutoff")
    if row["fixture_state"] != "scheduled":
        return _empty(row["fixture_state"])
    if _scope(row) == "discovery":
        return _empty("outside_registered_models")
    if info.get("sport", "football") == "basketball":
        from .basketball_scan.prediction_report import basketball_predictions
        forecast = basketball_predictions(info, as_of=now, college_forecast=college.get(row["id"]))
    elif info.get("league") in EURO_STUDY:
        reference = (study or {}).get(row["id"])
        if reference is None:
            forecast = _empty("european_study_observation_unavailable")
        else:
            forecast = dict(reference["reference_forecast"], report_only=True)
            if not forecast.get("probabilities"):
                forecast["reason"] = reference["status"]
    else:
        from .football_scan.prediction_report import archived_football_prediction, cached_research_prediction, football_predictions
        forecast = football_predictions(info, as_of=now)
        if connection is not None and not forecast["probabilities"] and info.get("league") in {"bun", "ere"}:
            from .approved_domestic_model import read_model
            domestic = read_model(connection, row, now)
            if domestic:
                return domestic
        current_gap = forecast.get("reason_code") or forecast.get("reason")
        if not forecast["probabilities"] and (seasons or info.get("research")):
            archive = archived_football_prediction(info, as_of=now, seasons=seasons)
            if archive["probabilities"]:
                forecast = archive
            elif archive.get("reason") and archive["reason"] != forecast.get("reason"):
                forecast = dict(forecast, archive_reason=archive["reason"])
        if not forecast["probabilities"] and research_cache and info.get("league") in RESEARCH_FOOTBALL:
            rebuilt = cached_research_prediction(info, as_of=now, research_cache=research_cache)
            if rebuilt["probabilities"]:
                forecast = rebuilt
            else:
                forecast = dict(forecast, research_archive_reason=rebuilt["reason"])
        if connection is not None and current_gap and info.get("league") == "epl":
            from .epl_score_reference import read_forecast
            score = read_forecast(connection, row, now)
            if score and score["status"] == "score_only_research":
                result = {"basis": "epl_score_research", "probabilities": score["probabilities"], "models": [],
                          "model_version": score["model_version"], "observed_at": score["as_of"],
                          "valid_until": _iso(row["kickoff"]), "report_only": True, "reason": "epl_score_research_only",
                          "team_model_reason": current_gap, "score_reference": score}
                if forecast["probabilities"]:
                    result["archived_reference"] = forecast
                elif forecast.get("archive_reason"):
                    result["archive_reason"] = forecast["archive_reason"]
                if market := _market(row, now):
                    result["market_reference"] = market
                return result
            if score:
                forecast = dict(forecast, score_reference=score)
    if not forecast["probabilities"] and (market := _market(row, now)):
        # The market has its own provenance. Keep the separate evidence for the missing team forecast.
        archive_reasons = {key: forecast[key] for key in ("archive_reason", "research_archive_reason", "score_reference")
                           if key in forecast}
        return {**market, "team_model_reason": forecast.get("reason_code") or forecast["reason"], **archive_reasons}
    return {"basis": "team_model" if forecast["probabilities"] else "unavailable", **forecast}


def _summarize(entries):
    reference = [item for item in entries if item["scope"] == "reference"]
    return {
        "fixtures": len(entries), "with_decision": sum(bool(item["decision"]["status"]) for item in entries),
        "reference": len(reference), "reference_with_probabilities": sum(bool(item["forecast"]["probabilities"])
                                                                       for item in reference),
        "reference_market_only": sum(item["forecast"]["basis"] == "market_reference" for item in reference),
        "reference_with_partial_probabilities": sum(item["forecast"].get("partial") is True for item in reference),
        "reference_without_probabilities": sum(not item["forecast"]["probabilities"] for item in reference),
        "with_zero_stake_watch": sum("zero_stake_watch" in item for item in entries),
        "discovery_only": len(entries) - len(reference),
        "decisions": dict(Counter(item["decision"]["status"] for item in entries)),
        "forecast_basis": dict(Counter(item["forecast"]["basis"] for item in entries)),
        "pending_persistence": sum(not item["persisted"] for item in entries),
    }


def _evaluate(connection, now, hours, past_hours, *, catch_up=False, include_results=False):
    from .basketball_scan.prediction_report import college_forecasts

    if not _time(now) or any(type(n) is not int or not 0 <= n <= HORIZON for n in (hours, past_hours)):
        raise ValueError("prediction report requires an aware clock and windows of 0 to 72 hours")
    fixtures = _rows(connection, now, hours, past_hours, catch_up)
    if not fixtures:
        return []
    superseded = [f for f in fixtures if f["last_seen"] > now or
                  (_time((f["saved"] or {}).get("recorded_at")) or now) > now]
    published = _published_pregame(connection, superseded, now)
    reviews, positions = _decisions(connection, fixtures, now)
    watches = _research_watches(connection, fixtures, now)
    future = [f for f in fixtures if f["kickoff"] > now and f["fixture_state"] == "scheduled"]
    schools = [f for f in future if f["info"].get("league") in {"cbb", "cwbb"}]
    college = college_forecasts(connection, schools, now) if schools else {}
    past_schools = [f["id"] for f in fixtures if f["kickoff"] <= now and f["info"].get("league") in {"cbb", "cwbb"}
                    and (((f["saved"] or {}).get("forecast") or {}).get("basis") in (None, "unavailable", "market_reference")
                         or not _bound(f, f["saved"] or {}))]
    if past_schools:
        from .sports_settlement.college import VERSION
        frozen = connection.execute(
            """SELECT c.fixture_key, c.league, c.kickoff, c.model_version, c.observed_at, c.official_id,
                      c.home_id, c.away_id, c.neutral, c.ratings_through, c.home_probability
               FROM football_notify.college_basketball_forecast c JOIN football_notify.fixture f
                 ON c.fixture_key=f.id AND c.revision=f.revision AND c.kickoff=f.kickoff
               WHERE c.fixture_key=ANY(%s) AND c.model_version=%s AND c.observed_at<c.kickoff
               ORDER BY c.observed_at""", (past_schools, VERSION),
        )
        college.update((r["fixture_key"], r) for r in frozen)
    seasons, research_cache = {}, {}
    if any(_scope(f) == "reference" and f["info"].get("sport", "football") == "football"
           and f["info"].get("league") not in EURO_STUDY for f in future):
        cache = connection.execute(
            "SELECT payload->'seasons' AS seasons FROM football_notify.source_cache WHERE cache_key='feed/1'"
        ).fetchone()
        seasons = (cache or {}).get("seasons") or {}
    if any(f["info"].get("league") in RESEARCH_FOOTBALL and not f["info"].get("research") for f in future):
        cached = connection.execute("SELECT payload FROM football_notify.source_cache WHERE cache_key='research/1'").fetchone()
        research_cache = cached["payload"] if cached else {}

    study = {}
    study_rows = [f for f in future if f["info"].get("sport", "football") == "football"
                  and f["info"].get("league") in EURO_STUDY and f["last_seen"] <= now and f["id"] not in published]
    if study_rows:
        from .euro_soccer_prediction_reference import read_references
        study = read_references(study_rows, now, now + timedelta(hours=hours))["by_fixture"]

    forecasts, past_missing = {}, []
    for row in fixtures:
        try:
            if row["kickoff"] > now and (row["last_seen"] > now or row["id"] in published):
                forecast = _forecast_at_cutoff(published.get(row["id"]), now)
            else:
                forecast = _forecast(row, now, college, seasons, research_cache, study, connection=connection)
        except (ValueError, TypeError, KeyError, ArithmeticError) as error:
            # One malformed packet must remain visible without starving the other games.
            forecast = _empty("invalid_model_evidence")
            forecast["error_type"] = type(error).__name__
        forecasts[row["id"]] = forecast
        if (row["kickoff"] <= now and _scope(row) == "reference"
                and (not forecast["probabilities"] or forecast["basis"] == "market_reference")):
            past_missing.append(row)
    if past_missing:
        from .retained_fixture_predictions import retained_forecasts
        forecasts.update(retained_forecasts(connection, past_missing, now))
        unresolved = [f for f in past_missing if forecasts[f["id"]]["basis"] in {"unavailable", "market_reference"}
                      and not (f["saved"] or {}).get("published_team_evidence_checked")]
        for key, assessment in _published_pregame(connection, unresolved, now, team_only=True).items():
            forecasts[key] = dict(assessment["forecast"], basis="retained_pregame_model",
                                  original_basis=assessment["forecast"]["basis"],
                                  source_assessment_sha256=assessment["sha256"], published_at=assessment["recorded_at"])

    result = []
    for row in fixtures:
        info, forecast = row["info"], forecasts[row["id"]]
        key = (row["id"], row["revision"])
        previous = published.get(key[0]) or row["saved"] or {}
        if not (_bound(row, previous) and _time(previous.get("recorded_at")) and _time(previous["recorded_at"]) <= now):
            previous = {}
        document = {
            "fixture_id": key[0], "revision": key[1], "sport": info.get("sport", "football"),
            "league": info.get("league"), "home": info.get("home"), "away": info.get("away"),
            "kickoff": _iso(row["kickoff"]), "scope": _scope(row), "forecast": forecast,
            "decision": _decision(row, forecast, reviews.get(key), positions.get(key), now),
        }
        if key[0] in study:
            reference = study[key[0]]
            document["european_research"] = {name: reference[name] for name in
                                              ("status", "calendar_source", "research_observation")}
        if key[0] in published and row["kickoff"] > now:
            for field in ("sport", "league", "home", "away", "scope"):
                document[field] = previous[field]
            document["decision"] = _published_decision(row, previous, forecast, reviews.get(key), positions.get(key), now)
            if "european_research" in previous:
                document["european_research"] = previous["european_research"]
        if key in watches:
            document["zero_stake_watch"] = watches[key]
        if row["kickoff"] <= now and document["scope"] == "reference" and forecast["basis"] in ("unavailable", "market_reference"):
            document["forward_evidence_checked"] = True
            document["published_team_evidence_checked"] = True
        if not forecast["probabilities"]:
            check = row.get("market_check") or {}
            at = _time(check.get("observed_at"))
            if (at and at <= now and at < row["kickoff"] and check.get("event_id") == info.get("root_event_id")):
                document["market_check"] = check
            last = previous.get("forecast", {})
            if last.get("probabilities"):
                document["last_available_forecast"] = last
            elif previous.get("last_available_forecast"):
                document["last_available_forecast"] = previous["last_available_forecast"]
            elif (at := _time((row.get("market_reference") or {}).get("observed_at"))) and at <= now:
                if expired := _market(row, at):
                    document["last_available_forecast"] = expired
        digest = _digest(document)
        unchanged = previous.get("sha256") == digest
        document.update(sha256=digest, recorded_at=previous["recorded_at"] if unchanged else _iso(now),
                        persisted=unchanged)
        result.append(document)
    if include_results:
        from .espn_fixture_results import upcoming_status
        from .fixture_results import retained_results

        # These scores are read at query time. They are outside the saved pregame assessment and its digest.
        inactive = {row["id"] for row in fixtures if row["last_seen"] <= now
                    and row["fixture_state"] in {"cancelled", "postponed"}}
        played = [row for row in fixtures if row["kickoff"] <= now and row["id"] not in inactive]
        finals = retained_results(connection, played, now) if played else {}
        upcoming = upcoming_status(connection, future, now)
        for row, document in zip(fixtures, result, strict=True):
            key = (row["id"], row["revision"])
            if row["last_seen"] <= now and row["info"].get("league_name"):
                document["league_name"] = row["info"]["league_name"]
            if watch := document.get("zero_stake_watch"):
                document["zero_stake_watch"] = dict(watch, quote_state=_watch_quote_state(watch, row, now))
            if row["id"] in inactive:
                final = {"state": row["fixture_state"]}
            elif row["kickoff"] > now:
                final = {"state": "not_started"}
                if key in upcoming:
                    document["research_result_tracking"] = upcoming[key]
            else:
                final = finals.get(key, {"state": "no_verified_final"})
            document["final_result"] = final
    return result


def report(connection, now, *, hours=24, past_hours=0):
    """Read through to source records so a newly discovered game is visible before the next tick."""
    transaction_status = connection.info.transaction_status
    with connection.transaction():
        if transaction_status.name == "IDLE":
            connection.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
        entries = _evaluate(connection, now, hours, past_hours, include_results=True)
    stats = _summarize(entries)
    watches = [entry["zero_stake_watch"] for entry in entries if "zero_stake_watch" in entry]
    stats["with_current_accepted_zero_stake_watch"] = sum(watch.get("quote_state") == "current"
                                                           and watch["platform_state"] == "accepted" for watch in watches)
    stats["final_result_states"] = dict(Counter(entry["final_result"]["state"] for entry in entries))
    return {"as_of": _iso(now), "stats": stats, "fixtures": entries}


def reconcile(connection, now):
    """Repair absent or changed reports without changing queues, scores, source pauses or decisions."""
    with connection.transaction():
        if not connection.execute(
            "SELECT pg_try_advisory_xact_lock(hashtext('sports/prediction-report/v1')) AS acquired"
        ).fetchone()["acquired"]:
            return {"state": "already_running"}
        entries = _evaluate(connection, now, HORIZON, 24, catch_up=True)
        updates = []
        for entry in entries:
            if not entry["persisted"]:
                document = {k: v for k, v in entry.items() if k != "persisted"}
                updates.append({"id": entry["fixture_id"], "revision": entry["revision"], "document": document})
        # One current pointer per fixture revision. Retain every distinct published assessment for replay.
        changed = 0
        if updates:
            changed = connection.execute(
                """
                WITH valid AS MATERIALIZED (
                    SELECT u.id || '/' || u.revision::text AS suffix, u.document
                    FROM jsonb_to_recordset(%(rows)s) AS u(id text, revision integer, document jsonb)
                    JOIN football_notify.fixture f ON f.id=u.id AND f.revision=u.revision AND f.last_seen<=%(now)s
                ), advanced AS (
                INSERT INTO football_notify.source_cache AS previous (cache_key, payload)
                SELECT %(prefix)s || 'current/' || suffix, document FROM valid
                ON CONFLICT (cache_key) DO UPDATE SET payload=excluded.payload
                WHERE (CASE WHEN pg_input_is_valid(previous.payload->>'recorded_at', 'timestamptz')
                           THEN (previous.payload->>'recorded_at')::timestamptz ELSE '-infinity'::timestamptz END)
                      <= (excluded.payload->>'recorded_at')::timestamptz
                  AND previous.payload->>'sha256' IS DISTINCT FROM excluded.payload->>'sha256'
                RETURNING substring(cache_key FROM length(%(prefix)s || 'current/')+1) AS suffix, payload AS doc,
                          OLD.payload AS prior
                ), history AS (
                    INSERT INTO football_notify.source_cache (cache_key, payload)
                    SELECT %(prefix)s || 'history/' || suffix || '/' || (doc->>'sha256'), doc FROM advanced
                    ON CONFLICT DO NOTHING
                ), occurrences AS (
                    SELECT suffix, doc, 1 AS successor FROM advanced
                    UNION ALL
                    SELECT a.suffix, a.prior, 0 FROM advanced a
                      JOIN football_notify.source_cache h ON h.cache_key =
                            %(prefix)s || 'history/' || a.suffix || '/' || (a.prior->>'sha256')
                     WHERE h.payload->>'recorded_at' <> a.prior->>'recorded_at'
                       AND (h.payload - 'recorded_at') = (a.prior - 'recorded_at')
                       AND NOT EXISTS (SELECT 1 FROM football_notify.source_cache t
                         WHERE starts_with(t.cache_key, %(prefix)s || 'publication/' || a.suffix || '/' ||
                                           (a.prior->>'recorded_at') || '/') AND t.payload->>'sha256'=a.prior->>'sha256')
                ), clocks AS (
                    SELECT doc, successor, %(prefix)s || 'publication/' || suffix || '/' || (doc->>'recorded_at') || '/' AS stem
                      FROM occurrences
                ), sequenced AS (
                    SELECT c.*, row_number() OVER (PARTITION BY stem ORDER BY successor) +
                                     (SELECT count(*) FROM football_notify.source_cache t
                                      WHERE t.cache_key >= c.stem AND t.cache_key < c.stem || ':') AS seq
                      FROM clocks c
                ), published AS (
                    INSERT INTO football_notify.source_cache(cache_key,payload)
                    SELECT stem || seq::text, jsonb_build_object('recorded_at', doc->>'recorded_at', 'sha256', doc->>'sha256',
                                                               'sequence', seq) FROM sequenced
                )
                SELECT count(*) AS n FROM advanced
                """, {"prefix": PREFIX, "rows": jsonb(updates), "now": now},
            ).fetchone()["n"]
        stats = _summarize(entries)
        stats["pending_persistence"] -= changed
        if any(item["league"] in {"cbb", "cwbb"} and _time(item["kickoff"]) > now
               and item["forecast"]["basis"] in {"unavailable", "market_reference"} for item in entries):
            from .basketball_scan.college_prediction_gaps import maintain
            stats["college_diagnostics"] = maintain(connection, now)
        return {"state": "complete" if not stats["pending_persistence"] else "retry", "changed": changed, **stats}
