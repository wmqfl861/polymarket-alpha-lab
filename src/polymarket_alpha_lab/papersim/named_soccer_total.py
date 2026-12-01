"""Bind Gamma's named Over/Under full-match proposition to its two quoted tokens."""

from dataclasses import dataclass
from datetime import datetime
import re

from .adapters import polymarket as pm
from .football_admission.inputs import team_key


@dataclass(frozen=True)
class NamedTotal:
    home: str
    away: str
    line: str
    over: str
    under: str

    def matches_teams(self, home, away):
        return (team_key(self.home), team_key(self.away)) == (team_key(home), team_key(away))


def bind(event, raw):
    """Only the supported regulation/abandonment terms identify YES=Over and NO=Under."""
    if not isinstance(event, dict) or not isinstance(raw, dict) or raw.get("sportsMarketType") != "totals":
        return None
    line = str(raw.get("line"))
    if not re.fullmatch(r"(?:0|[1-9][0-9]?)\.5", line) or float(line) > 19.5:
        return None
    teams = event.get("teams")
    if not isinstance(teams, list):
        return None
    sides = {}
    for team in teams:
        if not isinstance(team, dict) or team.get("ordering") not in ("home", "away"):
            continue
        order, name = team["ordering"], team.get("name")
        if order in sides or not isinstance(name, str) or not team_key(name):
            return None
        sides[order] = name
    if sides.keys() != {"home", "away"} or team_key(sides["home"]) == team_key(sides["away"]):
        return None
    home, away = sides["home"], sides["away"]
    fixture = f"{home} vs. {away}"
    title, event_slug = event.get("title"), event.get("slug")
    if not isinstance(title, str) or not isinstance(event_slug, str):
        return None
    base = event_slug.removesuffix("-more-markets")
    if (title.removesuffix(" - More Markets") != fixture or raw.get("question") != f"{fixture}: O/U {line}"
            or raw.get("groupItemTitle") != f"O/U {line}"
            or raw.get("slug") != f"{base}-total-{line.replace('.', 'pt')}"):
        return None
    try:
        kickoff = datetime.fromisoformat(event["startTime"])
        if kickoff.utcoffset() is None or datetime.fromisoformat(raw["gameStartTime"]) != kickoff:
            return None
        labels = pm._maybe_json_list(raw.get("outcomes"))
        tokens = pm._maybe_json_list(raw.get("clobTokenIds"))
    except (ValueError, TypeError, KeyError):
        return None
    if (labels not in (["Over", "Under"], ["Under", "Over"]) or not isinstance(tokens, list)
            or len(tokens) != 2 or not all(isinstance(t, str) and re.fullmatch(r"[1-9][0-9]{0,77}", t) for t in tokens)
            or tokens[0] == tokens[1]):
        return None
    text = raw.get("description")
    threshold = int(float(line) + 0.5)
    if not isinstance(text, str):
        return None
    paragraphs = [" ".join(part.split()) for part in text.split("\n\n")]
    if (f'This market will resolve to "Over" if {home} and {away} combine to score {threshold} or more goals in this game.'
            not in paragraphs or f'If the combined total is less than {threshold}, this market will resolve to "Under".'
            not in paragraphs or "This market refers only to the outcome within the first 90 minutes of regular play plus stoppage time."
            not in paragraphs or "this market will resolve 50-50" not in text
            or text.count('resolve to "Over"') != 1 or text.count('resolve to "Under"') != 1):
        return None
    by_label = dict(zip(labels, tokens, strict=True))
    return NamedTotal(home, away, line, by_label["Over"], by_label["Under"])


def binary_view(raw, named):
    # B1's frozen models address a binary proposition using YES/NO. Only
    # the parser view is translated; raw labels, token order and prices stay bound.
    return {**raw, "outcomes": ["Yes" if token == named.over else "No"
                                for token in pm._maybe_json_list(raw["clobTokenIds"])]}
