"""Football evidence collection from the registered football_research source."""
from __future__ import annotations

from ..football_admission.registry import (
    ARCHIVE_ZONE, BASELINE, BASELINE_VERSION, COMPETITIONS, MARKETS, Match, Model, _ARCHIVE_HASHES,
    _archive, _cache, _market_key, _registered_league_models, _registered_model, _team,
)
from .public_data import document_digest, numeric_id, record, stamp, utc_iso
from collections import defaultdict
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from functools import cached_property
from polymarket_alpha_lab.papersim import soccer_model
import math


ARCHIVE_END = date(2026, 11, 19)
LABELS = {"1x2": ("home", "draw", "away")} | {market: ("over", "under") for market in MARKETS[1:]}
CALENDAR_AGE = timedelta(minutes=10)
FORECAST_AGE = timedelta(minutes=25)
DAY = timedelta(days=1)
HALF_LIVES = (120, 300, 600)


class Ratings:
    """The archived score-only team rates. Each call advances to an archive day."""

    def __init__(self, history, half_life, origin):
        self.history = iter(history)
        self.next = next(self.history, None)
        self.origin = origin
        self.half_life = half_life
        self.teams = defaultdict(lambda: [0.0, 0.0, 0.0, 0.0])
        self.home_goals = self.away_goals = self.games = 0.0

    def advance(self, day):
        cutoff = day - DAY
        while self.next is not None and self.next.day < cutoff:
            game = self.next
            weight = math.exp2((game.day - self.origin).days / self.half_life)
            home, away = self.teams[game.home], self.teams[game.away]
            home[0] += weight * game.hg
            home[1] += weight * game.ag
            home[2] += weight
            away[0] += weight * game.ag
            away[1] += weight * game.hg
            away[3] += weight
            self.home_goals += weight * game.hg
            self.away_goals += weight * game.ag
            self.games += weight
            self.next = next(self.history, None)
        self.decay = math.exp2(-(day - self.origin).days / self.half_life)
        weight = self.games * self.decay
        self.base_home = (self.home_goals * self.decay + 12 * 1.4) / (weight + 12)
        self.base_away = (self.away_goals * self.decay + 12 * 1.1) / (weight + 12)

    def state(self, home, away):
        return (self.base_home, self.base_away,
                tuple(value * self.decay for value in self.teams[home]),
                tuple(value * self.decay for value in self.teams[away]))


def _rates(state, spec):
    home, away, home_stats, away_stats = state
    prior = spec.team_prior * (home + away) / 2

    def strength(stats):
        goals, conceded, home_games, away_games = stats
        attack = (goals + prior) / (home_games * home + away_games * away + prior)
        defense = (conceded + prior) / (home_games * away + away_games * home + prior)
        return attack, defense

    home_attack, home_defense = strength(home_stats)
    away_attack, away_defense = strength(away_stats)
    rates = (home * (home_attack * away_defense) ** spec.team_power * spec.pace,
             away * (away_attack * home_defense) ** spec.team_power * spec.pace)
    return tuple(min(4.5, max(0.15, rate)) for rate in rates)


def _poisson(rate, limit):
    values = [math.exp(-rate)]
    for n in range(1, limit + 1):
        values.append(values[-1] * rate / n)
    return values


def _probabilities(home, away, rho, market):
    # Same analytic Dixon–Coles probabilities as the archived scorer.
    delta = rho * home * away * math.exp(-home - away)
    if market == "1x2":
        win = draw = below = 0.0
        for p_home, p_away in zip(_poisson(home, 24), _poisson(away, 24), strict=True):
            win += p_home * below
            draw += p_home * p_away
            below += p_away
        win += delta
        draw -= 2 * delta
        return win, draw, 1.0 - win - draw
    under = sum(_poisson(home + away, int(float(market[2:]))))
    if market == "ou1.5":
        under += delta
    return 1.0 - under, under


def _training_records(matches):
    return [[game.id, game.day.isoformat(), game.home, game.away, game.hg, game.ag] for game in matches]


def _season(league, day):
    if COMPETITIONS[league].group_only:
        year = day.year if day.month >= 7 else day.year - 1
        return f"{year}/{year + 1}"
    return str(day.year)


def _provider_records(league, research, as_of):
    dates, conflicted = {}, set()
    used = []
    prefix = league + ":"
    for key, season in sorted(record(research.get("seasons")).items()):
        source_at = stamp(season.get("calendar_at"))
        if not key.startswith(prefix) or source_at is None or source_at > as_of:
            continue
        used.append((season.get("source"), season.get("sha256")))
        for match_id, timestamp, home, away, hg, ag in season.get("results", ()):
            kick = stamp(timestamp)
            if kick is not None and kick < source_at:
                game = Match("fotmob:" + match_id, kick.astimezone(ARCHIVE_ZONE).date(), home, away, hg, ag)
                identity = (kick, game)
                if match_id in dates and dates[match_id] != identity:
                    conflicted.add(match_id)
                dates[match_id] = identity
    return tuple(game for match_id, (_, game) in dates.items() if match_id not in conflicted), tuple(used)


def _history(league, research, as_of):
    archive = _archive().matches[league]
    provider, used = _provider_records(league, research, as_of)
    cutoff = as_of.astimezone(ARCHIVE_ZONE).date() - DAY
    games = tuple(sorted((game for game in archive + provider if game.day < cutoff),
                         key=lambda game: (game.day, game.id)))
    return games, used


@dataclass(frozen=True)
class ResearchForecast:
    fixture: dict
    model: Model
    model_observed_at: datetime
    evidence: dict
    baseline_version: str = BASELINE_VERSION

    def __getitem__(self, key):
        return getattr(self, key)

    def get(self, key, default=None):
        return getattr(self, key, default)

    @property
    def model_version(self):
        return self.model.version

    @property
    def model_evidence(self):
        return self.evidence

    def _quote(self, market, selection, baseline):
        name = _market_key(market.kind, market.line)
        if name is None or getattr(market, "team_side", None) is not None:
            return None
        side = selection.side
        direction = side.removesuffix("_no")
        labels = LABELS[name]
        if direction not in labels or (name != "1x2" and side != direction):
            return None
        index = labels.index(direction)
        if baseline:
            values = (_probabilities(*self.evidence["baseline_rates"], BASELINE.rho, name)[index],)
        else:
            specs = self.model.parameters[name]
            values = tuple(_probabilities(*pair, spec.rho, name)[index]
                           for pair, spec in zip(self.evidence["variant_rates"][name], specs, strict=True))
        if side != direction:
            values = tuple(1.0 - value for value in values)
        return {"model_median": soccer_model.median(values), "qs_variants": values}

    def market_quote(self, market, selection):
        return self._quote(market, selection, baseline=False)

    def baseline_quote(self, market, selection):
        return self._quote(market, selection, baseline=True)

    @cached_property
    def projection(self):
        rates = self.evidence["variant_rates"]["ou2.5"]
        specs = self.model.parameters["ou2.5"]
        outputs = tuple(soccer_model.variant_outputs(*pair, rho=spec.rho, max_goals=24)
                        for pair, spec in zip(rates, specs, strict=True))
        means = tuple(soccer_model.median([pair[side] for pair in rates]) for side in (0, 1))
        meta = {"over_2_5_hits": self.evidence["over_2_5_hits"], "sha256": self.evidence["sha256"],
                "observed_at": utc_iso(self.model_observed_at), "model_version": self.model_version}
        return meta, outputs, means


def _verify_forecast(fixture, now, saved, model, registered_at=None):
    league = fixture.get("league")
    observed = stamp(saved.get("observed_at"))
    kickoff = stamp(fixture.get("kickoff"))
    identity = [fixture.get("fixture_id"), fixture.get("fotmob_home_id"), fixture.get("fotmob_away_id")]
    names = [_team(league, fixture.get(side)) for side in ("home", "away")]
    content = {key: value for key, value in saved.items() if key not in {"sha256", "challengers"}}
    if (observed is None or kickoff is None or not observed <= now < kickoff or now - observed > FORECAST_AGE
            or (registered_at is not None and registered_at > observed)
            or saved.get("version") != model.version or saved.get("identity") != identity
            or saved.get("gamma_teams") != names or fixture.get("state") != "scheduled"
            or saved.get("kickoff") != fixture.get("kickoff") or saved.get("gamma_id") != fixture.get("id")
            or not all(numeric_id(item) for item in identity)
            or fixture.get("fotmob_league_id") != str(COMPETITIONS[league].fotmob_id)
            or saved.get("sha256") != document_digest(content)):
        return None
    rates = record(saved.get("variant_rates"))
    if any(not isinstance(rates.get(market), list) or len(rates[market]) != 10 for market in MARKETS):
        return None
    pairs = [pair for market in MARKETS for pair in rates[market]]
    hits = saved.get("over_2_5_hits")
    if ((hits is not None and (type(hits) is not int or not 0 <= hits <= 10))
            or not all(isinstance(pair, list) and len(pair) == 2 and
                       all(type(rate) in {int, float} and 0.15 <= rate <= 4.5 for rate in pair)
                       for pair in [*pairs, saved.get("baseline_rates")])):
        return None
    return ResearchForecast(fixture, model, observed, content | {"sha256": saved["sha256"]})


def from_fixture(fixture, now, *, version=None):
    """Load an observed forecast for the requested immutable version."""
    league = fixture.get("league")
    saved = record(fixture.get("research"))
    if league not in COMPETITIONS or not saved or now.utcoffset() is None:
        return None
    reference = _archive().models[league]
    if version is None or version == reference.version:
        return _verify_forecast(fixture, now, saved, reference)
    challenger = record(record(saved.get("challengers")).get(version))
    registered = _registered_model(league, version, challenger, now)
    if registered is None:
        return None
    model, registration = registered
    return _verify_forecast(fixture, now, challenger, model, registration)


def _forecasts(fixture, as_of, research):
    league = fixture.get("league")
    kickoff = stamp(fixture.get("kickoff"))
    if (league not in COMPETITIONS or kickoff is None or as_of >= kickoff
            or fixture.get("state") != "scheduled" or as_of.astimezone(ARCHIVE_ZONE).date() < ARCHIVE_END):
        return ()
    day = kickoff.astimezone(ARCHIVE_ZONE).date()
    calendar = record(research.get("seasons", {}).get(league + ":" + _season(league, day)))
    observed = stamp(calendar.get("calendar_at"))
    if observed is None or not timedelta(0) <= as_of - observed <= CALENDAR_AGE:
        return ()
    names = [{_team(league, fixture.get(side)), _team(league, fixture.get(side + "_alias"))} - {""}
             for side in ("home", "away")]
    eligible = [row for row in calendar["matches"] if len(row) == 6 and stamp(row[1]) == kickoff
                and row[4] in names[0] and row[5] in names[1]]
    if len(eligible) != 1:
        return ()
    match_id, _, home_id, away_id, home, away = eligible[0]
    games, sources = _history(league, research, as_of)
    if not games or not {home, away} <= {team for game in games for team in (game.home, game.away)}:
        return ()
    states = {}
    for half in HALF_LIVES:
        rating = Ratings(games, half, games[0].day)
        rating.advance(day)
        states[half] = rating.state(home, away)
    season = _season(league, day)
    current_season = [game for game in games if _season(league, game.day) == season]
    form = [[game for game in current_season if team in (game.home, game.away)][-5:] for team in (home, away)]
    over_hits = None
    if all(len(team_form) == 5 for team_form in form):
        over_hits = sum(game.hg + game.ag > 2.5 for team_form in form for game in team_form)
    common = {"baseline_version": BASELINE_VERSION, "observed_at": utc_iso(as_of), "gamma_id": fixture["id"],
             "gamma_teams": [_team(league, fixture.get(side)) for side in ("home", "away")],
             "identity": [match_id, home_id, away_id], "kickoff": fixture["kickoff"],
             "calendar_observed_at": utc_iso(observed), "calendar_source": calendar["source"],
             "calendar_sha256": calendar["sha256"], "history_sources": [list(source) for source in sources],
             "archive_history_sha256": _ARCHIVE_HASHES["frozen-inputs/fixtures.jsonl.gz"],
             "history_sha256": document_digest(_training_records(games)), "history_count": len(games),
             "last_result_day": games[-1].day.isoformat(),
             "baseline_rates": list(_rates(states[BASELINE.half_life], BASELINE)),
             "over_2_5_hits": over_hits}

    def evidence(model, registration=None):
        rates = {market: [list(_rates(states[spec.half_life], spec)) for spec in variants]
                 for market, variants in model.parameters.items()}
        saved = common | {"version": model.version, "fit_window_end": model.holdout_start.isoformat(),
                          "variant_rates": rates}
        if registration is not None:
            saved |= {"spec": model.spec, "registered_at": utc_iso(registration)}
        return saved | {"sha256": document_digest(saved)}

    reference = _archive().models[league]
    registered = _registered_league_models(league, research, as_of)
    forecasts = [(reference, evidence(reference))]
    forecasts.extend((model, evidence(model, registration)) for model, registration in registered
                     if model.version != reference.version)
    saved = forecasts[0][1] | {"challengers": {model.version: item for model, item in forecasts[1:]}}
    enriched = fixture | {"fixture_id": match_id, "fotmob_league_id": str(COMPETITIONS[league].fotmob_id),
                          "fotmob_home_id": home_id, "fotmob_away_id": away_id, "research": saved, "watch": True,
                          "reason": "有可核对的赛果与赛前预测"}
    return tuple(ResearchForecast(enriched, model, as_of, item) for model, item in forecasts)


def available_forecasts(fixture, now, source_cache=None):
    """Return all versions with verified schedules and an observed registration."""
    if now.utcoffset() is None or fixture.get("league") not in COMPETITIONS:
        return ()
    reference = from_fixture(fixture, now)
    forecasts = [reference] if reference is not None else []
    for version in record(record(fixture.get("research")).get("challengers")):
        if (result := from_fixture(fixture, now, version=version)) is not None:
            forecasts.append(result)
    if source_cache:
        _, research = _cache(source_cache)
        registered = {model.version for model, _ in _registered_league_models(fixture["league"], research, now)}
        if not forecasts or registered - {result.model_version for result in forecasts}:
            return _forecasts(fixture, now, research) or tuple(forecasts)
    return tuple(forecasts)
