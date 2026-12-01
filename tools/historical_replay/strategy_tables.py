"""Reproduce the registered EPL, seven-league and OPT-15 development diagnostics."""

import argparse
from datetime import datetime, timedelta
import gzip
from hashlib import sha256
import json
from pathlib import Path

from polymarket_alpha_lab.papersim import strategy_diagnostics as stats
from tools.analysis.sports_market_benchmarks import power_probabilities
from tools.historical_replay import football_opponent_ratings as opponent


RESEARCH = Path(__file__).resolve().parents[2] / "docs/paper-sim/research"
INPUTS = {"epl": "epl-history-20261201/predictions.json.gz",
          "seven": "league-admission-20261119/europe-football/comparison-inputs.json.gz",
          "development": "recheck-20261201/opt15-development-v2.json.gz"}


def observation(game, family, market, model, prices, raw, key):
    h, a = game["score"]
    outcome = (0 if h > a else 1 if h == a else 2) if family == "winner" else int(h+a < 3)
    return {"id": key, "league": game.get("league", "EPL"), "kickoff": game["kickoff"], "family": family,
            "block": stats.kickoff_week(game["kickoff"]), "outcome": outcome,
            "market": market, "model": model, "raw": raw, "entry": [p + 0.005 for p in prices]}


def epl(games):
    for g in games:
        for family in ("over_2_5", "winner"):
            market, model = g["close"][family], g["team"][family]
            yield observation(g, family, market, model, market, model, [g["season"], g["home"], g["away"]])


def seven(data):
    for g in data["fixtures"]:
        if g["timing"] != "eligible":
            continue
        for family, sides in (("winner", ("H","D","A")), ("over_2_5", ("O2.5",))):
            legs = [g["markets"][side] for side in sides]
            if any(leg["status"] != "ok" for leg in legs) or max(x["t"] for x in legs)-min(x["t"] for x in legs) > 300:
                continue
            price = [leg["p"] for leg in legs]
            forecast = g["models"]["production10"]
            if family == "winner":
                market, model, raw = [p/sum(price) for p in price], forecast["prob"], forecast["raw"]
            else:
                market = price = [price[0], 1-price[0]]
                model = raw = [forecast["over"], 1-forecast["over"]]
            row = observation(g, family, market, model, price, raw, g["match_id"])
            yield dict(row, audit_block=g["block_id"])


def development(data):
    for league, parts in sorted(data["leagues"].items()):
        history = parts["warmup"]["games"] + parts["development"]["games"]
        cache = {}
        for g in parts["development"]["games"]:
            if not g["bet365_decimal"]:
                continue
            cutoff = datetime.fromisoformat(g["kickoff"]) - timedelta(minutes=30)
            if cutoff not in cache:
                cache[cutoff] = opponent.league_ratings(history, cutoff)
            fit = cache[cutoff]
            model = opponent.probabilities(fit, g["home"], g["away"])
            market = power_probabilities(g["bet365_decimal"])
            row = observation(dict(g, league=league), "winner", market, model, market, model, g["fixture_id"])
            yield dict(row, training_count=fit[-1], score=g["score"])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("cohort", choices=INPUTS)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    packed = (RESEARCH / INPUTS[args.cohort]).read_bytes()
    source = json.loads(gzip.decompress(packed))
    rows = list({"epl": epl, "seven": seven, "development": development}[args.cohort](source))
    report = {"source": INPUTS[args.cohort], "source_sha256": sha256(packed).hexdigest(), "families": {}}
    for family in sorted({r["family"] for r in rows}):
        group = [r for r in rows if r["family"] == family]
        report["families"][family] = stats.tables(group)
        if args.cohort == "seven":
            report["families"][family]["archived_blocks"] = stats.tables([dict(r, block=r["audit_block"]) for r in group])
    if args.cohort == "development":
        report["coverage"] = {lg: {"development": len(part["development"]["games"]),
                                   "matched": sum(r["league"] == lg for r in rows)} for lg, part in source["leagues"].items()}
        packed_rows = gzip.compress(json.dumps(rows, ensure_ascii=False, separators=(",",":"),sort_keys=True).encode(),mtime=0)
        (args.output / "development-rows.json.gz").write_bytes(packed_rows)
        report["row_file_sha256"] = sha256(packed_rows).hexdigest()
    (args.output / (args.cohort + "-tables.json")).write_text(json.dumps(report, indent=2, sort_keys=True)+"\n")


if __name__ == "__main__":
    main()
