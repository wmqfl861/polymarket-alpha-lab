"""Join settled Gamma fixtures to the registered five-league Football-Data closes."""

from collections import defaultdict
from datetime import UTC, datetime
import gzip
from hashlib import sha256
import json

from polymarket_alpha_lab.papersim import euro_soccer_markets as markets
from polymarket_alpha_lab.papersim import euro_soccer_sources as sources
from tools.analysis import sports_bookmaker_coverage as bookmaker
from tools.analysis import sports_market_benchmarks as benchmarks
from tools.historical_replay import new_five


START = datetime(2025, 7, 1, tzinfo=UTC)
END = datetime(2026, 7, 1, tzinfo=UTC)


def _prices(row, averages):
    bet365, average = {}, {}
    for family, names in markets.MARKET_PROBABILITY_KEYS.items():
        price = benchmarks.closing_odds(row, bookmaker.closing_columns(family, "B365"))
        bet365[family] = dict(zip(names, benchmarks.power_probabilities(price), strict=True)) if price else None
        fair = averages.get(family)
        average[family] = dict(zip(names, fair, strict=True)) if fair else None
    return bet365, average


def _unmatched(reason):
    return {
        "status": reason,
        "fixture_id": None,
        "score": None,
        "bet365_power": dict.fromkeys(new_five.FAMILIES),
        "average_proportional": dict.fromkeys(new_five.FAMILIES),
    }


class CloseIndex:
    """Match only the exact UTC start and both ordered team names or registered aliases."""

    def __init__(self):
        self._at = defaultdict(list)
        self.fixture_rows = {}

    def add(self, game, home_names, away_names, row):
        key = game.league, game.fixture_id
        if key in self.fixture_rows:
            raise ValueError("Duplicate fixture in registered bookmaker index")
        home = markets._names(game.league, home_names)
        away = markets._names(game.league, away_names)
        if not home or not away or home & away:
            raise ValueError("Ambiguous home/away aliases in registered calendar")
        self.fixture_rows[key] = row
        self._at[game.league, game.kickoff].append((home, away, row))

    def lookup(self, league, kickoff, home, away):
        if league not in new_five.LEAGUES:
            return _unmatched("league_outside_registered_odds")
        at = markets._utc(kickoff)
        if at is None or not START <= at < END:
            return _unmatched("kickoff_outside_registered_season")
        home_names = markets._names(league, (home,))
        away_names = markets._names(league, (away,))
        if not home_names or not away_names or home_names & away_names:
            return _unmatched("invalid_gamma_team_identity")
        candidates = self._at.get((league, at), ())
        if not candidates:
            return _unmatched("no_registered_fixture_at_kickoff")
        hits = [row for h, a, row in candidates if home_names & h and away_names & a]
        if len(hits) != 1:
            return _unmatched("ambiguous_registered_fixture" if hits else "ordered_teams_unmatched")
        return hits[0]


def build_index(connection):
    """Read the published cohort, original CSVs, calendars and their reception records."""
    manifest_bytes = gzip.decompress((bookmaker.HISTORY / "new-five-sources.json.gz").read_bytes())
    manifest = json.loads(manifest_bytes)
    published = bookmaker.frozen("new-five-fixtures.json.gz")
    if sha256(manifest_bytes).hexdigest() != published["input_manifest_sha256"]:
        raise ValueError("Published fixture cohort cites a different source manifest")
    fixtures = {(r["league"], r["fixture_id"]): r for r in published["reconstructed_rows"]}
    if len(fixtures) != len(published["reconstructed_rows"]):
        raise ValueError("Duplicate fixture in published cohort")
    sources_by_name = {r["name"]: r for r in manifest["inputs"]}
    get, _ = new_five.raw_loader(connection, manifest)
    index = CloseIndex()
    with connection.transaction():
        for league in new_five.LEAGUES:
            season = new_five.seasons(league)[-1]
            calendar = new_five.calendar_name(league, season)
            csv_name = new_five.odds_name(new_five._CODES[league])
            raw, received = get(calendar)
            games = sources.parse_calendar(league, season, raw, observed_at=received)
            details = {str(r["id"]): r for r in json.loads(raw)["fixtures"]["allMatches"]}
            quotes = new_five.odds_rows(get, league)
            csv_used = set()
            for game in games:
                frozen = fixtures.pop((league, game.fixture_id), None)
                if frozen is None:
                    continue
                if game.kickoff != datetime.fromisoformat(frozen["kickoff"]) or list(game.score or ()) != frozen["score"]:
                    raise ValueError("Calendar and published fixture start or score disagree")
                key = (game.kickoff.date(), new_five.normalized(league, game.home_name),
                       new_five.normalized(league, game.away_name))
                averages, status, offset = new_five.compare_quotes(league, game, quotes)
                if (status != "matched" or key in csv_used or averages != frozen["archived_bookmaker_close"]
                        or offset != frozen["bookmaker_utc_minute_offset"]):
                    raise ValueError("Football-Data row disagrees with published fixture")
                csv_used.add(key)
                if not START <= game.kickoff < END:
                    continue
                b365, avg = _prices(quotes[key], averages)
                result = {
                    "status": "matched", "fixture_id": game.fixture_id,
                    "league": league, "kickoff": game.kickoff.isoformat(),
                    "score": list(game.score), "bet365_power": b365, "average_proportional": avg,
                    "bookmaker_utc_minute_offset": offset,
                    "calendar_sha256": sources_by_name[calendar]["sha256"],
                    "calendar_receipt_sha256": sources_by_name[calendar]["reception_sha256"],
                    "csv_sha256": sources_by_name[csv_name]["sha256"],
                    "csv_receipt_sha256": sources_by_name[csv_name]["reception_sha256"],
                }
                teams = details[game.fixture_id]
                index.add(game, (game.home_name, teams["home"].get("shortName")),
                          (game.away_name, teams["away"].get("shortName")), result)
    if fixtures:
        raise ValueError("Published fixture missing from registered calendars")
    return index
