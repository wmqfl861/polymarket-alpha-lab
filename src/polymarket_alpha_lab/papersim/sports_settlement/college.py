"""Registered college basketball forward model helpers."""
from __future__ import annotations
import math
from . import public_data as feed
from collections import defaultdict
from datetime import date
from statistics import fmean
from zoneinfo import ZoneInfo


VERSION = "ncaa-elo-margin-v1-20261123"


KEY = "basketball/college/" + VERSION


ET = ZoneInfo("America/New_York")


LEAGUES = {"cbb": ("mens", "mbb", 2), "cwbb": ("womens", "wbb", 4)}


SEASON = 2027


SEED_THROUGH = date(2026, 11, 20)


RATING_HOME, RATING_K, SEASON_CARRY = 55.0, 28.0, .65


MIN_GAMES = 5


def season_day(kickoff):
    return kickoff.astimezone(ET).date()


def _whole(value):
    n = feed.number(value)
    return int(n) if n is not None and n.is_integer() and n >= 0 else None


def probability(ratings, home, away, neutral):
    home_rating = ratings.get(home, (0.0, 0))[0]
    away_rating = ratings.get(away, (0.0, 0))[0]
    diff = home_rating - away_rating + (0 if neutral else RATING_HOME)
    return 1 / (1 + 10 ** (-diff / 400))


def update_day(ratings, games):
    # Every game on the slate uses the same start-of-day ratings.
    deltas, counts = defaultdict(float), defaultdict(int)
    for _, home, away, neutral, a, b in games:
        p = probability(ratings, home, away, neutral)
        magnitude = min(2, max(1, math.log1p(abs(a - b)) / 2.3))
        change = RATING_K * magnitude * ((a > b) - p)
        deltas[home] += change
        deltas[away] -= change
        counts[home] += 1
        counts[away] += 1
    for team, change in deltas.items():
        old, n = ratings.get(team, (0.0, 0))
        ratings[team] = [old + change, n + counts[team]]


def eligible(ratings, home, away):
    return all(ratings.get(team, (0, 0))[1] >= MIN_GAMES for team in (home, away))


def _metrics(rows):
    n = len(rows)
    if not n:
        return {"games": 0}
    return {"games": n, "brier": fmean((p - y) ** 2 for p, y in rows),
            "log_loss": fmean(-math.log(p if y else 1 - p) for p, y in rows),
            "accuracy": fmean((p > .5) == y if p != .5 else .5 for p, y in rows)}
