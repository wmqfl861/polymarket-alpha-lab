"""Rebuild the portable OPT-5 input extract from the registered original bytes."""

import argparse
from collections import Counter
from contextlib import closing
from datetime import datetime
import gzip
from hashlib import sha256
import json
from pathlib import Path

from polymarket_alpha_lab.papersim import euro_soccer_sources as sources
from polymarket_alpha_lab.papersim import snapshots
from polymarket_alpha_lab.papersim.store_psycopg import connect_managed
from tools.analysis import sports_bookmaker_coverage as bookmaker
from tools.analysis import sports_market_benchmarks as benchmarks
from tools.historical_replay import new_five

EVIDENCE = bookmaker.HISTORY.parent / "phase-zero-20261128" / "opt5"


def export_league_games(raw, received, league, season):
    # Some older Belgian splits number rounds 31–40 instead of restarting at 1.
    # The competition calendar carries the original phase and all 90-minute FT scores.
    archive = json.loads(raw)
    sources.parse_calendar(league, season, raw, observed_at=received)
    highest_round = {"bel1": 40, "scop": 38, "nor": 30, "por": 34, "tur": 38}[league]
    allowed_rounds = {str(i) for i in range(1, highest_round + 1)}
    if league == "bel1":
        allowed_rounds.add("final")
    games, excluded = [], Counter()
    source_hash = sha256(raw).hexdigest()
    seen = set()
    for row in archive["fixtures"]["allMatches"]:
        fixture_id = str(row["id"])
        if fixture_id in seen:
            raise ValueError("Duplicate match in archived season")
        seen.add(fixture_id)
        parent = row.get("parentLeagueId", row.get("leagueId", sources.LEAGUES[league].fotmob_id))
        if str(parent) != str(sources.LEAGUES[league].fotmob_id) or row.get("isFriendly") is True:
            excluded["outside_league"] += 1
            continue
        if str(row["round"]) not in allowed_rounds:
            excluded["unknown_phase"] += 1
            continue
        fixture = sources._fixture(league, season, row, "league", received, source_hash)
        if fixture is None or fixture.status != "finished":
            reason = (row["status"].get("reason") or {}).get("short") or "unverified"
            excluded[reason] += 1
            continue
        games.append({"fixture_id": fixture.fixture_id, "home": fixture.home_id, "away": fixture.away_id,
                      "kickoff": fixture.kickoff.isoformat(), "score": list(fixture.score)})
    return {"season": season, "source_fixtures": len(seen), "excluded": dict(sorted(excluded.items())),
            "games": sorted(games, key=lambda g: (g["kickoff"], g["fixture_id"]))}


def capture(checkout):
    index = json.loads((EVIDENCE / "sources.json").read_bytes())
    source_bytes = {}
    with closing(connect_managed(checkout)) as connection, connection.transaction():
        connection.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
        for name, source in sorted(index.items()):
            raw = snapshots.read_snapshot(connection, source["sha256"])
            receipt = snapshots.read_snapshot(connection, source["receipt_sha256"])
            if raw is None or receipt is None:
                raise ValueError("Registered source or receipt unavailable: " + name)
            body = bytes(raw["content"])
            stamped = bytes(receipt["content"])
            if (len(body) != source["bytes"] or sha256(body).hexdigest() != source["sha256"]
                    or sha256(stamped).hexdigest() != source["receipt_sha256"]):
                raise ValueError("Source or receipt hash mismatch: " + name)
            rec = json.loads(stamped)
            url = rec["url"] if "url" in rec else rec["request"]["url"]
            received = rec.get("received_utc") or rec["received_at"]
            if (rec["body_sha256"] != source["sha256"] or url != source["url"]
                    or datetime.fromisoformat(received) != datetime.fromisoformat(source["received_at"])):
                raise ValueError("Registered request or time mismatch: " + name)
            source_bytes[name] = body, datetime.fromisoformat(received)

    old = bookmaker.frozen("new-five-fixtures.json.gz")["reconstructed_rows"]
    result = {}
    for league in new_five.LEAGUES:
        source = new_five.odds_rows(source_bytes.__getitem__, league)
        season_tags = (("2023", "2024", "2025") if league == "nor"
                       else ("2023/2024", "2024/2025", "2025/2026"))
        calendars = [export_league_games(*source_bytes[new_five.calendar_name(league, season)], league, season)
                     for season in season_tags]
        games = {r["fixture_id"]: r for r in calendars[-1]["games"]}
        evaluations = []
        for fixture, _, row in bookmaker.mapped_rows(league, [f for f in old if f["league"] == league], source):
            if not fixture["probabilities"].get(bookmaker.WINNER) or not fixture["archived_bookmaker_close"].get(bookmaker.WINNER):
                continue
            game = games[fixture["fixture_id"]]
            if (datetime.fromisoformat(game["kickoff"]) != datetime.fromisoformat(fixture["kickoff"])
                    or game["score"] != fixture["score"]):
                raise ValueError("Archived evaluation fixture or score mismatch")
            odds = benchmarks.closing_odds(row, bookmaker.closing_columns(bookmaker.WINNER, "B365"))
            evaluations.append({"fixture_id": fixture["fixture_id"], "bet365_decimal": odds})
        result[league] = {"seasons": calendars, "evaluations": evaluations}
    return {"leagues": result, "source_manifest_sha256": sha256((EVIDENCE / "sources.json").read_bytes()).hexdigest()}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("research_checkout", type=Path)
    args = parser.parse_args()
    print(json.dumps(capture(args.research_checkout), sort_keys=True, separators=(",", ":"), allow_nan=False))
