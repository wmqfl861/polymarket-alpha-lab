"""Football evidence collection from the registered football_totals_calibration source."""
from __future__ import annotations

from . import clubs as model
from . import public_data as feed
from dataclasses import dataclass
from datetime import datetime, timedelta
from polymarket_alpha_lab.papersim import soccer_model
from polymarket_alpha_lab.papersim.pipeline import MODEL_VERSION_SOCCER


LINES = (1.5, 2.5, 3.5)
TAIL_CONFIG = {
    "baseline": MODEL_VERSION_SOCCER, "lines": list(LINES), "method": "league_tail",
    "blend_weight": 0.25, "half_life_days": 60, "prior_matches": 30, "completion_lag_hours": 3,
}
TAIL_VERSION_PREFIX = "domestic-totals-league-tail-v1-"
REGISTRATION_KEY = "football/domestic-totals/1"
SCHEDULE_AMENDMENT_KEY = REGISTRATION_KEY + "/schedule-amendment/1"


def _tail_blend(probability, league_probability):
    weight = TAIL_CONFIG["blend_weight"]
    return (1 - weight) * probability + weight * league_probability


def _read_document(connection, key):
    row = connection.execute("SELECT payload FROM football_notify.source_cache WHERE cache_key=%s",
                             (key,)).fetchone()
    return row["payload"] if row else None


def read_registered(connection):
    registration = _read_document(connection, REGISTRATION_KEY)
    if registration is None:
        return None
    amendment = _read_document(connection, SCHEDULE_AMENDMENT_KEY)
    if amendment is None:
        return registration
    published = feed.stamp(amendment.get("amended_at"))
    registered_at = feed.stamp(registration.get("registered_at"))
    opens = feed.stamp(amendment.get("earliest_planned_capture_opens"))
    if (amendment.get("model_version") != registration["model_version"]
            or amendment.get("initial_registration_sha256") != feed.document_digest(registration)
            or amendment.get("sha256") != feed.document_digest({k: v for k, v in amendment.items() if k != "sha256"})
            or not all((published, registered_at, opens)) or not registered_at <= published < opens):
        return registration
    return registration | {
        "planned_matchweeks": amendment["planned_matchweeks"],
        "protocol": registration["protocol"] | {"holdout": amendment["holdout"]},
        "schedule_amendment": amendment,
    }


def _tail_version():
    return TAIL_VERSION_PREFIX + feed.document_digest(TAIL_CONFIG)[:16]


@dataclass(frozen=True)
class TotalsShadow:
    model_version: str
    model_observed_at: datetime
    projection: tuple
    evidence: dict
    league_overs: tuple[float, ...]

    @staticmethod
    def _supported(market, option):
        return (market.kind == "total" and market.team_side is None and market.line in LINES
                and option.side in ("over", "under"))

    def baseline_quote(self, market, option):
        if self._supported(market, option):
            return feed._model_quote(market, option, self.projection[1])
        return None

    def market_quote(self, market, option):
        if not self._supported(market, option):
            return None
        league_probability = self.league_overs[LINES.index(market.line)]
        overs = tuple(_tail_blend(soccer_model.over_probability(variant, market.line), league_probability)
                      for variant in self.projection[1])
        values = tuple(1 - p for p in overs) if option.side == "under" else overs
        return {"model_median": soccer_model.median(values), "qs_variants": values}


def make_shadow_context(info, now, registration, *, projection=None):
    """Return a dedicated forecast limited to the registered full-match goal lines."""
    if info.get("league") not in model.COMPETITIONS or info.get("state") != "scheduled":
        return None
    registration = feed.record(registration)
    version = registration.get("model_version")
    registered = feed.stamp(registration.get("registered_at"))
    kickoff = feed.stamp(info.get("kickoff"))
    if (registered is None or kickoff is None or not registered <= now < kickoff
            or version != _tail_version() or registration.get("parameters") != TAIL_CONFIG
            or registration.get("status") != "forward_shadow" or registration.get("season") != model._season(kickoff)):
        return None
    if projection is None:
        projection = feed._model_projection(info, now)
    if projection is None:
        return None
    data = projection[0]
    totals = feed.record(data.get("league_totals"))
    observed = feed.stamp(totals.get("observed_at"))
    overs = totals.get("overs")
    if (observed is None or not timedelta(0) <= now - observed <= model.MODEL_AGE
            or not isinstance(overs, list) or len(overs) != len(LINES)
            or not isinstance(totals.get("sha256"), str) or len(totals["sha256"]) != 64):
        return None
    overs = tuple(feed.number(value) for value in overs)
    if any(value is None or not 0 <= value <= 1 for value in overs) or list(overs) != sorted(overs, reverse=True):
        return None
    observed_at = max(observed, registered)
    model_digest = feed.document_digest({"production_input": data["sha256"], "model_version": version,
                                         "league_input": totals["sha256"]})
    evidence = {"sha256": model_digest, "registered_at": registration["registered_at"],
                "league_input_sha256": totals["sha256"], "calendar_source": data["source"],
                "baseline_model_version": MODEL_VERSION_SOCCER, "registered_season": registration["season"],
                "prior_matches": totals.get("prior_matches"), "recent_matches": totals.get("recent_matches")}
    amendment = feed.record(registration.get("schedule_amendment"))
    if amendment:
        evidence["schedule_amendment_sha256"] = amendment["sha256"]
    shadow_projection = (data | {"sha256": model_digest}, *projection[1:])
    return TotalsShadow(version, observed_at, shadow_projection, evidence, overs)
