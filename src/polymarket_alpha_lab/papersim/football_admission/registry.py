"""Read the registered score-model versions and frozen historical evidence for admission."""
from __future__ import annotations

from collections import defaultdict
from dataclasses import asdict, dataclass
from datetime import date, timedelta, timezone
from functools import cached_property, lru_cache
from hashlib import sha256
from pathlib import Path
import csv
import gzip
import io
import json

from .inputs import document_digest, record, stamp, team_key


ARCHIVE = (Path(__file__).resolve().parents[4] / "docs" / "paper-sim"
           / "research" / "league-admission-20261119" / "new-soccer")


ARCHIVE_ZONE = timezone(timedelta(hours=1))


HOLDOUT = date(2026, 1, 1)


LINES = (1.5, 2.5, 3.5, 4.5, 5.5)


MARKETS = ("1x2", *(f"ou{line:.1f}" for line in LINES))


BASELINE_VERSION = "football-20261119-score-baseline-v1"


MODEL_REVISION = "football-score-grid-v1"


SOURCE_VERSION = 1


@dataclass(frozen=True)
class Competition:
    archive_code: str
    fotmob_id: int
    country: str
    tuning_start: date
    group_only: bool = False


COMPETITIONS = {
    "bra": Competition("bra", 268, "BRA", date(2024, 1, 1)),
    "uru1": Competition("uru", 161, "URU", date(2025, 1, 1)),
    "uzb1": Competition("uzb", 540, "UZB", date(2025, 1, 1)),
    "col2": Competition("col", 9125, "COL", date(2025, 1, 1)),
    "aseanc": Competition("asean", 11012, "INT", date(2025, 7, 1), group_only=True),
}


ARCHIVE_CODES = {competition.archive_code: league for league, competition in COMPETITIONS.items()}


_ALIASES = {
    "bra": (
        ("Athletico-PR", "Athletico Paranaense", "Clube Athletico Paranaense", "Athletico PR"),
        ("Atletico-MG", "Atlético Mineiro", "Clube Atlético Mineiro"),
        ("Flamengo RJ", "Flamengo", "CR Flamengo"),
        ("Botafogo RJ", "Botafogo", "Botafogo FR"),
        ("Bragantino", "RB Bragantino", "Red Bull Bragantino"),
        ("Chapecoense-SC", "Chapecoense"),
        ("Vasco", "Vasco da Gama", "CR Vasco da Gama"),
        ("Vitoria", "EC Vitória"),
    ),
    "uru1": (
        ("CA Cerro", "Cerro"), ("Central Esp.", "Central Español"),
        ("Defensor Sp.", "Defensor Sporting", "Defensor Sporting Club"),
        ("Juventud", "Juventud de las Piedras"), ("Liverpool M.", "Liverpool FC", "Liverpool Montevideo"),
        ("Maldonado", "Deportivo Maldonado"), ("Montevideo City", "Montevideo City Torque", "Torque"),
        ("Penarol", "Club Atletico Peñarol", "Atletico Peñarol"), ("Progreso", "Club Atlético Progreso"),
        ("Racing Montevideo", "Racing", "Racing Club de Montevideo"), ("Wanderers", "Montevideo Wanderers"),
    ),
    "uzb1": (
        ("Andijan", "Andijon"), ("Bunyodkor", "Bunyodkor Tashkent"), ("Din. Samarkand", "Dinamo Samarkand"),
        ("Lok. Tashkent", "Lokomotiv Tashkent"), ("OKMK", "AGMK", "OKMK Olmaliq"),
        ("Pakhtakor", "Pakhtakor Tashkent"), ("Qizilqum", "Qizilqum Zarafshon"),
        ("Sogdiana", "Sogdiana Jizzakh"), ("Termez Surkhon", "Surkhon-2011", "Surkhon Termez"),
        ("Xorazm Urganch", "Xorazm"),
    ),
    "col2": (
        ("Atletico F.C.", "Atlético FC"), ("Boca Juniors", "Boca Juniors de Cali"), ("Cartagena", "Real Cartagena"),
        ("Ind. Valle del Cauca", "Independiente Valle del Cauca"),
        ("Inter Palmira", "Internacional FC de Palmira"), ("Quindio", "Deportes Quindío"),
        ("U. Magdalena", "Unión Magdalena"), ("Huila", "Atlético Huila"),
        ("Cucuta", "Cúcuta Deportivo"),
    ),
    "aseanc": (
        ("Bangkok Utd", "Bangkok United"), ("Borneo", "Borneo Samarinda"), ("Buriram", "Buriram United"),
        ("Ho Chi Minh", "Cong An Ho Chí Minh City"), ("Johor DT", "Johor Darul Ta'zim"),
        ("Lion City", "Lion City Sailors FC"), ("Pathum United", "BG Pathum United"),
        ("Shan Utd", "Shan United"), ("Tampines", "Tampines Rovers FC"),
    ),
}


TEAM_ALIASES = {
    league: {team_key(label): team_key(names[0]) for names in groups for label in names}
    for league, groups in _ALIASES.items()
}


_ARCHIVE_HASHES = {
    "frozen_parameters.json": "b50a4985e509016a4a966df40e52003872992aec09f6d180ab19904a1ccc2326",
    "tuning.csv": "6f728d0fe4cf256ed70f518671deb67068e76fbe1aa56c2f4f4950a9e9bbc181",
    "metrics.json": "2497bd95386514f07f9b3590c1ffc5a2d27f842a8d6dbe146b0e5ce14ab1d175",
    "frozen-inputs/fixtures.jsonl.gz": "977ef86ed89203aaa34efd85a17965627ccd20d3487682a91fa98c629229dceb",
    "frozen-inputs/prices.jsonl.gz": "360443773c681c7d791c79a8dbd4cc878aec85ef224e63819a82eb9073aca4a0",
}


@dataclass(frozen=True)
class Parameters:
    half_life: int
    team_prior: int
    team_power: float
    rho: float
    pace: float

    @classmethod
    def from_row(cls, row):
        return cls(int(row["half_life"]), int(row["team_prior"]), float(row["team_power"]),
                   float(row["rho"]), float(row["pace"]))


BASELINE = Parameters(300, 14, 0.75, -0.08, 1.0)


@dataclass(frozen=True)
class Match:
    id: str
    day: date
    home: str
    away: str
    hg: int
    ag: int


@dataclass(frozen=True)
class Model:
    league: str
    holdout_start: date
    inputs_sha256: str
    parameters: dict[str, tuple[Parameters, ...]]

    @cached_property
    def spec(self):
        return {"revision": MODEL_REVISION, "league": self.league, "scope": list(MARKETS),
                "stage": "group" if COMPETITIONS[self.league].group_only else "league",
                "holdout_start": self.holdout_start.isoformat(), "training_sha256": self.inputs_sha256,
                "variant_parameters": {key: [asdict(item) for item in values]
                                       for key, values in self.parameters.items()},
                "baseline_version": BASELINE_VERSION, "baseline_parameters": asdict(BASELINE),
                "team_aliases": TEAM_ALIASES[self.league],
                "forecast_protocol": {"archive_utc_offset": "+01:00", "results_delay_days": 2,
                                      "home_prior": 1.4, "away_prior": 1.1, "league_prior_games": 12}}

    @cached_property
    def version(self):
        return f"{MODEL_REVISION}-{self.league}-{document_digest(self.spec)}"


def _team(league, label):
    name = team_key(label)
    return TEAM_ALIASES[league].get(name, name)


def _market_key(kind, line):
    if kind == "match_winner" and line is None:
        return "1x2"
    if kind == "total" and line in LINES:
        return f"ou{float(line):.1f}"
    return None


def registered_scopes():
    """Yield the original competition and exact regulation market scopes."""
    for league in COMPETITIONS:
        yield league, "match_winner", None, None
        for line in LINES:
            yield league, "total", line, None


def _verified_file(path):
    raw = (ARCHIVE / path).read_bytes()
    if sha256(raw).hexdigest() != _ARCHIVE_HASHES[path]:
        raise ValueError(f"research archive changed: {path}")
    return raw


def _json_lines(path):
    with gzip.GzipFile(fileobj=io.BytesIO(_verified_file(path))) as archive:
        return [json.loads(line) for line in archive]


def _unique_variants(parameters, market):
    variants = {}
    for spec in parameters:
        key = (spec.half_life, spec.team_prior if spec.team_power else 0, spec.team_power,
               spec.rho if market in {"1x2", "ou1.5"} else 0.0, spec.pace)
        variants.setdefault(key, spec)
        if len(variants) == 10:
            return tuple(variants.values())
    raise ValueError("fewer than ten distinct research variants")


@dataclass(frozen=True)
class Archive:
    matches: dict
    models: dict
    prices: dict
    metrics: dict


@lru_cache(maxsize=1)
def _archive():
    frozen = json.loads(_verified_file("frozen_parameters.json"))
    rows_by_league = defaultdict(list)
    for row in _json_lines("frozen-inputs/fixtures.jsonl.gz"):
        league = ARCHIVE_CODES[row["league"]]
        game = Match(row["id"], date.fromisoformat(row["day"]), _team(league, row["home"]),
                     _team(league, row["away"]), row["hg"], row["ag"])
        rows_by_league[league].append(game)
    matches = {league: tuple(sorted(items, key=lambda game: (game.day, game.id)))
               for league, items in rows_by_league.items()}
    if any(len(games) != len({game.id for game in games}) for games in matches.values()):
        raise ValueError("duplicate archived match")
    rankings = defaultdict(list)
    for row in csv.DictReader(io.StringIO(_verified_file("tuning.csv").decode())):
        rankings[ARCHIVE_CODES[row["league"]], row["market"]].append(Parameters.from_row(row))
    models = {}
    for league, competition in COMPETITIONS.items():
        settings = frozen[competition.archive_code]
        official = {market: Parameters.from_row(info["parameters"])
                    for market, info in settings["models"].items()}
        variants = {}
        for market in MARKETS:
            tuned = "1x2" if market == "1x2" else "ou2.5"
            ranking = (official[tuned], *rankings[league, tuned])
            variants[market] = _unique_variants(ranking, market)
        identity = document_digest({"archive": _ARCHIVE_HASHES, "history": settings["history_hash"]})
        models[league] = Model(league, HOLDOUT, identity, variants)
    prices = {(ARCHIVE_CODES[row["league"]], row["id"]): row
              for row in _json_lines("frozen-inputs/prices.jsonl.gz")}
    metrics = {(ARCHIVE_CODES[row["league"]], row["market"], row["cohort"]): row
               for row in json.loads(_verified_file("metrics.json"))}
    return Archive(matches, models, prices, metrics)


def model_version(league):
    return _archive().models[league].version if league in COMPETITIONS else None


def historical_evidence(league, kind, line):
    """Read the archived finalist's original matched bookmaker score."""
    market = _market_key(kind, line)
    if league not in COMPETITIONS or market is None:
        return None
    archive = _archive()
    result = archive.metrics.get((league, market, "matched"))
    if result is None:
        return None
    return {"league": league, "market": market, "original_finalist": dict(result),
            "archive_metrics_sha256": _ARCHIVE_HASHES["metrics.json"],
            "market_basis": "BetExplorer timestamped regulation bookmaker consensus, 0–24 h before kickoff",
            "forecast_basis": "archived single finalist, before registering the ten-variant version"}


def _cache(source_cache):
    current = record(record(source_cache).get("research"))
    seasons = record(current.get("seasons")) if current.get("version") == SOURCE_VERSION else {}
    # The persisted cache is shared with established model providers.
    return dict(record(source_cache)), dict(current, version=SOURCE_VERSION, seasons=dict(seasons))


def _registered_model(league, version, data, as_of):
    registration = stamp(data.get("registered_at"))
    spec = record(data.get("spec"))
    try:
        split = date.fromisoformat(spec["holdout_start"])
    except (ValueError, TypeError, KeyError):
        return None
    if (registration is None or not split <= registration.astimezone(ARCHIVE_ZONE).date()
            or registration > as_of):
        return None
    model = _restore_model(league, spec, split)
    return (model, registration) if model and model.version == version else None


def _registered_league_models(league, research, as_of):
    registry = record(research.get("model_registry"))
    valid = []
    for version, definition in registry.items():
        data = record(definition)
        if record(data.get("spec")).get("league") != league:
            continue
        registered = _registered_model(league, version, data, as_of)
        if registered:
            valid.append(registered)
    return sorted(valid, key=lambda registered: (registered[1], registered[0].version), reverse=True)


def _restore_model(league, saved, split):
    spec = record(saved)
    if (spec.get("league") != league or spec.get("holdout_start") != split.isoformat()
            or spec.get("revision") != MODEL_REVISION):
        return None
    settings = record(spec.get("variant_parameters"))
    try:
        variants = {market: _unique_variants(map(Parameters.from_row, settings[market]), market)
                    for market in MARKETS}
        model = Model(league, split, spec["training_sha256"], variants)
    except (ValueError, TypeError, KeyError):
        return None
    return model if model.spec == spec else None
