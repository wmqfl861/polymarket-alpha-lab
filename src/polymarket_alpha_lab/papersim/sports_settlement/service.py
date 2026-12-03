"""Registered sports settlement, professional observation and college price-window dispatcher."""
from __future__ import annotations
from . import database as store
from ..basketball_study.cache import save_cache
from ..basketball_study.daily import task_lock
from collections import Counter


LATEST_COLLEGE = "basketball/college-scan"


LATEST_COLLEGE_WINDOW = "basketball/college-price-window"


LATEST_SETTLE = "sports/settlement"


SETTLE_LOCK = 21


COLLEGE_LOCK = 26


def college_scan(connection, *, window_only=False):
    from . import college_forward as college

    with task_lock(connection, COLLEGE_LOCK) as held:
        if not held:
            return {"state": "college_scan_running"}
        try:
            report = college.collect(connection, window_only=window_only)
            if not window_only and report["state"] in {"complete", "partial"}:
                report["forward_results"] = college.performance(connection)
        except Exception as exc:
            # Other sports have already committed their scan. Preserve the
            # failed study's status so the next scan can retry independently.
            report = {"state": "failed", "error": type(exc).__name__,
                      "observed_at": store.db_now(connection).isoformat()}
        if not window_only or report["state"] not in {"idle", "awaiting_registration"}:
            save_cache(connection, LATEST_COLLEGE_WINDOW if window_only else LATEST_COLLEGE, report)
        return report


def football_result(connection, bet):
    """Match the exact frozen recommendation, contract, source fixture revision and outcome."""
    result = connection.execute("""
        SELECT r.state,r.won,r.home_goals,r.away_goals,r.observed_at,r.source_url,r.evidence
        FROM football_forward_result r
        JOIN football_forward_contract c USING (fixture_key,fixture_revision,market_id,outcome,kickoff)
        WHERE r.fixture_key=%s AND r.fixture_revision=%s AND r.market_id=%s AND r.outcome=%s
        AND r.model_version=%s AND r.kickoff=%s AND c.token_id=%s AND c.condition_id=%s
        AND r.evidence->>'token_id'=c.token_id AND r.evidence->>'condition_id'=c.condition_id
        AND r.evidence->>'rule'='regulation_90_plus_stoppage'
        """, (bet["fixture_key"], bet["fixture_revision"], bet["market_id"], bet["outcome"],
              bet["model_version"], bet["kickoff"], bet["token_id"], bet["condition_id"])).fetchone()
    if not result:
        return None
    if result["state"] == "resolved" and type(result["won"]) is bool:
        outcome = "win" if result["won"] else "loss"
    elif result["state"] == "void" and result["evidence"].get("source_status") == "resolved_50_50":
        outcome = "split"
    else:
        return None
    proof = result["evidence"] | {"source_url": result["source_url"], "home_goals": result["home_goals"],
                                 "away_goals": result["away_goals"], "model_version": bet["model_version"]}
    return {"result": outcome, "evidence": proof, "resolved_at": result["observed_at"]}


def basketball_result(bet, now):
    from . import basketball

    saved = bet["settlement_evidence"]
    info = saved["fixture"]
    signal = saved["signal"]
    if any(str(signal.get(field)) != str(bet[field]) for field in ("market_id","outcome","token_id","condition_id","model_version")):
        raise ValueError("basketball_settlement_identity_mismatch")
    if store.timestamp(info["kickoff"]) != bet["kickoff"]:
        raise ValueError("basketball_settlement_kickoff_mismatch")
    return basketball.result(info, signal, now)


def settle(connection, *, restart_key):
    from .. import sports_paper_portfolio as portfolio

    with task_lock(connection, SETTLE_LOCK) as held:
        if not held:
            return {"state": "another_settlement_running"}
        now = store.db_now(connection)
        pending = portfolio.open_positions(connection, due_before=now, restart_key=restart_key)
        outcomes = Counter()
        errors = []
        for bet in pending:
            try:
                with connection.transaction():
                    if bet["sport"] == "football":
                        resolved = football_result(connection, bet)
                    else:
                        resolved = basketball_result(bet, now)
                    if resolved is None:
                        outcomes["awaiting_source"] += 1
                        continue
                    identity = {key: bet[key] for key in ("sport", "fixture_key", "fixture_revision", "market_id",
                                                           "outcome", "token_id", "condition_id", "model_version")}
                    portfolio.settle(connection, restart_key=restart_key, **identity, result=resolved["result"],
                                     evidence=resolved["evidence"], resolved_at=resolved["resolved_at"])
                outcomes[resolved["result"]] += 1
            except Exception as exc:
                errors.append({"market": bet["market_id"], "error": type(exc).__name__, "reason_code": "position_failed"})
        report = {"state": "needs_retry" if errors else "complete", "observed_at": now.isoformat(),
                  "due": len(pending), "outcomes": dict(outcomes), "errors": errors}
        save_cache(connection, LATEST_SETTLE, report)
        return report


def settle_and_collect(connection, *, restart_key):
    from . import forward as basketball_forward

    stages = (
        ("settlement", settle, {"restart_key": restart_key}),
        ("basketball_observations", basketball_forward.tick, {}),
        ("college_price_window", college_scan, {"window_only": True}),
    )
    reports = {}
    for name, run, options in stages:
        try:
            reports[name] = run(connection, **options)
        except Exception as exc:
            # The scheduled session is autocommit. Individual writes own their transaction.
            reports[name] = {"state": "failed", "reason_code": name + "_failed", "error": type(exc).__name__}
    return reports
