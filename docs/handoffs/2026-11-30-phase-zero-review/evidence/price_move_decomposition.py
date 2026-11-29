#!/usr/bin/env python3
"""Decompose the registered fee-net price-move score into movement, entry spread and fees.

Reads the frozen per-fixture forward inputs published by the project team and
uses only the Python standard library.  For every row that carries a price
pair the registered score is

    close_bid - entry_ask - entry_fee - close_fee

The row also carries the two-sided mid of the chosen side at entry
(directed_market_probability, or market_probability in the European files), so
the entry bid is 2 * mid - entry_ask and

    registered = (close_bid - entry_bid) - (entry_ask - entry_bid) - fees
                  movement, bid to bid     entry spread            two fees

The first term is the only one that depends on the model.  The other two are
paid by every purchase that is sold again before the game, whatever the model
says.  With both sides of the closing book the same identity reads
registered = (closing mid - entry mid) - (entry spread + closing spread) / 2 - fees;
the two forms coincide when the spread is the same in both windows.  The rows
publish the closing bid of the chosen side only, so the script uses the first
form and, where a row also carries the home side's quotes, reports the closing
spread so that the reader can see whether the two forms differ in this sample.

Printed per registered group and per model over all leagues: the mean of each
term, a week-block bootstrap interval for the movement term, how often the price
moved towards the model, the movement per unit of disagreement (least squares
through the origin, which does not depend on which side is called "chosen"),
and the score a forecaster would get who always picked the side whose price rises.

Usage: python3 -I price_move_decomposition.py <forward-inputs.json> [more.json ...]
"""
from __future__ import annotations

import json
import random
import sys
from collections import defaultdict
from datetime import datetime
from statistics import fmean, pstdev


def week_of(row):
    return datetime.fromisoformat(row["kickoff"].replace("Z", "+00:00")).isocalendar()[:2]


def block_interval(values_by_week, draws=4000, seed=20261130):
    weeks = sorted(values_by_week)
    if len(weeks) < 2:
        return None
    rng = random.Random(seed)
    means = []
    for _ in range(draws):
        sample = [values_by_week[w] for w in rng.choices(weeks, k=len(weeks))]
        flat = [v for block in sample for v in block]
        means.append(fmean(flat))
    means.sort()
    return means[int(0.025 * (draws - 1))], means[int(0.975 * (draws - 1))]


def main(paths):
    groups = defaultdict(list)
    seen = set()
    for path in paths:
        with open(path, encoding="utf-8") as handle:
            document = json.load(handle)
        for row in document["rows"]:
            if row.get("entry_ask") is None or row.get("close_bid") is None:
                continue
            mid = row.get("directed_market_probability")
            if mid is None:
                mid = row.get("market_probability")
            if mid is None:
                continue
            key = (row["league"], row["market"], row["model"], row["fixture_id"])
            if key in seen:
                continue
            seen.add(key)
            groups[key[:3]].append((row, mid))
            groups[("ALL-LEAGUES", row["market"], row["model"])].append((row, mid))
    header = ("group", "n", "registered", "movement", "spread", "fees", "movement_ci95",
              "hold_ask_entry_fee", "share_moving_toward_model", "perfect_foresight_registered",
              "perfect_foresight_hold")
    print("\t".join(header))
    for key in sorted(groups):
        rows = groups[key]
        registered, movement, spread, fees, hold = [], [], [], [], []
        best_registered, best_hold, fee_error = [], [], 0.0
        toward = 0
        by_week = defaultdict(list)
        for row, mid in rows:
            ask, bid_close = row["entry_ask"], row["close_bid"]
            bid_entry = 2 * mid - ask
            move = bid_close - bid_entry
            both_fees = row["entry_fee"] + row["close_fee"]
            registered.append(bid_close - ask - both_fees)
            movement.append(move)
            spread.append(ask - bid_entry)
            fees.append(both_fees)
            # Entry at the ask plus the entry fee, marked at the closing mid
            # under the assumption that the closing spread equals the entry spread.
            hold.append((bid_close + (ask - bid_entry) / 2) - ask - row["entry_fee"])
            toward += move > 1e-12
            by_week[week_of(row)].append(move)
            # Upper bound: a forecaster who always picks the side whose price rises.
            # In a two-outcome market the other side moves by the same amount with the
            # opposite sign, and pays the same spread and (to first order) the same fees.
            best_registered.append(abs(move) - (ask - bid_entry) - both_fees)
            best_hold.append(abs(move) - (ask - bid_entry) / 2 - row["entry_fee"])
            rate = row.get("entry_fee_rate")
            if rate is not None:
                fee_error = max(fee_error, abs(row["entry_fee"] - rate * ask * (1 - ask)))
        interval = block_interval(by_week)
        shown = "one week only" if interval is None else f"{interval[0]:+.5f}..{interval[1]:+.5f}"
        print("\t".join((
            "/".join(key), str(len(rows)), f"{fmean(registered):+.5f}", f"{fmean(movement):+.5f}",
            f"{fmean(spread):.5f}", f"{fmean(fees):.5f}", shown, f"{fmean(hold):+.5f}",
            f"{toward} toward, {sum(abs(m) <= 1e-12 for m in movement)} unchanged, "
            f"{sum(m < -1e-12 for m in movement)} away",
            f"{fmean(best_registered):+.5f}", f"{fmean(best_hold):+.5f}",
        )))
        gaps = [(row.get("directed_model_probability") or row["model_probability"]) - mid for row, mid in rows]
        sxx = sum(g * g for g in gaps)
        if len(rows) >= 3 and sxx > 0:
            # Least squares through the origin: movement = slope * disagreement.  A slope near 1
            # would mean the price closes the whole gap towards the model before kick-off; a slope
            # near 0 means it ignores the model.  Flipping the side flips both variables, so the
            # slope is the same whichever side is taken as the reference.
            slope = sum(g * m for g, m in zip(gaps, movement)) / sxx
            resid = [m - slope * g for g, m in zip(gaps, movement)]
            se = (sum(r * r for r in resid) / (len(rows) - 1) / sxx) ** 0.5
            print(f"#   mean disagreement (model - market mid, chosen side) {fmean(gaps):.5f}; "
                  f"movement per unit of disagreement {slope:+.4f} (se {se:.4f})")
        both = [(row, mid) for row, mid in rows
                if row.get("direction") == "away" and row.get("fixed_home_price_diagnostic")]
        if both:
            closing = [1 - row["fixed_home_price_diagnostic"]["close_bid"] - row["close_bid"] for row, _ in both]
            entry = [row["entry_ask"] - (1 - row["fixed_home_price_diagnostic"]["entry_ask"]) for row, _ in both]
            print(f"#   rows that also carry the other side's quotes: {len(both)}; entry spread "
                  f"{min(entry):.4f}..{max(entry):.4f}, closing spread {min(closing):.4f}..{max(closing):.4f}")
        print(f"#   mean absolute movement {fmean(abs(m) for m in movement):.5f}; "
              f"largest |entry_fee - rate*ask*(1-ask)| {fee_error:.2e}")
        print(f"#   movement sd per fixture {pstdev(movement):.5f}; "
              f"registered = movement - spread - fees: "
              f"{fmean(movement):+.5f} - {fmean(spread):.5f} - {fmean(fees):.5f} = "
              f"{fmean(movement) - fmean(spread) - fmean(fees):+.5f}")


def distribution(paths):
    """One line per fixture and market over all inputs: how far the price moved, against the cost."""
    seen, moves, costs = set(), [], []
    for path in paths:
        with open(path, encoding="utf-8") as handle:
            document = json.load(handle)
        for row in document["rows"]:
            if row.get("entry_ask") is None or row.get("close_bid") is None:
                continue
            mid = row.get("directed_market_probability")
            if mid is None:
                mid = row.get("market_probability")
            key = (row["league"], row["market"], row["fixture_id"])
            if mid is None or key in seen:
                continue
            seen.add(key)
            bid_entry = 2 * mid - row["entry_ask"]
            moves.append(abs(row["close_bid"] - bid_entry))
            costs.append((row["entry_ask"] - bid_entry) + row["entry_fee"] + row["close_fee"])
    counts = defaultdict(int)
    for move in moves:
        counts[round(move * 100)] += 1
    print(f"# distinct fixture-market pairs over all inputs: {len(moves)}; "
          f"absolute movement in cents -> fixtures: {dict(sorted(counts.items()))}; "
          f"smallest spread-plus-two-fees cost {min(costs):.4f}; "
          f"fixtures whose movement exceeds their own cost: {sum(m > c for m, c in zip(moves, costs))}")


if __name__ == "__main__":
    if len(sys.argv) < 2:
        raise SystemExit(__doc__)
    main(sys.argv[1:])
    distribution(sys.argv[1:])
