#!/usr/bin/env python3
"""How far the team-news layer moves a forecast, next to how far the forecast sits from the market.

Input: the matches.csv that the repository's own pilot program
docs/paper-sim/research/news-iteration-20261130/pilot/football/analyze.py writes
(run on a scratch copy of that directory; the path of matches.csv is the only
argument). Forward-window rows that carry both forecasts and a same-window
market price are used. Standard library only.
"""
import csv
import math
import sys
from statistics import fmean, pstdev

SIDES = ("home", "draw", "away")


def main(path):
    rows = [r for r in csv.DictReader(open(path, encoding="utf-8")) if r["slot"] == "forward"]
    full = [r for r in rows if all(r[f"{k}_{s}"] not in ("", None) for k in ("base", "with_context", "used_prob", "market") for s in SIDES)
            and r["result_label"] in SIDES]
    print(f"forward rows={len(rows)}; with a baseline, a team-news forecast, a same-window market price and a result={len(full)}")
    shift, gap, d_news, d_market = [], [], [], []
    for r in full:
        base = [float(r[f"base_{s}"]) for s in SIDES]
        news = [float(r[f"used_prob_{s}"]) for s in SIDES]
        market = [float(r[f"market_{s}"]) for s in SIDES]
        total = sum(market)
        market = [m / total for m in market]
        y = [int(r["result_label"] == s) for s in SIDES]
        shift.append(max(abs(a - b) for a, b in zip(news, base)))
        gap.append(max(abs(a - b) for a, b in zip(base, market)))
        brier = lambda p: sum((a - b) ** 2 for a, b in zip(p, y))
        d_news.append(brier(base) - brier(news))
        d_market.append(brier(base) - brier(market))
    n = len(full)
    print(f"largest change the team-news layer makes to any of the three probabilities, per fixture: mean {fmean(shift) * 100:.2f}pp, "
          f"median {sorted(shift)[n // 2] * 100:.2f}pp, max {max(shift) * 100:.2f}pp; fixtures changed by less than 1pp: {sum(s < 0.01 for s in shift)}")
    print(f"largest distance between the baseline and the same-window market, per fixture: mean {fmean(gap) * 100:.2f}pp, "
          f"median {sorted(gap)[n // 2] * 100:.2f}pp, max {max(gap) * 100:.2f}pp")
    for name, d in (("team-news layer over baseline", d_news), ("market over baseline", d_market)):
        sd = pstdev(d) * math.sqrt(n / (n - 1))
        mean = fmean(d)
        need = (1.96 * sd / abs(mean)) ** 2 if mean else float("inf")
        print(f"three-way Brier improvement, {name}: mean {mean:+.5f}, per-fixture sd {sd:.5f}, standard error {sd / math.sqrt(n):.5f}; "
              f"independent fixtures needed for a difference of this size to stand two standard errors clear of zero: about {need:,.0f}")


if __name__ == "__main__":
    main(sys.argv[1])
