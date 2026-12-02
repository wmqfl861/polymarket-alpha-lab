"""Measure the registered Asian handicap conversion error on the five sealed EPL CSVs."""

import argparse
from contextlib import closing
import csv
import gzip
from hashlib import sha256
from io import StringIO
import json
import math
from pathlib import Path

from polymarket_alpha_lab.papersim import snapshots
from polymarket_alpha_lab.papersim.store_psycopg import connect_managed
from polymarket_alpha_lab.papersim.strategy_diagnostics import percentile
from tools.analysis.sports_market_benchmarks import closing_odds
from tools.historical_replay import epl_scores


def normalized(row, fields):
    odds = closing_odds(row, fields)
    if odds is None:
        return None
    inverse = [1/x for x in odds]
    return [x / sum(inverse) for x in inverse]


def probabilities(rate):
    values = [math.exp(-rate)]
    for k in range(1, 65):
        values.append(values[-1]*rate/k)
        if k > rate and sum(values) > 1-1e-14:
            break
    return values


def invert(increasing, target, low, high):
    if not increasing(low)-1e-12 <= target <= increasing(high)+1e-12:
        raise ValueError("Price outside the independent Poisson range")
    for _ in range(45):
        mid = (low+high)/2
        if increasing(mid) < target:
            low = mid
        else:
            high = mid
    return (low+high)/2


def intensities(winner, over):
    total = invert(lambda t: 1-math.exp(-t)*(1+t+t*t/2), over, 0, 30)
    def difference(home):
        h, a = probabilities(home), probabilities(total-home)
        home_win = away_win = prior = 0
        for i, mass in enumerate(h):
            draw = a[i] if i < len(a) else 0
            home_win += mass * prior
            away_win += mass * (1-prior-draw)
            prior += draw
        return home_win-away_win
    home = invert(difference, winner[0]-winner[2], 0, total)
    return home, total-home


def fair_handicap(home, away, line):
    quarters = round(4*line)
    if abs(4*line-quarters) > 1e-8:
        raise ValueError("Quarter-goal line required")
    parts = [quarters/4] if quarters % 2 == 0 else [(quarters-1)/4,(quarters+1)/4]
    win = lose = 0.0
    ah = probabilities(away)
    for h, hp in enumerate(probabilities(home)):
        for a, ap in enumerate(ah):
            for part in parts:
                margin = h-a+part
                win += hp*ap*(margin>0)
                lose += hp*ap*(margin<0)
    return win / (win+lose)


def measure(study, directory, *, reader=None):
    manifest = json.loads((epl_scores.RESEARCH/"sources.json").read_bytes())
    if reader is not None:
        originals = epl_scores.central_season_bytes(reader, manifest)
    else:
        with closing(connect_managed(study)) as conn, conn.transaction():
            conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
            originals = {season: snapshots.read_snapshot(conn, source["sha256"])["content"]
                         for season, source in manifest.items()}
    rows, excluded = [], {}
    for season, src in sorted(manifest.items()):
        raw = originals[season]
        if len(raw) != src["bytes"] or sha256(raw).hexdigest() != src["sha256"]:
            raise ValueError("Sealed CSV mismatch")
        for g in csv.DictReader(StringIO(raw.decode("utf-8-sig"))):
            winner = normalized(g, epl_scores.FIELDS["winner"])
            total = normalized(g, epl_scores.FIELDS["over_2_5"])
            ah = normalized(g, ("AvgCAHH","AvgCAHA"))
            if not (winner and total and ah and g.get("AHCh")):
                excluded[season] = excluded.get(season,0)+1
                continue
            home, away = intensities(winner,total[0])
            line = float(g["AHCh"])
            probability = fair_handicap(home,away,line)
            rows.append({"season":season,"date":g["Date"],"home":g["HomeTeam"],"away":g["AwayTeam"],
                         "line_home":line,"winner":winner,"over_2_5":total[0],"home_xg":home,"away_xg":away,
                         "fair_home":probability,"market_home":ah[0],"difference":probability-ah[0],
                         "raw_sha256":src["sha256"]})
    differences = sorted(r["difference"] for r in rows)
    compressed = gzip.compress(json.dumps(rows,sort_keys=True,separators=(",",":")).encode(),mtime=0)
    (directory/"handicap-rows.json.gz").write_bytes(compressed)
    report = {"n":len(rows),"excluded_missing_by_season":excluded,"signed_difference_5_50_95":
              [percentile(differences,p) for p in (.05,.5,.95)],
              "absolute_error_90":percentile(sorted(abs(x) for x in differences),.9),
              "rows_sha256":sha256(compressed).hexdigest(),"registration":"afb28e2c0a09836a8b812bd7feb34bbe6b20d018"}
    (directory/"handicap-ceiling.json").write_text(json.dumps(report,indent=2)+"\n")


if __name__ == "__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    origin=parser.add_mutually_exclusive_group()
    origin.add_argument("--study",type=Path,help="read registered originals in the project research database")
    origin.add_argument("--center",action="store_true",help="read the pinned center CSVs (default)")
    parser.add_argument("--output",type=Path,required=True)
    options=parser.parse_args()
    measure(options.study,options.output,reader=None if options.study else epl_scores.HistoryReader())
