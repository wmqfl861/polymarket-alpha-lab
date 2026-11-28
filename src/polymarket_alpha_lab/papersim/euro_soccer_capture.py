"""Market-only lineup, forward and closing snapshots from the five existing independent calendars."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from . import euro_soccer_markets as markets
from . import euro_soccer_sources as sources
from .euro_soccer_team_news import parse_prematch_news
from .sports_capture_windows import NAMESPACE, capture_window


def identity(game):
    return dict(league=game.league, season=game.season, fixture_id=game.fixture_id,
                home_id=game.home_id, away_id=game.away_id, kickoff=game.kickoff.isoformat())


def _slot_key(game, slot):
    return f"{NAMESPACE}{game.league}/{game.fixture_id}/{game.home_id}-{game.away_id}/{game.kickoff.isoformat()}/{slot}"


def _lineup(store, game, clock):
    url = sources.match_url(game.fixture_id)
    response = store.fetch(url, max_age=timedelta(seconds=40))
    news = parse_prematch_news(game, response.raw, source_url=url, fetched_at=response.received_at,
                               registered_sha256=response.sha256, as_of=clock())
    if (news.blockers or news.lineup_mode != "confirmed" or not news.home or not news.away
            or not news.home.starters or not news.away.starters):
        return None
    return response


def capture_league(store, league, clock=lambda: datetime.now(UTC)):
    """Pending lineups can be polled until the forward window opens. Seal the first book attempt."""
    at = clock()
    season = sources.seasons_for(league, at)[1]
    response = store.fetch(sources.calendar_url(league, season), max_age=timedelta(minutes=10))
    calendar = sources.parse_calendar(league, season, response.raw, observed_at=response.received_at)
    due = []
    for game in calendar:
        slot = capture_window(game.kickoff, at)
        if game.status == "scheduled" and game.phase == "regular" and slot and store.latest(_slot_key(game, slot)) is None:
            due.append((game, slot))
    if not due:
        return 0
    listings, discovery_gaps = markets.discover_markets(league, at, max(game.kickoff for game, _ in due)
                                                         + timedelta(seconds=1), store.fetch)
    count = 0
    for game, slot in sorted(due, key=lambda pair: pair[0].kickoff):
        if capture_window(game.kickoff, clock()) != slot:
            continue
        news = None
        if slot == "lineup":
            try:
                news = _lineup(store, game, clock)
            except (ValueError, OSError):
                continue
            if news is None:
                continue
        board = markets.observe_markets(league, game.home_name, game.away_name, game.kickoff,
                                        listings, store.fetch, fixture_id=game.fixture_id)
        received = datetime.fromisoformat(board["observed_at"]) if board["observed_at"] else clock()
        if capture_window(game.kickoff, received) != slot or (news and received < news.received_at):
            continue
        gaps = set(discovery_gaps)
        for family, item in board["families"].items():
            gaps.update(family + "/" + reason for reason in item["reasons"])
        complete = board["status"] == "complete" and not gaps and bool(board["book_snapshot_sha256"])
        store.save(_slot_key(game, slot), {
            **identity(game), "slot": slot, "received_at": received.isoformat(), "complete": complete,
            "book_sha256": board["book_snapshot_sha256"], "schedule_sha256": response.sha256,
            "lineup_sha256": news.sha256 if news else None,
            "lineup_received_at": news.received_at.isoformat() if news else None,
            "schedule_receipt_sha256": response.receipt_sha256,
            "lineup_receipt_sha256": news.receipt_sha256 if news else None,
            "gamma_and_book_sha256s": board["source_sha256s"], "gaps": sorted(gaps),
            "markets": board})
        count += 1
    return count
