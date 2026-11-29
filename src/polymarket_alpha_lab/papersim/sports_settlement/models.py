"""Registered basketball evidence model helpers."""
from __future__ import annotations
from ..basketball_study.models import (
    EURO_LEAGUES,
    EURO_VERSION,
    NBA_RATINGS_VERSION,
    NBA_VERSION,
    eurocl_fixture,
    normal_tail,
)
from ..basketball_study import nba_ratings as ratings
from polymarket_alpha_lab.papersim import nba_model
from statistics import median


def quote(model, kind, line, side):
    if model["model_version"] == NBA_RATINGS_VERSION and kind not in {"match_winner", "total"}:
        return None
    distributions = model["distributions"]
    if kind == "match_winner" and "moneyline" in model:
        probabilities = model["moneyline"]
    elif kind in {"match_winner", "spread"}:
        probabilities = [normal_tail(margin, sigma, line or 0.0) for margin, sigma, _, _ in distributions]
    elif kind == "total":
        probabilities = [normal_tail(total, sigma, line) for _, _, total, sigma in distributions]
    else:
        return None
    if side in {"away", "under"}:
        probabilities = [1.0 - probability for probability in probabilities]
    if not probabilities or any(not 0 <= value <= 1 for value in probabilities):
        return None
    if model["model_version"] == EURO_VERSION:
        centre = probabilities[-1]
    else:
        centre = median(probabilities)
    return {"model_median": centre, "qs_variants": probabilities}
