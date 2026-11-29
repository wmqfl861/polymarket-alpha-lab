"""Football evidence collection from the registered football_model source."""
from __future__ import annotations

from ..football_admission.calendar import COMPETITIONS, MODEL_AGE, details_url
from .public_data import numeric_id, record
import re


_SCORE = re.compile(r"(\d{1,2})\s*[-:–]\s*(\d{1,2})")


def _season(kickoff):
    return kickoff.year if kickoff.month >= 7 else kickoff.year - 1


def _score(value):
    matched = _SCORE.fullmatch(value) if isinstance(value, str) else None
    return tuple(map(int, matched.groups())) if matched else None


def _prematch_identity(payload):
    general = record(payload.get("general"))
    status = record(record(payload.get("header")).get("status"))
    return general, status, (
        numeric_id(general.get("matchId")),
        numeric_id(general.get("parentLeagueId")) or numeric_id(general.get("leagueId")),
        numeric_id(record(general.get("homeTeam")).get("id")),
        numeric_id(record(general.get("awayTeam")).get("id")),
    )
