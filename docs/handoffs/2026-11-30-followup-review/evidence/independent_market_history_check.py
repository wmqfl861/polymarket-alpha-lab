#!/usr/bin/env python3
"""Auditor's independent recomputation of the two retrospective market studies.

Input: docs/paper-sim/research/market-self-check-20261130/directions.json.gz
(first argument). Optional second and third arguments are the published
opt13.json and opt12.json: the recomputed numbers are then compared with them. Shares no code with the repository; standard
library only. Sections A-C recompute published figures (OPT-13 cells and
selection, calibration slopes, OPT-12 strict intersection, joint regression,
mechanical simulation). Section D holds descriptive figures that the auditor
uses in the optimisation notes; they are not part of the registered studies.
"""
import gzip
import json
import math
import random
import sys
from collections import Counter, defaultdict
from datetime import datetime, timezone
from statistics import fmean

SPLIT = datetime(2026, 1, 1, tzinfo=timezone.utc)
FIVE = ("por", "scop", "tur", "bel1", "nor")
SIDES = {"match_winner": ("home", "draw", "away"), "total_2_5": ("over", "under"), "basketball_moneyline": ("home", "away")}
NAMES = {"match_winner": "football 1X2", "total_2_5": "football O/U 2.5", "basketball_moneyline": "basketball moneyline"}


def cost(p):
    ask = p + 0.005
    return None if ask > 1 else ask + 0.05 * ask * (1 - ask)


def ret(p, y):
    c = cost(p)
    return None if c is None else (y - c) / c


def logit(p):
    return math.log(p / (1 - p))


def fit(xs, ys):
    k = len(xs[0])
    beta = [0.0] * k
    for _ in range(200):
        grad = [0.0] * k
        hess = [[0.0] * k for _ in range(k)]
        for x, y in zip(xs, ys):
            z = sum(a * b for a, b in zip(x, beta))
            p = 1 / (1 + math.exp(-max(-35, min(35, z))))
            for i in range(k):
                grad[i] += x[i] * (y - p)
                for j in range(k):
                    hess[i][j] += x[i] * x[j] * p * (1 - p)
        a = [row[:] + [g] for row, g in zip(hess, grad)]
        for c in range(k):
            piv = max(range(c, k), key=lambda r: abs(a[r][c]))
            a[c], a[piv] = a[piv], a[c]
            for r in range(k):
                if r != c:
                    f = a[r][c] / a[c][c]
                    a[r] = [u - f * v for u, v in zip(a[r], a[c])]
        step = [a[i][k] / a[i][i] for i in range(k)]
        size = max(abs(s) for s in step)
        beta = [b + s * min(1, 5 / size) for b, s in zip(beta, step)] if size else beta
        if size < 1e-10:
            break
    return beta


def week_interval(items, draws=4000, seed=11):
    """Percentile interval of the mean, resampling ISO weeks (auditor's own seed and draw count)."""
    weeks = defaultdict(list)
    for week, value in items:
        weeks[week].append(value)
    blocks = [(sum(v), len(v)) for _, v in sorted(weeks.items())]
    if len(blocks) < 8:
        return None
    rng = random.Random(seed)
    means = []
    for _ in range(draws):
        pick = [blocks[rng.randrange(len(blocks))] for _ in blocks]
        means.append(sum(s for s, _ in pick) / sum(n for _, n in pick))
    means.sort()
    return means[int(0.025 * draws)], means[int(0.975 * draws) - 1]


def main(path, published13=None, published12=None):
    doc = json.loads(gzip.open(path, "rb").read())
    pairs13, pairs12 = [], []
    pub13 = json.load(open(published13, encoding="utf-8")) if published13 else None
    pub12 = json.load(open(published12, encoding="utf-8")) if published12 else None
    cells13 = {(c["half"], c["market"], c["bin"]): c for c in pub13["cells"]} if pub13 else {}
    slopes13 = {(c["half"], c["market"]): c["coefficients"]["polymarket"]["estimate"] for c in pub13["calibration"]} if pub13 else {}
    halves = {"first": "discovery", "second": "validation"}
    rows = []
    for r in doc["rows"]:
        at = datetime.fromisoformat(r["kickoff"]).astimezone(timezone.utc)
        r = dict(r, at=at, week=at.isocalendar()[:2], half="first" if at < SPLIT else "second",
                 p30=(r["windows"]["30"] or {}).get("p"), p5=(r["windows"]["5"] or {}).get("p"))
        rows.append(r)
    fixtures = {(r["league"], r["fixture_id"]) for r in rows}
    print("== A. input")
    print(f"directions={len(rows)} fixtures={len(fixtures)} leagues_with_rows={len({r['league'] for r in rows})} "
          f"catalog_receipts={len(doc['catalog_receipts'])} reception_cutoff={doc['reception_cutoff_utc']}")
    print(f"kickoff range: {min(r['at'] for r in rows).date()} .. {max(r['at'] for r in rows).date()}")
    for h in ("p30", "p5"):
        have = [r for r in rows if r[h] is not None]
        print(f"priced at {h}: directions={len(have)} fixtures={len({(r['league'], r['fixture_id']) for r in have})}")
    print("endpoint rejections:", [(e["endpoint"], e["status"], e["received_at"][:19]) for e in doc["endpoint_rejections"]])
    print("leagues with zero verified directions:", sorted(k for k, v in doc["league_coverage"].items() if not v["verified_directions"]))

    print("\n== B. OPT-13: ten price bands at 30 minutes, first half selects, second half checks")
    cells = defaultdict(list)
    for r in rows:
        if r["p30"] is not None:
            cells[r["half"], r["market"], min(9, int(r["p30"] * 10))].append(r)
    selected = []
    for half in ("first", "second"):
        for market in SIDES:
            pooled = [r for (h, m, _), v in cells.items() if h == half and m == market for r in v]
            inner = [r for r in pooled if 0 < r["p30"] < 1]
            slope = fit([(1.0, logit(r["p30"])) for r in inner], [r["outcome"] for r in inner])[1]
            if pub13:
                pairs13.append((slope, slopes13[halves[half], market]))
            print(f"{half} half | {NAMES[market]} | fixtures={len({(r['league'], r['fixture_id']) for r in pooled})} "
                  f"directions={len(pooled)} calibration_slope={slope:.3f}")
            for band in range(10):
                cell = cells[half, market, band]
                priced = [(r, v) for r in cell if (v := ret(r["p30"], r["outcome"])) is not None]
                n_fix = len({(r["league"], r["fixture_id"]) for r, _ in priced})
                mean = fmean(v for _, v in priced) if priced else None
                flag = ""
                if half == "first" and n_fix >= 30 and mean is not None and mean > 0:
                    selected.append((market, band))
                    flag = " SELECTED"
                if half == "second" and (market, band) in selected:
                    ci = week_interval([(r["week"], v) for r, v in priced])
                    flag = f" fixed by first half; week-block interval (auditor's draws) [{ci[0] * 100:.2f}%, {ci[1] * 100:.2f}%]; lower bound above zero: {ci[0] > 0}"
                if pub13:
                    theirs = cells13[halves[half], market, band]
                    pairs13.append((len(cell), theirs["contracts"]))
                    pairs13.append((len({(r["league"], r["fixture_id"]) for r in cell}), theirs["fixtures"]))
                    pairs13.append((flag.startswith(" SELECTED") or (half == "second" and (market, band) in selected), theirs["fixed_by_discovery"]))
                    if cell:
                        pairs13.append((fmean(r["p30"] for r in cell), theirs["mean_price"]))
                        pairs13.append((fmean(r["outcome"] for r in cell), theirs["yes_rate"]))
                    if mean is not None:
                        pairs13.append((mean, theirs["proxy_unit_net_return"]["mean"]))
                if cell:
                    print(f"   band {band / 10:.1f}-{(band + 1) / 10:.1f}: fixtures={len({(r['league'], r['fixture_id']) for r in cell})} "
                          f"directions={len(cell)} mean_price={fmean(r['p30'] for r in cell):.3f} yes_rate={fmean(r['outcome'] for r in cell) * 100:.2f}% "
                          f"net_return={'n/a' if mean is None else f'{mean * 100:.2f}%'}{flag}")
    print(f"bands selected in the first half: {len(selected)}")
    if pub13:
        pairs13.append((len(selected), pub13["discovery_cells_fixed"]))
        print(f"compared with the published opt13.json: {len(pairs13)} numbers, largest absolute difference {max(abs(a - b) for a, b in pairs13):.1e}; "
              f"published candidates for a forward check: {len(pub13['prospective_checks'])}")

    print("\n== C. OPT-12: five leagues, fixtures with all five directions, both windows and a Bet365 close")
    games = defaultdict(dict)
    for r in rows:
        if r["league"] in FIVE and r["market"] in ("match_winner", "total_2_5"):
            games[r["league"], r["fixture_id"]][r["market"], r["direction"]] = r

    def ref(r, source):
        b = r.get("bookmaker") or {}
        if b.get("status") != "matched":
            return None
        return ((b.get(source) or {}).get(r["market"]) or {}).get(r["direction"])

    strict = []
    per_league = Counter()
    seen_by_league = Counter(k[0] for k in games)
    for key, sides in sorted(games.items()):
        need = [(m, s) for m in ("match_winner", "total_2_5") for s in SIDES[m]]
        if all(k in sides and sides[k]["p30"] is not None and sides[k]["p5"] is not None
               and ref(sides[k], "bet365_power") is not None for k in need):
            strict.extend(sides[k] for k in need)
            per_league[key[0]] += 1
    print(f"registered close fixtures={len(doc['bookmaker_fixtures'])} catalog fixtures in the five leagues={len(games)} "
          f"strict intersection fixtures={sum(per_league.values())} directions={len(strict)}")
    print("by league (catalog fixtures / strict):", {lg: (seen_by_league[lg], per_league[lg]) for lg in FIVE})
    for h, hk in (("30", "p30"), ("5", "p5")):
        for market in ("match_winner", "total_2_5"):
            group = [r for r in strict if r["market"] == market]
            for source in ("bet365_power", "average_proportional"):
                sample = [(r, r[hk], q) for r in group if (q := ref(r, source)) is not None]
                inner = [(r, p, q) for r, p, q in sample if 0 < p < 1 and 0 < q < 1]
                ys = [r["outcome"] for r, _, _ in inner]
                own = fit([(1.0, logit(p)) for _, p, _ in inner], ys)[1]
                other = fit([(1.0, logit(q)) for _, _, q in inner], ys)[1]
                joint = fit([(1.0, logit(p), logit(q)) for _, p, q in inner], ys)
                chosen = [(r, ret(p, r["outcome"])) for r, p, q in sample if cost(p) is not None and q > cost(p)]
                over = sum(abs(q - p) > cost(p) - p for _, p, q in sample if cost(p) is not None)
                line = (f"T-{h} | {NAMES[market]} | {source} | directions={len(sample)} | slope market={own:.3f} reference={other:.3f} | "
                        f"joint market={joint[1]:+.3f} reference={joint[2]:+.3f} | mean|ref-market|={fmean(abs(q - p) for _, p, q in sample) * 100:.3f}pp "
                        f"| gap above cost {over}/{len(sample)} | bought {len(chosen)} directions in {len({(r['league'], r['fixture_id']) for r, _ in chosen})} fixtures, "
                        f"mean net return {fmean(v for _, v in chosen) * 100:+.2f}%")
                if pub12:
                    pick = lambda items: next(x for x in items if x["minutes_before_kickoff"] == int(h) and x["market"] == market and x["reference"] == source and x.get("source", "polymarket") == "polymarket")
                    ref_cal = next(x for x in pub12["calibration"] if x["minutes_before_kickoff"] == int(h) and x["market"] == market and x["reference"] == source and x["source"] == source)
                    j, dv, mech = pick(pub12["joint"]), pick(pub12["differences"]), pick(pub12["mechanical"])
                    pairs12.extend([
                        (own, pick(pub12["calibration"])["coefficients"]["polymarket"]["estimate"]),
                        (other, ref_cal["coefficients"][source]["estimate"]),
                        (joint[1], j["coefficients"]["polymarket"]["estimate"]), (joint[2], j["coefficients"][source]["estimate"]),
                        (fmean(abs(q - p) for _, p, q in sample), dv["reference_minus_polymarket"]["mean_absolute"]),
                        (over, dv["absolute_gap_above_cost"]), (len(sample), dv["directions"]),
                        (len(chosen), mech["selected_directions"]),
                        (len({(r["league"], r["fixture_id"]) for r, _ in chosen}), mech["selected_fixtures"]),
                        (fmean(v for _, v in chosen), mech["proxy_unit_net_return"]["mean"]),
                    ])
                if source == "bet365_power":
                    ci = week_interval([(r["week"], v) for r, v in chosen])
                    line += f" [auditor's interval {ci[0] * 100:.2f}%, {ci[1] * 100:.2f}%]" if ci else " [interval n/a]"
                print(line)

    if pub12:
        pairs12.extend([(sum(per_league.values()), pub12["strict_intersection_fixtures"]), (len(strict), pub12["strict_intersection_directions"]),
                        (len(games), pub12["observed_five_league_fixtures"]), (len(doc["bookmaker_fixtures"]), pub12["registered_bookmaker_fixtures"])])
        print(f"compared with the published opt12.json: {len(pairs12)} numbers, largest absolute difference {max(abs(a - b) for a, b in pairs12):.1e}; "
              f"published decision: {pub12['opt8_decision_on_observed_data']}")

    print("\n== D. descriptive figures used in the optimisation notes (not part of the registered studies)")
    for h, hk in (("30", "p30"), ("5", "p5")):
        by = defaultdict(list)
        for r in strict:
            if r["market"] == "match_winner":
                by[r["league"], r["fixture_id"]].append(r)
        pm = fmean(sum((r[hk] / sum(x[hk] for x in g) - r["outcome"]) ** 2 for r in g) for g in by.values())
        bk = fmean(sum((ref(r, "bet365_power") - r["outcome"]) ** 2 for r in g) for g in by.values())
        print(f"three-way Brier on the {len(by)} strict fixtures, T-{h}: Polymarket (prices normalised to sum 1) {pm:.5f}; Bet365 close {bk:.5f}")
    moves = [abs(r["p5"] - r["p30"]) for r in rows if r["p30"] is not None and r["p5"] is not None]
    print(f"|price at T-5 minus price at T-30| over {len(moves)} directions: mean {fmean(moves) * 100:.3f}pp; unchanged {sum(m == 0 for m in moves)}; "
          f"moved 1pp or less {sum(m <= 0.0100001 for m in moves)}; moved more than 3pp {sum(m > 0.03 for m in moves)}")
    for market in SIDES:
        priced = [(r, v) for r in rows if r["market"] == market and r["p30"] is not None and (v := ret(r["p30"], r["outcome"])) is not None]
        ci = week_interval([(r["week"], v) for r, v in priced])
        gross = [(r["week"], (r["outcome"] - r["p30"]) / r["p30"]) for r, _ in priced if r["p30"] > 0]
        gci = week_interval(gross)
        print(f"buying every direction at T-30, {NAMES[market]}: directions={len(priced)}; under the cost proxy mean net return {fmean(v for _, v in priced) * 100:+.2f}% "
              f"[{ci[0] * 100:.2f}%, {ci[1] * 100:.2f}%]; at the bare price, without spread or fee, {fmean(v for _, v in gross) * 100:+.2f}% [{gci[0] * 100:.2f}%, {gci[1] * 100:.2f}%]; "
              f"mean cost per share {fmean(cost(r['p30']) - r['p30'] for r, _ in priced) * 100:.2f} cents")
    print("basketball moneyline, price 0.9 or above at T-30 (not a selected band; one of sixty cells):")
    for half in ("first", "second", "both"):
        cell = [r for r in rows if r["market"] == "basketball_moneyline" and r["p30"] is not None and r["p30"] >= 0.9 and half in (r["half"], "both")]
        priced = [(r, v) for r in cell if (v := ret(r["p30"], r["outcome"])) is not None]
        losses = sum(1 - r["outcome"] for r in cell)
        print(f"   {half}: directions={len(cell)} lost={losses} mean_price={fmean(r['p30'] for r in cell):.3f} yes_rate={fmean(r['outcome'] for r in cell) * 100:.2f}% "
              f"net_return={fmean(v for _, v in priced) * 100:+.2f}% by league={dict(Counter(r['league'] for r in cell))}")
    big = [(m, b, v) for (h, m, b), v in sorted(cells.items()) if h == "second" and len({(r["league"], r["fixture_id"]) for r in v}) >= 30]
    above = below = 0
    for m, b, v in big:
        ci = week_interval([(r["week"], x) for r in v if (x := ret(r["p30"], r["outcome"])) is not None])
        above += ci is not None and ci[0] > 0
        below += ci is not None and ci[1] < 0
    print(f"second-half cells with at least 30 fixtures: {len(big)}; of these, interval wholly above zero: {above}; wholly below zero: {below} (auditor's draws)")


if __name__ == "__main__":
    main(*sys.argv[1:4])
