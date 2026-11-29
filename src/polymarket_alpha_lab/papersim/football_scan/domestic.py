"""Football scan and queue from the registered football_totals_calibration source."""
from __future__ import annotations

from . import clubs as model
from . import public_data as feed
from ..football_evidence.domestic import LINES, TAIL_CONFIG
from datetime import timedelta
from statistics import fmean


COMPLETION_LAG = timedelta(hours=3)


def league_tail_inputs(competition, current, prior, as_of):
    """Smooth recent regulation goal tails toward the complete prior season."""
    safe = as_of - COMPLETION_LAG
    seasons = []
    for block in (prior, current):
        complete = model._finished(feed.record(block.get("calendar")), safe)
        results = feed.record(block.get("results"))
        seasons.append([(mid, row["kickoff"], sum(result[2:]))
                        for mid, row in sorted(complete.items())
                        if (result := model._known_result(results.get(mid), row)) is not None])
    previous, recent = seasons
    if len(previous) != competition.matches_per_season:
        return None
    half_life = timedelta(days=TAIL_CONFIG["half_life_days"])
    prior_weight = TAIL_CONFIG["prior_matches"]
    weighted = [(2 ** (-(as_of - feed.stamp(at)) / half_life), goals) for _, at, goals in recent]
    effective = sum(weight for weight, _ in weighted)
    overs = [(prior_weight * fmean(goals > line for _, _, goals in previous)
              + sum(weight for weight, goals in weighted if goals > line)) / (prior_weight + effective)
             for line in LINES]
    return {"overs": overs, "recent_matches": len(recent), "prior_matches": len(previous),
            "sha256": feed.document_digest([feed.utc_iso(as_of), previous, recent])}
