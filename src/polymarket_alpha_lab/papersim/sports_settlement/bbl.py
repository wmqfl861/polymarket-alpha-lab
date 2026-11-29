"""Registered German basketball official result parsing."""
from __future__ import annotations
from . import public_data as feed
from ..basketball_study.bbl import ORIGIN, PROVIDER, _game, _navigation, _page


def bbl_summary(game_id, clock, deadline):
    """Recheck a single frozen game on its canonical official game page."""
    key = feed.numeric_id(game_id)
    if key is None:
        return None, None
    url = f"{ORIGIN}/spiele/{key}"
    page, at, digest = _page(url, clock, deadline)
    if not page:
        return None, None
    raw = feed.record(page.get("initialGameData"))
    game = _game(raw, _navigation(page))
    if game is None or game["id"] != key:
        return None, None
    if game["state"] == "final":
        stats = feed.record(page.get("initialGameStats"))
        if (str(stats.get("gameId")) != key or stats.get("status") != "OFFICIAL"
                or feed.stamp(stats.get("scheduledTime")) != feed.stamp(game["kickoff"])):
            return None, None
        for side, team in (("home", "homeTeam"), ("away", "guestTeam")):
            box = feed.record(feed.record(stats.get(team)).get("gameStat"))
            if (box.get("points") != game[f"{side}_score"]
                    or str(feed.record(box.get("seasonTeam")).get("teamId")) != game[f"{side}_id"]):
                return None, None
    observed = {"source_url": url, "observed_at": feed.utc_iso(at), "source_sha256": digest}
    proof = dict(observed)
    if game["state"] == "scheduled" and isinstance(page.get("initialGameStats"), dict):
        proof["pre_match_stats"] = page["initialGameStats"]
    return game | observed, proof
