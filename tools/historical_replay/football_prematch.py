"""Pair original T-30..T-20 football observations with verified regulation scores."""

import math
from collections import Counter, defaultdict
from datetime import timedelta
from statistics import fmean, median

import football_admission as admission
import football_feed as feed
import football_forward as forward
import football_store as store

SQL = """
select o.fixture_key,o.fixture_revision,o.league,o.model_version,o.kickoff,o.observed_at,
       o.model_probability,o.model_observed_at,o.market_price,o.market_price_basis,o.bid_price,
       o.ask_price,o.book_observed_at,o.market_kind,o.line,o.team_side,o.side,o.market_id,
       o.outcome,o.evidence->'variants' variants,o.evidence->>'model_digest' model_digest,
       o.evidence->>'fixture_observed_at' fixture_at,o.evidence->>'market_observed_at' market_at,
       o.evidence->>'rule' observed_rule,o.evidence->>'condition_id'=c.condition_id obs_condition_ok,
       o.evidence->>'token_id'=c.token_id obs_token_ok,o.evidence->>'fixture_id'=c.fixture_id obs_fixture_ok,
       c.fixture_id,c.rule,c.evidence->'direct_contract_verified' direct_contract_verified,
       c.evidence->'regulation_verified' regulation_verified,
       r.observed_at result_at,r.state,r.won,r.home_goals,r.away_goals,
       r.evidence->>'rule' result_rule,r.evidence->>'source_status' source_status,
       r.evidence->>'token_id'=c.token_id result_token_ok,
       r.evidence->>'condition_id'=c.condition_id result_condition_ok,
       r.evidence->>'fixture_id'=c.fixture_id result_fixture_ok,
       r.evidence->'team_ids'=to_jsonb(c.team_ids) result_teams_ok
from football_forward_observation o
join football_forward_contract c using(fixture_key,fixture_revision,market_id,outcome,kickoff,league,market_kind,side)
left join football_forward_result r on (o.fixture_key,o.fixture_revision,o.market_id,o.outcome,o.kickoff,o.model_version) =
       (r.fixture_key,r.fixture_revision,r.market_id,r.outcome,r.kickoff,r.model_version) and r.observed_at <= %s
where o.observed_at <= %s and o.line is not distinct from c.line and o.team_side is not distinct from c.team_side
order by o.league,o.model_version,o.kickoff,c.fixture_id,o.market_kind,o.line,o.team_side,o.side
"""


def eligible(row):
    forecast, kickoff = row["observed_at"], row["kickoff"]
    model_at = row["model_observed_at"]
    if not kickoff - forward.FORECAST_OPEN <= forecast < kickoff - forward.FORECAST_END:
        return "outside_forecast_window"
    if (
        not model_at
        or not timedelta(0) <= forecast - model_at <= admission.model.MODEL_AGE
    ):
        return "model_clock"
    for name in ("fixture_at", "market_at"):
        seen = feed.stamp(row[name])
        if not seen or seen > forecast:
            return "evidence_clock"
    if not all(
        row[name] is True
        for name in (
            "obs_condition_ok",
            "obs_token_ok",
            "obs_fixture_ok",
            "direct_contract_verified",
            "regulation_verified",
        )
    ):
        return "contract_input_identity"
    if row["observed_rule"] != forward.RULE or row["rule"] != forward.RULE:
        return "contract_input_rule"
    ps = row["variants"]
    if (
        not row["model_digest"]
        or len(ps) != 10
        or not all(math.isfinite(x) and 0 <= x <= 1 for x in ps)
    ):
        return "model_evidence"
    if row["model_probability"] is None or not math.isclose(
        row["model_probability"], median(ps), abs_tol=1e-12
    ):
        return "model_evidence"
    if (
        row["state"] != "resolved"
        or row["source_status"] != "FT"
        or row["result_rule"] != forward.RULE
    ):
        return "missing_regulation_settlement"
    if not all(
        row[name] is True
        for name in (
            "result_token_ok",
            "result_condition_ok",
            "result_fixture_ok",
            "result_teams_ok",
        )
    ):
        return "settlement_identity"
    if not row["result_at"] or not row["result_at"] > kickoff:
        return "settlement_clock"
    score = row["home_goals"], row["away_goals"]
    if min(score) < 0 or forward._winning_selection(row, score) is not row["won"]:
        return "score_disagreement"
    return None


def build_boards(rows):
    # Two directions of one bet (or all three separate affirmative winner legs) form one fixture/scope.
    scoped = defaultdict(list)
    for row in rows:
        key = (
            row["league"],
            row["fixture_id"],
            row["model_version"],
            row["market_kind"],
            row["line"],
            row["team_side"],
        )
        scoped[key].append(row)
    boards = {}
    for key, originals in scoped.items():
        kind = key[3]
        directions = {
            "match_winner": ("home", "draw", "away"),
            "btts": ("yes", "no"),
            "total": ("over", "under"),
            "team_total": ("over", "under"),
        }[kind]
        selected = [r for r in originals if r["side"] in directions]
        if len(selected) != len(directions) or {r["side"] for r in selected} != set(
            directions
        ):
            continue
        if (
            len(
                {
                    (
                        r["fixture_key"],
                        r["fixture_revision"],
                        r["observed_at"],
                        r["kickoff"],
                        r["model_digest"],
                        r["home_goals"],
                        r["away_goals"],
                    )
                    for r in selected
                }
            )
            != 1
        ):
            continue
        if len({r["market_id"] for r in selected}) != (
            3 if kind == "match_winner" else 1
        ):
            continue
        legs = {r["side"]: r for r in selected}
        rs = [legs[s] for s in directions]
        wins = [index for index, r in enumerate(rs) if r["won"]]
        if len(wins) != 1:
            continue
        model_prob = [r["model_probability"] for r in rs]
        if kind == "match_winner":
            model_prob = [p / sum(model_prob) for p in model_prob]
        elif not math.isclose(sum(model_prob), 1, abs_tol=1e-10):
            continue
        prices = [admission._two_way_midpoint(r) for r in rs]
        prices_ok = (
            all(p is not None for p in prices)
            and max(r["book_observed_at"] for r in rs)
            - min(r["book_observed_at"] for r in rs)
            <= feed.BOOK_AGE
        )
        r = rs[0]
        boards[key] = {
            "model": model_prob,
            "result_index": wins[0],
            "market": [p / sum(prices) for p in prices] if prices_ok else None,
            "book_first": min(x["book_observed_at"] for x in rs) if prices_ok else None,
            "kickoff": r["kickoff"],
            "score": (r["home_goals"], r["away_goals"]),
        }
    return boards


def scores(vector, outcome):
    brier = sum((p - (i == outcome)) ** 2 for i, p in enumerate(vector))
    if len(vector) == 2:
        brier /= 2
    return brier, -math.log(max(1e-12, vector[outcome]))


def means(xs):
    return {
        "n": len(xs),
        "brier": fmean(x[0] for x in xs) if xs else None,
        "log_loss": fmean(x[1] for x in xs) if xs else None,
    }


def scopes_and_boards(c, now):
    originals = [dict(row) for row in c.execute(SQL, (now, now))]
    checks = [(r, eligible(r)) for r in originals]
    eligible_rows = [r for r, reason in checks if reason is None]
    boards = build_boards(eligible_rows)
    groups = defaultdict(list)
    for (league, fixture, version, kind, line, side), b in boards.items():
        groups[league, version, kind, line, side].append(b)
    data = []
    for (league, version, kind, line, side), bs in groups.items():
        paired = [b for b in bs if b["market"] is not None]
        data.append(
            {
                "league": league,
                "version": version,
                "market": kind,
                "line": line,
                "team_side": side,
                "all_scored_model": means(
                    [scores(b["model"], b["result_index"]) for b in bs]
                ),
                "paired_model": means(
                    [scores(b["model"], b["result_index"]) for b in paired]
                ),
                "paired_market": means(
                    [scores(b["market"], b["result_index"]) for b in paired]
                ),
            }
        )
    by_league = {}
    for league in sorted({r["league"] for r in originals}):
        items = [r for r in originals if r["league"] == league]
        matching = [(k, b) for k, b in boards.items() if k[0] == league]
        by_league[league] = {
            "fixtures_observed": len({r["fixture_id"] for r in items}),
            "fixtures_scored": len({k[1] for k, b in matching}),
            "fixtures_at_least_one_paired_market": len(
                {k[1] for k, b in matching if b["market"] is not None}
            ),
            "observed_legs": len(items),
        }
    return boards, {
        "original_legs": len(originals),
        "qualified_regulation_legs": len(eligible_rows),
        "fixture_count": len({(r["league"], r["fixture_id"]) for r in originals}),
        "settled_scored_fixtures": len({(k[0], k[1]) for k in boards}),
        "settled_fixtures_with_a_model_and_market_board": len(
            {(k[0], k[1]) for k, b in boards.items() if b["market"] is not None}
        ),
        "unique_model_fixture_scopes": len(boards),
        "market_paired_model_fixture_scopes": sum(
            b["market"] is not None for b in boards.values()
        ),
        "excluded_leg_reasons": dict(
            Counter(reason for _, reason in checks if reason is not None)
        ),
        "by_league": by_league,
        "per_exact_scope": data,
    }


def admission_at(conn, cutoff):
    rows = conn.execute(
        """SELECT DISTINCT ON (scope_key) decision
           FROM football_admission_history
           WHERE evaluated_at <= %s
           ORDER BY scope_key, evaluated_at DESC, id DESC""",
        (cutoff,),
    )
    return [row["decision"] for row in rows]


def replay(now):
    with store.connect(read_only=True) as conn, conn.transaction():
        conn.execute("set transaction isolation level repeatable read, read only")

        _boards, result = scopes_and_boards(conn, now)
        evaluation = conn.execute(
            """SELECT payload FROM source_cache
               WHERE cache_key='football_learning/admission'
                 AND (payload->>'evaluated_at')::timestamptz <= %s""",
            (now,),
        ).fetchone()
        decisions = admission_at(conn, now)
        counts = Counter(decision["status"] for decision in decisions)
        # History retains changed decisions only. An unchanged evaluation's
        # exact time cannot be inferred once its cache entry has been replaced.
        evaluated_utc = evaluation["payload"]["evaluated_at"] if evaluation else None
        newly_admitted = (
            len(evaluation["payload"]["newly_admitted"]) if evaluation else None
        )
        if counts["market_admitted"] == 0:
            newly_admitted = 0
        selected = {
            d["scope"]["league"]: {
                k: v
                for k, v in d["study"].items()
                if k
                in (
                    "registered_at",
                    "expected_fixtures",
                    "holdout_fixtures",
                    "holdout_market_pairs",
                    "complete_matchweeks",
                    "gate_e",
                    "gate_e_evidence",
                    "holdout_model_log_loss",
                    "holdout_market_log_loss",
                )
            }
            for d in decisions
            if d["scope"]["league"] in admission.GATE_E_FIXTURES
            and d["scope"]["model_version"] == "soccer-r23"
            and d["scope"]["market_kind"] == "match_winner"
        }
    result.update(
        {
            "read_at_utc": now.isoformat(),
            "admission_evaluated_utc": evaluated_utc,
            "admission_state_counts": dict(counts),
            "newly_admitted": newly_admitted,
            "prospective_winner_registration": selected,
            "method": "Original T-30..T-20 forecasts, ten-variant median and regulation FT team/contract identity, same-snapshot boards. 1X2 uses three normalized affirmative legs, binary markets use both sides of one contract, positive direction only reported. Market benchmarks use normalized fresh two-sided midpoints. Distinct fixture counts are independent of model version and market.",
        }
    )
    return result
