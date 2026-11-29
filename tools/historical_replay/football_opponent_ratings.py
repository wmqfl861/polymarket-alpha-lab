"""One time-weighted, opponent-adjusted Poisson model for the OPT-5 replay only."""

from collections import defaultdict
from datetime import datetime

from polymarket_alpha_lab.papersim.soccer_model import variant_outputs

HALF_LIFE_DAYS = 365
PRIOR_GOALS = 8


def league_ratings(matches, cutoff):
    """Fit attack and defensive vulnerability relative to a league's own scoring rates."""
    weighted = []
    home_goals = away_goals = total_weight = 0.0
    for match in matches:
        when = datetime.fromisoformat(match["kickoff"])
        age_seconds = (cutoff - when).total_seconds()
        if age_seconds < 48 * 3600:
            continue
        weight = 2 ** (-age_seconds / (86400 * HALF_LIFE_DAYS))
        home, away = match["home"], match["away"]
        home_scored, away_scored = match["score"]
        weighted.append((home, away, home_scored, away_scored, weight))
        home_goals += weight * home_scored
        away_goals += weight * away_scored
        total_weight += weight
    if not total_weight or min(home_goals, away_goals) <= 0:
        raise ValueError("Insufficient historical league scoring data")
    home_rate, away_rate = home_goals / total_weight, away_goals / total_weight
    # Aggregate exposure by opponent; every eligible fixture contributes exactly once.
    exposures = defaultdict(float)
    scored, conceded = defaultdict(float), defaultdict(float)
    for home, away, home_score, away_score, weight in weighted:
        scored[home] += weight * home_score
        scored[away] += weight * away_score
        conceded[away] += weight * home_score
        conceded[home] += weight * away_score
        exposures[home, away] += weight * home_rate
        exposures[away, home] += weight * away_rate

    teams = sorted(scored)
    attack = defense = dict.fromkeys(teams, 1.0)
    for _ in range(500):
        exposure = dict.fromkeys(teams, float(PRIOR_GOALS))
        for (team, opponent), count in exposures.items():
            exposure[team] += count * defense[opponent]
        new_attack = {team: (scored[team] + PRIOR_GOALS) / exposure[team] for team in teams}
        exposure = dict.fromkeys(teams, float(PRIOR_GOALS))
        for (team, opponent), count in exposures.items():
            exposure[opponent] += count * new_attack[team]
        new_defense = {team: (conceded[team] + PRIOR_GOALS) / exposure[team] for team in teams}
        delta = max(max(abs(new_attack[t] - attack[t]), abs(new_defense[t] - defense[t])) for t in teams)
        attack, defense = new_attack, new_defense
        if delta < 1e-9:
            return home_rate, away_rate, attack, defense, len(weighted)
    raise ValueError("Opponent-adjusted rates did not converge")


def probabilities(ratings, home, away):
    home_rate, away_rate, attack, defense, _ = ratings
    # A promoted or previously unseen club starts at the competition's mean.
    home_lambda = home_rate * attack.get(home, 1.0) * defense.get(away, 1.0)
    away_lambda = away_rate * attack.get(away, 1.0) * defense.get(home, 1.0)
    result = variant_outputs(home_lambda, away_lambda)
    return [result.home_win, result.draw, result.away_win]
