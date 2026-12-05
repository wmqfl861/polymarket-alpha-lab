"""Check per-league counters emitted by one scheduled recommendation scan."""

from polymarket_alpha_lab.papersim.euro_soccer_sources import LEAGUES as EUROPEAN_STUDIES


FOOTBALL = frozenset("epl elc lal bun sea fl1 ere aseanc bra col2 uru1 uzb1".split()).union(EUROPEAN_STUDIES)
BASKETBALL = frozenset("nba cbb cwbb euroleague bkeurocup bkbbl bkvtb bkligend bkfr1 bkfr2 bkseriea bkcl".split())


def _count(value):
    return type(value) is int and value >= 0


def validate_leagues(payload):
    if not isinstance(payload, dict) or set(payload) != {"football", "basketball"}:
        raise ValueError("scheduled_league_coverage_incomplete")
    for sport, required in (("football", FOOTBALL), ("basketball", BASKETBALL)):
        rows = payload[sport]
        if not isinstance(rows, dict) or not required.issubset(rows) or not all(isinstance(row, dict) for row in rows.values()):
            raise ValueError("scheduled_league_coverage_incomplete")

    for row in payload["football"].values():
        sources = [row.get(k) for k in ("fresh_team_models", "archived_team_models", "market_references")]
        scheduled = row.get("scheduled")
        if not all(map(_count, [scheduled, row.get("formal_scopes"), *sources])) or sum(sources) > scheduled:
            raise ValueError("football_count_invalid")
        for field in ("focus_states", "zero_stake_states"):
            distribution = row.get(field)
            if not isinstance(distribution, dict) or not all(map(_count, distribution.values())) or sum(distribution.values()) != scheduled:
                raise ValueError("football_state_count_invalid")

    for row in payload["basketball"].values():
        counts = [row.get(k) for k in ("scheduled", "fresh", "model_inputs", "selected_for_cycle",
                                       "independently_matched", "priced_market_fixtures", "eligible_fixtures")]
        if not all(map(_count, counts)) or any(b > a for a, b in zip(counts, counts[1:])):
            raise ValueError("basketball_count_invalid")
        if row.get("scope") not in {"market_discovery_only", "registered_forward_model", "historical_model_without_registered_forward_inputs"}:
            raise ValueError("basketball_scope_invalid")
