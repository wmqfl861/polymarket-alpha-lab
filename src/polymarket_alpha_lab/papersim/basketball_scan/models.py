"""Registered basketball scan routines from basketball_models."""
from __future__ import annotations
import math
from . import nba as ratings
from ..basketball_study.models import (
    ET,
    EURO_CODES,
    EURO_LEAGUES,
    EURO_OT_RESULT_DELAY,
    EURO_VERSION,
    NBA_PRIOR_GAMES,
    NBA_RATINGS_VERSION,
    NBA_VERSION,
    _prediction,
    _prediction_values,
    euro_archive,
    euro_parameters,
    nba_ratings_history,
    nba_season,
    nba_snapshot,
)
from .market_data import document_digest, record, stamp, utc_iso
from collections import defaultdict, deque
from datetime import timedelta
from polymarket_alpha_lab.papersim import nba_model
from statistics import fmean


def _nba_forecast(info, official, snapshot, now):
    if official["neutral"] or any(official[f"{side}_code"] not in snapshot["teams"] for side in ("home", "away")):
        return None
    day = stamp(official["kickoff"]).astimezone(ET).date().isoformat()
    prediction = _prediction(snapshot, official["home_code"], official["away_code"], day)
    if prediction is None:
        return None
    values = {"variant_names": list(nba_model.VARIANT_NAMES), "distributions": _prediction_values(prediction),
              "central_probability": prediction.p_home, "expected_total": prediction.exp_total,
              "expected_margin": prediction.exp_margin}
    return model_document(info, official, NBA_VERSION, values, now)


def nba_ratings_forecast(info, official, history, now, daily):
    if not history or official["neutral"]:
        return None
    tip = stamp(official["kickoff"])
    if tip is None or now >= tip:
        return None
    day = tip.astimezone(ET).date()
    cutoff = ratings.cutoff_for(day, now)
    key = day, cutoff
    if key not in daily:
        prior = tuple(ratings.prior_finals(history, day, cutoff))
        daily[key] = (ratings.fit(prior), document_digest([game.evidence() for game in prior]))
    state, source_digest = daily[key]
    prediction = state.forecast(official["home_code"], official["away_code"], day, False,
                                minimum_games=NBA_PRIOR_GAMES)
    if prediction is None:
        return None
    return model_document(info, official, NBA_RATINGS_VERSION, {
        "variant_names": list(ratings.VARIANT_NAMES), "distributions": prediction.distributions(),
        "central_probability": prediction.home_probability(), "expected_total": prediction.total,
        "expected_margin": prediction.margin, "input_cutoff": utc_iso(cutoff), "input_sha256": source_digest,
    }, now)


def model_document(info, official, version, values, now):
    payload = {"model_version": version, "fixture_key": info["id"], "kickoff": info["kickoff"],
               "official_identity": [official[key] for key in ("provider", "id", "home_id", "away_id", "kickoff")],
               "observed_at": utc_iso(now), **values}
    return payload | {"sha256": document_digest(payload)}


def _bbl_history(archive, current):
    """Merge the frozen BBL inputs with official rows by team, date and score."""
    history = {(row["schedule_date"], row["home_code"], row["away_code"]): row for row in archive}
    conflicts = set()
    for row in current:
        if row["state"] != "final":
            continue
        day = stamp(row["kickoff"]).date().isoformat()
        key = (row.get("schedule_date", day), row["home_code"], row["away_code"])
        prior = history.get(key)
        if prior is not None and (prior["home_score"], prior["away_score"]) != (row["home_score"], row["away_score"]):
            conflicts.add(key)
        history[key] = row
    return [row for key, row in history.items() if key not in conflicts], bool(conflicts)


def _logistic(x):
    return 1.0 / (1.0 + math.exp(-max(-36.0, min(36.0, x))))


def _euro_forecast(info, official, history, now):
    league = EURO_LEAGUES[info["league"]]
    configs, _, scales = euro_parameters()
    spec = configs[league]
    kickoff = stamp(official["kickoff"])
    cutoff = kickoff.replace(hour=0, minute=0, second=0, microsecond=0)
    # The archived candidate's prediction time is day-open UTC, including the six-hour result delay.
    if cutoff > now:
        cutoff = now.replace(hour=0, minute=0, second=0, microsecond=0)
    config = spec["winner_candidate"]
    states = [defaultdict(float), defaultdict(float)]
    setups = [(20, 65, 0.65, False, 1.0),
              (config["step"], config["home_adv"], config["carry"], config["margin_bonus"], config["scale"])]
    eloscale = math.log(10) / 400
    recent = defaultdict(lambda: deque(maxlen=20))
    league_totals = deque(maxlen=250)
    current_season = None
    history = {row["id"]: row for row in history if row.get("state") == "final"}

    def ready_at(item):
        return stamp(item.get("available_at")) or stamp(item["kickoff"]) + EURO_OT_RESULT_DELAY

    for row in sorted(history.values(), key=lambda item: (ready_at(item), stamp(item["kickoff"]), item["id"])):
        played = stamp(row["kickoff"])
        if ready_at(row) > cutoff or type(row.get("season_year")) is not int:
            continue
        if current_season != row["season_year"]:
            for ratings, (_, _, carry, _, _) in zip(states, setups):
                for key in ratings:
                    ratings[key] *= carry
            recent.clear()
            current_season = row["season_year"]
        home, away = row["home_code"], row["away_code"]
        hs, aws = row["home_score"], row["away_score"]
        for ratings, (step, hca, _, bonus, _) in zip(states, setups):
            probability = _logistic((ratings[home] - ratings[away] + hca * (not row["neutral"])) * eloscale)
            delta = step * (int(hs > aws) - probability) * (math.log(abs(hs - aws) + 1) / 2.5 if bonus else 1)
            ratings[home] += delta
            ratings[away] -= delta
        recent[home].append((hs, aws, played.date()))
        recent[away].append((aws, hs, played.date()))
        league_totals.append(hs + aws)
    home, away = official["home_code"], official["away_code"]
    if not league_totals or current_season != official["season_year"] or min(len(recent[home]), len(recent[away])) < 3:
        return None
    elo = [ratings[home] - ratings[away] + hca * (not official["neutral"])
           for ratings, (_, hca, _, _, _) in zip(states, setups)]
    moneyline = [_logistic(value * eloscale * settings[-1]) for value, settings in zip(elo, setups)]
    mean_total = fmean(league_totals)
    short_mean = fmean(list(league_totals)[-50:])

    def inputs(window):
        out = []
        for side in (home, away):
            entries = list(recent[side])[-window:]
            attack, defence = [sum(entry[index] - mean_total / 2 for entry in entries) / (len(entries) + 4)
                               for index in (0, 1)]
            rest = min(14, (cutoff.date() - entries[-1][2]).days)
            out.extend((attack, defence, rest))
        return out

    tc, mc = spec["total_candidate"], spec["margin_candidate"]
    ha, hd, hr, aa, ad, ar = inputs(tc["window"])
    total_features = [short_mean - mean_total, ha + aa, hd + ad, min(hr, ar), abs(ha - aa), abs(hd - ad)]
    ha, hd, hr, aa, ad, ar = inputs(mc["window"])
    margin_features = [ha - aa, ad - hd, hr - ar, int(not official["neutral"]), elo[1] / 100]
    candidate_total = mean_total + tc["intercept"] + sum(a * b for a, b in zip(total_features, tc["coefficients"]))
    candidate_margin = mc["intercept"] + sum(a * b for a, b in zip(margin_features, mc["coefficients"]))
    b_margin_sigma, c_margin_sigma, b_total_sigma, c_total_sigma = scales[league]
    values = {"variant_names": ["baseline", "registered-candidate"], "moneyline": moneyline,
              "expected_total": candidate_total, "expected_margin": candidate_margin,
              "training_cutoff": utc_iso(cutoff), "distributions": [
                  [elo[0] * 0.045, b_margin_sigma, mean_total, b_total_sigma],
                  [candidate_margin, c_margin_sigma, candidate_total, c_total_sigma],
              ]}
    return model_document(info, official, EURO_VERSION, values, now)


def forecast(info, official, cache, now, snapshot=None):
    if info["league"] == "nba":
        return _nba_forecast(info, official, snapshot, now) if snapshot is not None else None
    league = info["league"]
    if league in {*EURO_CODES, "bkvtb", "bkbbl"}:
        archived = euro_archive(league)
        board = record(record(cache.get("boards")).get(league))
        retained = record(record(cache.get("europe_finals")).get(league))
        current = list((retained | {item["id"]: item for item in board.get("fixtures", [])}).values())
        if league == "bkbbl":
            training = record(cache.get("bbl_training"))
            loaded = stamp(training.get("observed_at"))
            if (training.get("complete") is not True or training.get("season_year") != official["season_year"]
                    or loaded is None or not timedelta(0) <= now - loaded <= timedelta(hours=2)):
                return None
            history, conflict = _bbl_history(archived, training.get("fixtures", []) + current)
            if conflict:
                return None
        else:
            history = archived + current
        return _euro_forecast(info, official, history, now)
    return None
