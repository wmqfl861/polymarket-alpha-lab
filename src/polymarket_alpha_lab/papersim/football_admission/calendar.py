"""Registered competition descriptors and public calendar and fixture identifiers."""
from dataclasses import dataclass
from datetime import timedelta

from .. import fotmob


@dataclass(frozen=True)
class Competition:
    model_league: str
    fotmob_id: int
    rounds: int
    matches_per_season: int


COMPETITIONS = {
    "epl": Competition("EPL", 47, 38, 380), "lal": Competition("La_liga", 87, 38, 380),
    "sea": Competition("Serie_A", 55, 38, 380), "bun": Competition("Bundesliga", 54, 34, 306),
    "fl1": Competition("Ligue_1", 53, 34, 306), "elc": Competition("Championship", 48, 46, 552),
    "ere": Competition("Eredivisie", 57, 34, 306),
}


MODEL_AGE = timedelta(minutes=25)


def _calendar_url(competition, season):
    return f"https://{fotmob.HOST}/api/data/leagues?id={competition.fotmob_id}&season={season}%2F{season + 1}"


def details_url(match_id):
    return f"https://{fotmob.HOST}/api/data/matchDetails?matchId={match_id}"
