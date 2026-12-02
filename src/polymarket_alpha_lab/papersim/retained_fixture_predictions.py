"""Read original pre-kickoff team forecasts in batches for completed fixture reports."""
from collections import defaultdict
from datetime import datetime

from . import soccer_model
from .basketball_scan.prediction_report import basketball_predictions
from .basketball_study.public_data import stamp, utc_iso
from .football_admission import registry
from .football_evidence.database import is_hex
from .pipeline import MODEL_VERSION_SOCCER
from .sports_settlement.forward import STUDY


_FOOTBALL_SIDES = ("home", "draw", "away", "over_2_5", "under_2_5")
_BASIS = "retained_forward_model"
_TARGET = "unnest(%(ids)s::text[], %(revisions)s::integer[], %(kickoffs)s::timestamptz[]) AS wanted(id, rev, kickoff)"


def _query_parameters(games, now):
    return {"ids": [f["id"] for f in games], "revisions": [f["revision"] for f in games],
            "kickoffs": [f["kickoff"] for f in games], "now": now}


def _bound(fixture, row, now):
    return ((fixture["id"], fixture["revision"], fixture["kickoff"], fixture["info"].get("league"))
            == (row["fixture_key"], row["fixture_revision"], row["kickoff"], row["league"])
            and row["observed_at"] < row["kickoff"] <= now)


def _document(fixture, observed, models, *, source, selected):
    model = models[selected]
    return {"basis": _BASIS, "fixture_id": fixture["id"], "revision": fixture["revision"],
            "kickoff": utc_iso(fixture["kickoff"]), "observed_at": utc_iso(observed), "source": source,
            "model_version": model["model_version"], "probabilities": model["probabilities"], "models": models,
            "partial": model.get("partial", False), "reason": "", "report_only": True}


def _football_groups(fixtures, rows, now):
    batches = defaultdict(lambda: defaultdict(lambda: defaultdict(list)))
    for row in rows:
        game = fixtures[row["fixture_key"]]
        if not _bound(game, row, now) or len(row["team_ids"]) != 2:
            continue
        info = game["info"]
        expected = {"fixture_id": row["provider_id"], "fotmob_league_id": row["provider_league"],
                    "fotmob_home_id": row["team_ids"][0], "fotmob_away_id": row["team_ids"][1]}
        if (not all(expected.values()) or len(set(row["team_ids"])) != 2
                or any(info.get(k) is not None and str(info[k]) != v for k, v in expected.items())):
            continue
        values = row["variants"]
        p = row["probability"]
        if (not row["model_observed_at"] or row["model_observed_at"] > row["observed_at"]
                or not is_hex(row["digest"]) or not isinstance(values, list) or len(values) != 10
                or not all(type(v) in (int, float) and 0 <= v <= 1 for v in values)
                or type(p) not in (int, float) or not 0 <= p <= 1 or abs(soccer_model.median(values) - p) > 1e-12):
            continue
        identity = (row["model_version"], row["model_observed_at"], row["digest"],
                    row["provider_id"], row["provider_league"], *row["team_ids"])
        batches[game["id"]][row["observed_at"]][identity].append(row)
    result = {}
    for key, captures in batches.items():
        game, best = fixtures[key], None
        reference = registry.model_version(game["info"]["league"]) or MODEL_VERSION_SOCCER
        for clock, groups in captures.items():
            # Two input identities for one version and capture make that version ambiguous.
            versions = [identity[0] for identity in groups]
            models = []
            for identity, points in groups.items():
                version, model_at, digest = identity[:3]
                if versions.count(version) != 1:
                    continue
                directions = {r["side"]: r for r in points}
                if len(directions) != len(points):
                    continue
                ps = {side: directions[side]["probability"] for side in _FOOTBALL_SIDES if side in directions}
                missing = [side for side in _FOOTBALL_SIDES if side not in ps]
                models.append({"model_version": version, "observed_at": utc_iso(model_at), "sha256": digest,
                               "fixture_id": identity[3], "provider_league_id": identity[4], "team_ids": list(identity[5:]),
                               "probabilities": ps, "partial": bool(missing), "missing_outcomes": missing,
                               "variant_probabilities": {k:directions[k]["variants"] for k in ps},
                               "market_ids": {k:directions[k]["market_id"] for k in ps}})
            if not models:
                continue
            models.sort(key=lambda m: (m["model_version"] != reference, -len(m["probabilities"]), m["model_version"]))
            first = models[0]
            priority = (first["model_version"] == reference, len(first["probabilities"]), clock)
            if best is None or priority > best:
                result[key] = _document(game, clock, models, source="football_forward_observation", selected=0)
                best = priority
    return result


def _football(connection, games, now):
    rows = connection.execute(f"""
        SELECT o.fixture_key, o.fixture_revision, o.kickoff, o.league, o.observed_at, o.model_observed_at, o.model_version,
               o.model_probability AS probability, o.market_id, o.evidence->>'model_digest' AS digest,
               o.evidence->'variants' AS variants, c.fixture_id AS provider_id, c.team_ids, c.provider_league_id AS provider_league,
               CASE WHEN o.market_kind='total' THEN o.side || '_2_5' ELSE o.side END AS side
          FROM {_TARGET}
          JOIN football_notify.football_forward_observation o
            ON (o.fixture_key,o.fixture_revision,o.kickoff)=(wanted.id,wanted.rev,wanted.kickoff)
          JOIN football_notify.football_forward_contract c
            USING (fixture_key, fixture_revision, market_id, outcome, league, market_kind, side)
         WHERE o.model_probability IS NOT NULL AND o.model_observed_at <= o.observed_at
           AND o.observed_at < o.kickoff AND o.kickoff <= %(now)s
           AND c.kickoff=o.kickoff AND c.line IS NOT DISTINCT FROM o.line AND c.team_side IS NULL AND o.team_side IS NULL
           AND c.rule='regulation_90_plus_stoppage' AND c.rule=o.evidence->>'rule'
           AND c.evidence->>'regulation_verified'='true' AND o.evidence->>'regulation_verified'='true'
           AND c.fixture_id=o.evidence->>'fixture_id' AND c.condition_id=o.evidence->>'condition_id'
           AND c.token_id=o.evidence->>'token_id' AND cardinality(c.team_ids)=2
           AND ((o.market_kind='match_winner' AND o.line IS NULL AND o.side IN ('home','draw','away')
                 AND lower(o.outcome)='yes')
             OR (o.market_kind='total' AND o.line=2.5 AND o.side IN ('over','under') AND lower(o.outcome)=o.side))
    """, _query_parameters(games, now))
    return _football_groups({f["id"]:f for f in games}, rows, now)


def _basketball_result(fixture, sample, now):
    if not _bound(fixture, sample, now) or sample["started_at"] > sample["observed_at"]:
        return None
    info = sample["packet"]
    target = fixture["info"]
    if ((info.get("id"), info.get("league"), stamp(info.get("kickoff")), info.get("sport"))
            != (fixture["id"], target.get("league"), fixture["kickoff"], "basketball")
            or any(target.get(k) is not None and info.get(k) != target[k] for k in ("home_id", "away_id", "fixture_id"))):
        return None
    official = info.get("basketball_official") or {}
    if "schedule_observed_at" in official:
        schedule_at = stamp(official["schedule_observed_at"])
        if schedule_at is None or schedule_at > sample["observed_at"]:
            return None
    projection = basketball_predictions(info, as_of=sample["observed_at"])
    models = projection["models"]
    if not models:
        return None
    doc = _document(fixture, sample["observed_at"], models, source="basketball_forward_snapshot", selected=-1)
    doc.update(sample_id=sample["sample_id"], phase=sample["phase"])
    if projection.get("model_gaps"):
        doc["model_gaps"] = projection["model_gaps"]
    return doc


def _basketball_samples(connection, games, now, *, older):
    params = _query_parameters(games, now) | {"study": STUDY, "older": older}
    return connection.execute(f"""
        WITH ordered AS MATERIALIZED (
            SELECT s.sample_id, row_number() OVER (
                       PARTITION BY s.fixture_key, s.fixture_revision ORDER BY s.captured_at DESC, s.sample_id DESC) AS age
              FROM {_TARGET}
              JOIN football_notify.basketball_forward_snapshot s
                ON (s.fixture_key,s.fixture_revision,s.kickoff)=(wanted.id,wanted.rev,wanted.kickoff)
             WHERE s.study_key=%(study)s AND s.phase IN ('forward','closing') AND s.started_at <= s.captured_at
               AND s.captured_at < s.kickoff AND s.kickoff <= %(now)s
        )
        SELECT s.sample_id, s.fixture_key, s.fixture_revision, s.kickoff, s.league, s.phase, s.started_at,
               s.captured_at AS observed_at, jsonb_build_object(
                  'id', s.fixture->'id', 'league', s.fixture->'league', 'sport', s.fixture->'sport',
                  'state', s.fixture->'state', 'kickoff', s.fixture->'kickoff', 'home_id', s.fixture->'home_id',
                  'away_id', s.fixture->'away_id', 'fixture_id', s.fixture->'fixture_id', 'model', s.fixture->'model',
                  'nba_ratings_model', s.fixture->'nba_ratings_model',
                  'basketball_contracts', jsonb_path_query_array(s.fixture,
                      '$.basketball_contracts[*] ? (@.direct_contract_verified == true && @.market_kind == "total")'),
                  'basketball_official', (s.fixture->'basketball_official') - 'home_score' - 'away_score') AS packet
          FROM ordered JOIN football_notify.basketball_forward_snapshot s USING (sample_id)
         WHERE (ordered.age > 1) = %(older)s
         ORDER BY s.fixture_key, s.captured_at DESC, s.sample_id DESC
    """, params)


def _basketball(connection, games, now):
    fixtures, result = {f["id"]:f for f in games}, {}
    for older in (False, True):
        unresolved = [f for f in games if f["id"] not in result]
        if not unresolved:
            break
        for sample in _basketball_samples(connection, unresolved, now, older=older):
            key = sample["fixture_key"]
            if key not in result:
                forecast = _basketball_result(fixtures[key], sample, now)
                if forecast:
                    result[key] = forecast
    return result


def retained_forecasts(connection, fixtures, now):
    """Return point-in-time, report-only forecasts for the requested past fixture revisions."""
    if not isinstance(now, datetime) or now.utcoffset() is None:
        raise ValueError("An aware reporting clock is required")
    by_sport = defaultdict(list)
    for f in fixtures:
        if f["kickoff"] <= now:
            by_sport[f["info"].get("sport", "football")].append(f)
    result = {}
    if games := by_sport.get("football"):
        result.update(_football(connection, games, now))
    if games := by_sport.get("basketball"):
        result.update(_basketball(connection, games, now))
    return result
