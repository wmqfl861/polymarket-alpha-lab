"""Replay all seven domestic r23 soccer markets and the registered WP-P4 targets."""

import math
from collections import defaultdict
from datetime import timedelta
from statistics import median

import football_admission as admission
import football_domestic_study as study
import football_store as store
from football_prematch import admission_at, means, scopes_and_boards, scores

from polymarket_alpha_lab.papersim import soccer_model
from polymarket_alpha_lab.papersim.optimize import dataset


def affirmative_outputs(variants, hg, ag, market, line, team):
    if market == "match_winner":
        p = [
            median([getattr(v.outputs, f) for v in variants])
            for f in ("home_win", "draw", "away_win")
        ]
        return [v / sum(p) for v in p], 0 if hg > ag else 2 if ag > hg else 1, p
    if market == "btts":
        p = median([soccer_model.both_teams_to_score(v.outputs) for v in variants])
        won = bool(hg and ag)
    elif market == "total":
        p = median([soccer_model.over_probability(v.outputs, line) for v in variants])
        won = hg + ag > line
    else:
        assert market == "team_total" and team in ("home", "away")
        p = median(
            [soccer_model.team_total_over(v.outputs, team, line) for v in variants]
        )
        won = (hg if team == "home" else ag) > line
    return [p, 1 - p], 0 if won else 1, None


def registered_audit(league, season, cutoff, readback, seasons, seeds, registration):
    # Calendar snapshots advance in the source cache. A later calendar is
    # usable only if every verified result hash and every dated fold match.
    spec = study.model.COMPETITIONS[league]
    expected_xg = {
        s["season"]: s["verified_xg_cache_sha256"] for s in registration["sources"]
    }
    for clock in (cutoff, readback):
        audit, _ = study._league_history(league, season, clock, seasons, seeds)
        actual_xg = {s["season"]: s["verified_xg_cache_sha256"] for s in audit.sources}
        folds, _ = dataset.build_folds(
            audit, league=spec.model_league, season=str(season)
        )
        if (
            actual_xg == expected_xg
            and study._folds_fingerprint(folds) == registration["fold_inputs_sha256"]
        ):
            return audit, folds
    raise ValueError(
        f"Registered historical fold or xG inputs unavailable for {league}"
    )


def replay(now):
    with store.connect(read_only=True) as conn, conn.transaction():
        conn.execute("set transaction isolation level repeatable read, read only")

        readback = store.db_now(conn)
        seasons = store.source_cache(conn)
        latest = conn.execute(
            "select report from football_domestic_study where (report->>'as_of')::timestamptz <= %s order by study_day desc limit 1",
            (now,),
        ).fetchone()["report"]
        circles = [
            decision
            for decision in admission_at(conn, now)
            if decision["scope"]["model_version"] == "soccer-r23"
        ]
        boards, _ = scopes_and_boards(conn, now)
        protocol = study._protocol()
        registration = study.totals.read_registered(conn)
        tail = study.totals.forward_progress(
            conn, registration, now, protocol.paired_block_interval
        )
    by_league = defaultdict(dict)
    for item in circles:
        scope = item["scope"]
        line = float(scope["line"]) if scope["line"] is not None else None
        by_league[scope["league"]][(scope["market_kind"], line, scope["team_side"])] = (
            item["status"]
        )
    observed_scopes = {lg: set(items) for lg, items in by_league.items()}
    for lg, kind, raw_line, side, version in admission.EXISTING_SCOPES:
        assert version == "soccer-r23"
        line = float(raw_line) if raw_line is not None else None
        by_league[lg].setdefault((kind, line, side), "existing_approved")
    target = study.model._season(now)
    seeds = study.model._seed_rows(
        study.model.PUBLIC_SEEDS,
        {f"{l}_{s}" for l in study.CODE_BY_LEAGUE for s in (target - 1, target)},
    )
    out = {
        "read_at_utc": now.isoformat(),
        "latest_registered_study_utc": latest["as_of"],
        "version": latest["version"],
        "source_protocol_sha256": study.PROTOCOL_SHA256,
        "leagues": {},
        "method": "Project round-prefix xG replay, estimated publication via the registered three-hour completion lag. Production probabilities are medians of the ten original variants. Categorical 1X2 uses 3 normalized affirmative probabilities. Binary affirmative/outcome comparisons report ordinary Brier and log loss. Prices, when paired, are complete, synchronized archived CLOB midpoints at T-30..T-20 for the exact match, settlement and market, captured after the historical fold cutoff. Last-minute lineup inputs and fills have not been reconstructed.",
    }
    out["line_coverage"] = {
        "whitelist_total_half_lines": [0.5, 19.5],
        "whitelist_team_half_lines": [0.5, 19.5],
        "production_grid_max_goals_per_team": soccer_model.GRID_MAX_GOALS,
        "team_half_lines_above_grid": [10.5, 19.5],
        "out_of_grid_status": "The frozen grid hard-zeros over probabilities above ten goals per side. Those sides are counted separately and omitted from model ranking/loss comparisons.",
        "largest_full_time_line_with_actual_capture": 8.5,
        "largest_team_line_with_actual_capture": 5.5,
    }
    for lg in sorted(study.model.COMPETITIONS):
        league = latest["leagues"][lg]
        audit, folds = registered_audit(
            lg, target, now, readback, seasons, seeds, league
        )
        digest = study._folds_fingerprint(folds)
        original = {r[0]: r for r in league["retrospective"]["rows"]}
        assert len(original) == league["retrospective"]["forecast_count"]
        rows = defaultdict(lambda: defaultdict(list))
        checked = set()
        for fold in folds:
            assert all(
                max(t.kickoff, t.source_kickoff or t.kickoff)
                + timedelta(hours=fold.completion_lag_hours)
                < fold.cutoff
                for t in fold.train
            )
            snap = protocol.production_snapshot(audit, fold)
            assert snap
            for match in fold.test:
                fixture = match.match_id.rsplit(":", 1)[-1]
                assert fixture not in checked
                checked.add(fixture)
                prev = original[fixture]
                assert (
                    prev[4] == fold.block_id
                    and (prev[2], prev[3]) == (match.home_goals, match.away_goals)
                    and match.kickoff >= fold.cutoff
                )
                variants = soccer_model.fixture_variants(
                    snap,
                    match.home_team,
                    match.league,
                    match.away_team,
                    match.league,
                    season=match.season,
                )
                assert len(variants) == 10
                for kind, line, team in by_league[lg]:
                    if kind == "team_total" and line > soccer_model.GRID_MAX_GOALS:
                        assert all(
                            soccer_model.team_total_over(v.outputs, team, line) == 0
                            for v in variants
                        )
                        continue
                    probs, outcome, raw = affirmative_outputs(
                        variants, match.home_goals, match.away_goals, kind, line, team
                    )
                    if kind == "match_winner":
                        assert all(
                            math.isclose(a, b, abs_tol=1e-12, rel_tol=0)
                            for a, b in zip(
                                raw, prev[5]["production10"][0], strict=True
                            )
                        )
                    if kind == "total" and line in protocol.TOTAL_LINES:
                        assert math.isclose(
                            probs[0],
                            prev[5]["production10"][1][str(line)],
                            abs_tol=1e-12,
                            rel_tol=0,
                        )
                    board = boards.get((lg, fixture, "soccer-r23", kind, line, team))
                    price = None
                    if (
                        board
                        and board["market"] is not None
                        and fold.cutoff <= board["book_first"]
                    ) and (
                        board["kickoff"] == match.kickoff
                        and board["score"] == (match.home_goals, match.away_goals)
                        and board["result_index"] == outcome
                    ):
                        price = board["market"]
                    forecasts = {"production10": probs}
                    if kind == "match_winner":
                        p = prev[5]["recalibrated"][0]
                        forecasts["recalibrated"] = [v / sum(p) for v in p]
                    elif kind == "total" and line in protocol.TOTAL_LINES:
                        p = prev[5]["recalibrated"][1][str(line)]
                        forecasts["recalibrated"] = [p, 1 - p]
                    for name, vec in forecasts.items():
                        tally = rows[name, kind, line, team]
                        score = scores(vec, outcome)
                        tally["all"].append(score)
                        if price is not None:
                            tally["paired_model"].append(score)
                            tally["paired_market"].append(scores(price, outcome))
        assert checked == set(original)
        data = []
        for (name, kind, line, team), tally in rows.items():
            data.append(
                {
                    "model": name,
                    "market": kind,
                    "line": line,
                    "team_side": team,
                    "all_results": means(tally["all"]),
                    "paired_model": means(tally["paired_model"]),
                    "paired_market": means(tally["paired_market"]),
                    "present_in_runtime_observation_registry": (kind, line, team)
                    in observed_scopes[lg],
                    "current_scope_status": by_league[lg][kind, line, team]
                    if name == "production10"
                    else league["prospective"]["recommendation_version_status"],
                }
            )
        for name in ("production10", "recalibrated"):
            original_metrics = league["retrospective"]["summary"]["models"][name]
            winner = next(
                x["all_results"]
                for x in data
                if x["model"] == name and x["market"] == "match_winner"
            )
            for a, b in (
                (winner["brier"], original_metrics["brier_1x2"]),
                (winner["log_loss"], original_metrics["logloss_1x2"]),
            ):
                assert math.isclose(a, b, abs_tol=1e-12, rel_tol=0)
        out["leagues"][lg] = {
            "history_matches": league["source_history_matches"],
            "holdout_fixtures": len(original),
            "holdout_rounds": len(folds),
            "structurally_zero_team_scopes": sum(
                k == "team_total" and line > soccer_model.GRID_MAX_GOALS
                for k, line, team in by_league[lg]
            ),
            "fold_inputs_sha256": digest,
            "registered_output_checks": "agreed per fixture: r23 1X2 affirmative legs and 1.5/2.5/3.5; agreed aggregate 1X2 losses for both models",
            "exact_scopes": sorted(
                data,
                key=lambda d: (
                    d["model"],
                    d["market"],
                    str(d["line"]),
                    str(d["team_side"]),
                ),
            ),
        }
    out["rolling_totals_logit_holdout"] = {
        k: latest["totals_calibration"][k]
        for k in ("status", "training", "holdout", "primary_line", "information_mode")
    }
    out["rolling_totals_logit_holdout"]["model_version"] = latest["totals_calibration"][
        "model"
    ]["model_version"]
    out["rolling_totals_logit_holdout"]["comparisons"] = {
        k: v["pooled"] for k, v in latest["totals_calibration"]["comparisons"].items()
    }
    out["prospective_league_tail"] = {
        "version": tail["model_version"],
        "registration": tail["registered_at"],
        "leagues": {},
    }
    for lg, markets in tail["leagues"].items():
        out["prospective_league_tail"]["leagues"][lg] = {
            mark: {
                k: v
                for k, v in view.items()
                if k
                in (
                    "market_pairs",
                    "captured_pairs",
                    "scored_fixtures",
                    "expected_fixtures",
                    "complete_matchweeks",
                    "formal_admission",
                    "binary_market_diagnostic",
                )
            }
            for mark, view in markets.items()
        }
    return out
