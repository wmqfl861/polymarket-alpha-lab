#!/usr/bin/env python3
"""Auditor's independent recomputation of the FX-62 midpoint decomposition.

Input: the per-fixture sample that the repository's own
docs/paper-sim/research/phase-zero-20261128/fx62/replay.py prints (first
argument). An optional second argument is the published scores.json: every
number recomputed here is then compared with the published one. This program shares no code with the repository. For every
model/market cohort it recomputes, from the two retained books of the selected
token: mean midpoint move in the model's direction, mean entry and closing
half-spreads, mean two-leg fee, mean entry cost, the old net figure (closing
bid - entry ask - two fees), the through-origin slope of the midpoint move on
(model probability - forward midpoint), and the Brier scores of the model and
of the forward midpoint against the result. Standard library only.
"""
import json
import sys
from collections import Counter, defaultdict
from statistics import fmean


def main(path, published=None):
    rows = json.load(open(path, encoding="utf-8"))["rows"]
    mine = {}
    keys = sorted({k for r in rows for k in r})
    print(f"rows={len(rows)} fields={len(keys)}")
    groups = defaultdict(list)
    skipped = undirected = 0
    for r in rows:
        fb, cb = r.get("forward_book") or {}, r.get("closing_book") or {}
        if any(type(b.get(k)) not in (int, float) for b in (fb, cb) for k in ("bid", "ask")):
            skipped += 1
            continue
        if type(r.get("directed_model_probability")) not in (int, float):
            undirected += 1
            continue
        groups[(r["model"], r["market"])].append((r, fb, cb))
    print(f"rows without a two-sided book in either window: {skipped}")
    print(f"rows without a registered directed model probability (not scored): {undirected}")
    for (model, market), items in sorted(groups.items()):
        # one row per fixture inside a cohort
        seen, uniq = set(), []
        for item in items:
            fixture = item[0]["league"], item[0]["fixture_id"]
            if fixture in seen:
                continue
            seen.add(fixture)
            uniq.append(item)
        moves, entry_half, close_half, fees, costs, old, xs = [], [], [], [], [], [], []
        scored = [r for r, _, _ in uniq if r.get("outcome") in (0, 1)]
        brier_model = fmean((r["model_probability"] - r["outcome"]) ** 2 for r in scored)
        brier_market = fmean((r["market_probability"] - r["outcome"]) ** 2 for r in scored)
        for r, fb, cb in uniq:
            mid_f = (fb["bid"] + fb["ask"]) / 2
            mid_c = (cb["bid"] + cb["ask"]) / 2
            moves.append(mid_c - mid_f)
            entry_half.append((fb["ask"] - fb["bid"]) / 2)
            close_half.append((cb["ask"] - cb["bid"]) / 2)
            fee = r["entry_fee"] + r["close_fee"]
            fees.append(fee)
            costs.append((fb["ask"] - fb["bid"]) / 2 + r["entry_fee"])
            old.append(cb["bid"] - fb["ask"] - fee)
            xs.append(r["directed_model_probability"] - mid_f)
        slope = sum(x * y for x, y in zip(xs, moves)) / sum(x * x for x in xs)
        identity = max(abs(m - e - c - f - o) for m, e, c, f, o in zip(moves, entry_half, close_half, fees, old))
        leagues = sorted({r["league"] for r, _, _ in uniq})
        mine[model, market] = {"pairs": len(uniq), "midpoint_move": fmean(moves), "entry_half_spread": fmean(entry_half),
                               "close_half_spread": fmean(close_half), "both_fees": fmean(fees), "entry_cost": fmean(costs),
                               "net": fmean(old), "slope": slope, "brier_model": brier_model, "brier_market": brier_market}
        print(
            f"{model} | {market} | leagues={','.join(leagues)} | fixtures={len(uniq)} | "
            f"mid_move={fmean(moves):+.5f} | entry_half={fmean(entry_half):.5f} | close_half={fmean(close_half):.5f} | "
            f"fees={fmean(fees):.5f} | entry_cost={fmean(costs):.5f} | old_net={fmean(old):+.5f} | "
            f"slope={slope:+.5f} | mean_abs_disagreement={fmean(abs(x) for x in xs):.4f} | "
            f"brier model={brier_model:.5f} market_midpoint={brier_market:.5f} (n={len(scored)}) | "
            f"max|move-halves-fees-old|={identity:.2e} | "
            f"moves_abs_cents={dict(sorted(Counter(round(abs(m) * 100, 2) for m in moves).items()))} | "
            f"moves_exceeding_own_cost={sum(abs(m) > e + c + f for m, e, c, f in zip(moves, entry_half, close_half, fees))}"
        )


    if published:
        groups = [g for g in json.load(open(published, encoding="utf-8"))["groups"] if g["midpoint_pairs"]]
        compared, worst = 0, 0.0
        for g in groups:
            own = mine[g["model"], g["market"]]
            theirs = {"pairs": g["midpoint_pairs"], "midpoint_move": g["midpoint_move"], "net": g["costs"]["net"]["mean"],
                      "slope": g["movement_per_percentage_point_of_disagreement"],
                      "brier_model": g["brier"]["model_probability"], "brier_market": g["brier"]["market_probability"],
                      **{k: g["costs"][k]["mean"] for k in ("entry_half_spread", "close_half_spread", "both_fees", "entry_cost")}}
            for key, value in theirs.items():
                compared += 1
                worst = max(worst, abs(value - own[key]))
        print(f"compared with the published scores.json: {len(groups)} scored cohorts, {compared} numbers, largest absolute difference {worst:.1e}; "
              f"cohorts scored here and not there: {len(set(mine) - {(g['model'], g['market']) for g in groups})}")


if __name__ == "__main__":
    main(*sys.argv[1:3])
