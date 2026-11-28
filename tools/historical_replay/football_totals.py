"""Replay the two frozen domestic match-total calibrations and compare registered scores."""

import football_domestic_study as study
import football_store as store
import football_totals_calibration as totals
from football_domestic import registered_audit


def replay(now, book_dir):
    with store.connect(read_only=True) as c, c.transaction():
        c.execute("set transaction isolation level repeatable read, read only")

        readback = store.db_now(c)
        source = store.source_cache(c)
        reg = totals.read_registered(c)
        old = c.execute(
            "select report from football_domestic_study where (report->>'as_of')::timestamptz <= %s order by study_day desc limit 1",
            (now,),
        ).fetchone()["report"]
    p = study._protocol()
    season = study.model._season(now)
    seeds = study.model._seed_rows(
        study.model.PUBLIC_SEEDS,
        {f"{l}_{s}" for l in study.CODE_BY_LEAGUE for s in (season - 1, season)},
    )
    recent = []
    for lg in sorted(study.model.COMPETITIONS):
        audit, _ = registered_audit(
            lg, season, now, readback, source, seeds, old["leagues"][lg]
        )
        recent.extend(
            totals.replay(
                lg, audit, source, old["leagues"][lg]["retrospective"]["rows"], now
            )
        )
    archive, prior_seeds, provenance = totals.archived_history(now)
    evidence = reg["historical_evidence"]
    assert provenance == evidence["independent_sources"]
    independent = []
    for lg in totals.BOOKMAKER_FILES:
        audit, _ = study._league_history(
            lg, totals.INDEPENDENT_SEASON, now, archive, prior_seeds
        )
        independent.extend(
            totals.replay(
                lg,
                audit,
                archive,
                (),
                now,
                season_start=totals.INDEPENDENT_SEASON,
                start=totals.INDEPENDENT_START,
                end=totals.INDEPENDENT_END,
                training_split=None,
            )
        )
    logit = totals.research(
        recent, p.paired_block_interval, frozen=old["totals_calibration"]["model"]
    )
    tail = totals.research_tail(
        recent,
        independent,
        p.paired_block_interval,
        sources=provenance,
        book_dir=book_dir,
    )
    assert logit["model"] == old["totals_calibration"]["model"]
    assert (
        tail["model"]["model_version"] == reg["model_version"]
        and tail["market_sources"] == evidence["market_sources"]
    )

    # Source rows are copied in league-code order; block bootstrap seeds also require the original league order.
    def compact_scores(comparison):
        return {
            line: {
                k: {"matches": v["matches"], "mean": v.get("mean")}
                for k, v in view["pooled"].items()
            }
            for line, view in comparison.items()
        }

    def matching(primary, registered):
        import math

        if isinstance(primary, (float, int)) and not isinstance(primary, bool):
            return isinstance(registered, (float, int)) and math.isclose(
                primary, registered, rel_tol=1e-12, abs_tol=1e-12
            )
        if isinstance(primary, dict):
            return primary.keys() == registered.keys() and all(
                matching(v, registered[k]) for k, v in primary.items()
            )
        return primary == registered

    logit_means = compact_scores(logit["comparisons"])
    independent_means = compact_scores(tail["independent_scores"]["comparisons"])
    recent_means = compact_scores(tail["recent_exploratory_scores"]["comparisons"])
    for new, previous in (
        (logit_means, compact_scores(old["totals_calibration"]["comparisons"])),
        (
            independent_means,
            compact_scores(evidence["independent_scores"]["comparisons"]),
        ),
        (
            recent_means,
            compact_scores(evidence["recent_exploratory_scores"]["comparisons"]),
        ),
    ):
        assert matching(new, previous), "cohort counts or scores differ"
    res = {
        "as_of": now.isoformat(),
        "logit_version": logit["model"]["model_version"],
        "logit_status": logit["status"],
        "logit_training": logit["training"],
        "logit_holdout": logit["holdout"],
        "logit_pooled": logit_means,
        "league_tail_version": tail["model"]["model_version"],
        "independent_tail_sample": tail["independent_sample"],
        "independent_tail_pooled": independent_means,
        "recent_exploratory_tail_sample": tail["recent_exploratory_sample"],
        "recent_exploratory_tail_pooled": recent_means,
        "checks": "All registered pooled counts and mean scores on the three exact lines agree within 1e-12; the five bookmaker source hashes and independent fixture source hashes match.",
        "method": "Frozen parameters, forecast-before-result round replay. Bookmaker closing over/under 2.5 compares probabilities only.",
    }
    return res
