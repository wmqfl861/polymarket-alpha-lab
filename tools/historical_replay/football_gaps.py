"""Explain already-played gaps in the registered domestic winner studies."""

from collections import Counter

import football_admission as admission
import football_feed as feed
import football_store as store


def replay(now):
    with store.connect(read_only=True) as c, c.transaction():
        c.execute("set transaction isolation level repeatable read, read only")

        studies = c.execute(
            "select * from football_admission_study where registered_at <= %s order by league",
            (now,),
        ).fetchall()
        groups = admission._study_observations(c, studies, now)
        report = {"as_of_utc": now.isoformat(), "competitions": {}}
        for s in studies:
            _reasons, stats = admission._evaluate_study(s, groups)
            pending = []
            unscorable = []
            for fx in s["plan"]["fixtures"]:
                if fx["fixture_id"] not in stats["missing_fixtures"]:
                    continue
                start = feed.stamp(fx["kickoff"])
                if start > now:
                    pending.append(fx)
                    continue
                raw = groups[(s["league"], fx["fixture_id"])]
                valid = [r for r in raw if admission._valid_study_row(s, fx, r)]
                rec = c.execute(
                    """select count(*) n from football_forward_recommendation r join football_forward_contract c using(fixture_key,fixture_revision,market_id,outcome,kickoff)
                    where c.fixture_id=%s and r.model_version=%s and c.market_kind='match_winner'""",
                    (fx["fixture_id"], s["model_version"]),
                ).fetchone()["n"]
                reviews = c.execute(
                    """select j.stage,j.detail->'pregame_review_history' history from (select distinct fixture_key from football_forward_contract where fixture_id=%s) c join job j on j.fixture_key=c.fixture_key where j.stage in ('t30','t90','advance','safety')""",
                    (fx["fixture_id"],),
                ).fetchall()
                rv = [item for j in reviews for item in (j["history"] or [])]
                assert len(valid) == 3 and {r["side"] for r in valid} == {
                    "home",
                    "draw",
                    "away",
                }
                assert all(
                    admission._two_way_midpoint(r) is not None
                    and admission._verified_result(r, fx)
                    for r in valid
                )
                assert all(
                    not isinstance(x.get("candidates"), (dict, list)) for x in rv
                )
                clocks = {r["observed_at"] for r in valid}
                assert (
                    len(clocks) > 1
                    and len({r["evidence"]["model_digest"] for r in valid}) == 1
                )
                unscorable.append(
                    {
                        "round": fx["round"],
                        "kickoff_utc": fx["kickoff"],
                        "in_preregistered_gate_e": fx["fixture_id"]
                        in s["plan"]["gate_e_ids"],
                        "valid_affirmative_sides": len(valid),
                        "distinct_capture_batches": len(clocks),
                        "seconds_between_first_and_last_batch": (
                            max(clocks) - min(clocks)
                        ).total_seconds(),
                        "exact_same_snapshot_result": admission._fixture_triplet(
                            s, fx, raw
                        )
                        is not None,
                        "other_winner_recommendation_rows": rec,
                        "review_history_rows_checked": len(rv),
                        "review_stored_complete_board": False,
                    }
                )
            report["competitions"][s["league"]] = {
                "rounds": s["plan"]["rounds"],
                "scheduled": stats["expected_fixtures"],
                "scored": stats["holdout_fixtures"],
                "complete_rounds": stats["complete_matchweeks"],
                "gate_e": stats["gate_e"],
                "gate_e_evidence": stats["gate_e_evidence"],
                "not_started": len(pending),
                "missing_already_started": unscorable,
                "upcoming_by_round": dict(Counter(fx["round"] for fx in pending)),
            }
    report["storage"] = (
        "The managed observation table has one primary-key row per fixture revision, market, outcome, model version. Inserts retain the first eligible observation. The gate requires all affirmative selections share a capture time. If the three were first recorded at different times, later passes cannot replace them; a future fixture can qualify when the initial usable board is captured together. Pregame review history includes counts/coverage, not the three-leg evidence. An unrelated later closing quote is outside this observation window."
    )
    return report
