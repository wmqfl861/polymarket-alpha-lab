"""Football scan and queue from the registered basketball_feed source."""
from __future__ import annotations

from ..basketball_study import bbl
from ..basketball_study.research import ESPN, EUROLEAGUE
from .public_data import document_digest, numeric_id, record, stamp
from datetime import timedelta
from urllib.parse import urlencode
import re


MANAGED_EURO_TOTALS = frozenset({"bkbbl", "bkeurocup"})


def _eurocup_game_url(official):
    identity = official.get("id")
    match = re.fullmatch(r"U(\d{4})_([1-9]\d{0,3})", identity) if isinstance(identity, str) else None
    if match and official.get("provider") == "euroleague" and int(match[1]) == official.get("season_year"):
        return f"{EUROLEAGUE}/U/seasons/U{match[1]}/games/{match[2]}"
    return None


def _news_source(info, official):
    league, provider, key = info.get("league"), official.get("provider"), official.get("id")
    if league == "nba" and provider == "espn:nba" and numeric_id(key):
        return ESPN + "/nba/summary?" + urlencode({"event": key})
    if league == "bkbbl" and provider == bbl.PROVIDER and numeric_id(key):
        return f"{bbl.ORIGIN}/spiele/{key}"
    if league == "bkeurocup" and (url := _eurocup_game_url(official)):
        return url + "/stats"
    return None


def _valid_registered_players(value, teams):
    if not isinstance(value, dict) or len(set(teams)) != 2 or set(value) != set(teams):
        return False
    for group in value.values():
        available, starters = record(group).get("available"), record(group).get("starters")
        if not isinstance(available, list) or not isinstance(starters, list) or not 5 <= len(available) <= 20 or len(starters) not in {0, 5}:
            return False
        if not all(isinstance(code, str) and re.fullmatch(r"[A-Z0-9]{1,20}", code) for code in available + starters):
            return False
        if len(set(available)) != len(available) or len(set(starters)) != len(starters) or not set(starters) <= set(available):
            return False
    return True


def validate_news_baseline(info, value):
    """Validate signed, occurrence-specific official basketball availability evidence."""
    context = record(value)
    official = record(info.get("basketball_official"))
    kickoff = stamp(info.get("kickoff"))
    observed = stamp(context.get("observed_at"))
    source = _news_source(info, official)
    if (kickoff is None or observed is None or not kickoff - timedelta(hours=8) <= observed < kickoff
            or not source or context.get("provider") != official.get("provider") or context.get("source") != source
            or context.get("source_fixture_id") != official.get("id")
            or context.get("fixture_key") != info.get("id") or context.get("kickoff") != info.get("kickoff")
            or context.get("team_ids") != [official.get("home_id"), official.get("away_id")]):
        return None
    if info.get("league") in MANAGED_EURO_TOTALS:
        if not _valid_registered_players(context.get("registered_players"), context["team_ids"]):
            return None
    else:
        reports = context.get("reports")
        if not isinstance(reports, list) or len(reports) > 80:
            return None
        seen = set()
        for row in reports:
            if (not isinstance(row, list) or len(row) != 4 or row[0] not in context["team_ids"] or numeric_id(row[1]) is None
                    or not isinstance(row[2], str) or not row[2] or len(row[2]) > 48
                    or stamp(row[3]) is None or stamp(row[3]) > observed or (row[0], row[1]) in seen):
                return None
            seen.add((row[0], row[1]))
    try:
        signed = {key: item for key, item in context.items() if key != "sha256"}
        if context.get("sha256") != document_digest(signed):
            return None
    except (TypeError, ValueError):
        return None
    return context
