"""Conditional market/model information and realized per-share edge for paper research."""

from collections import Counter, defaultdict
from datetime import UTC, datetime
from math import ceil, exp, floor, isfinite, log
from random import Random
from statistics import fmean

from . import gates


def kickoff_week(kickoff):
    time = datetime.fromisoformat(kickoff) if isinstance(kickoff, str) else kickoff
    if time.utcoffset() is None:
        raise ValueError("kickoff requires an explicit offset")
    return time.astimezone(UTC).strftime("%G-W%V")


def percentile(values, q):
    index = (len(values) - 1) * q
    return values[floor(index)] + (values[ceil(index)] - values[floor(index)]) * (index % 1)


def interval(values):
    ordered = sorted(values)
    return [percentile(ordered, q) for q in (0.025, 0.975)] if ordered else None


def _features(row):
    market, model = row["market"], row["model"]
    if (len(market) != len(model) or len(market) < 2
            or any(not isfinite(p) or not 0 < p <= 1 for p in market)
            or any(not isfinite(p) or not 0 <= p <= 1 for p in model)
            or not 0 <= row["outcome"] < len(market) or sum(model) <= 0):
        raise ValueError("Invalid conditional probability observation")
    # Subtracting a constant within a fixture leaves its softmax unchanged.
    model_total = sum(model)
    columns = [(log(q), log(min(1 - 1e-6, max(1e-6, p / model_total))))
               for q, p in zip(market, model, strict=True)]
    return columns, columns[row["outcome"]]


def _fit(blocks, weights):
    """Newton steps for the two coefficients of a conditional multinomial logit."""
    market, model = 1.0, 0.0
    for _ in range(50):
        gx = gy = xx = xy = yy = 0.0
        for block, count in weights.items():
            for features, (obs_x, obs_y) in blocks[block]:
                logits = [market * x + model * y for x, y in features]
                offset = max(logits)
                probs = [exp(s - offset) for s in logits]
                total = sum(probs)
                ex = ey = exx = exy = eyy = 0.0
                for mass, (x, y) in zip(probs, features):
                    p = mass / total
                    ex += p * x
                    ey += p * y
                    exx += p * x * x
                    exy += p * x * y
                    eyy += p * y * y
                gx += count * (obs_x - ex)
                gy += count * (obs_y - ey)
                xx += count * (exx - ex * ex)
                xy += count * (exy - ex * ey)
                yy += count * (eyy - ey * ey)
        det = xx * yy - xy * xy
        if det <= 1e-12 * max(1, abs(xx * yy)):
            return None
        dx, dy = (yy * gx - xy * gy) / det, (xx * gy - xy * gx) / det
        step_scale = max(1.0, abs(dx) / 4, abs(dy) / 4)
        market += dx / step_scale
        model += dy / step_scale
        if max(abs(dx), abs(dy)) < 1e-8:
            return (market, model)
    return None


def information(rows, draws=400):
    blocks = defaultdict(list)
    for row in rows:
        blocks[row["block"]].append(_features(row))
    names = sorted(blocks)
    point = _fit(blocks, dict.fromkeys(names, 1)) if blocks else None
    samples = []
    if point is not None and len(names) > 1:
        rng = Random(17)
        for _ in range(draws):
            fit = _fit(blocks, Counter(rng.choices(names, k=len(names))))
            if fit is not None:
                samples.append(fit)
    return {"fixtures": len(rows), "blocks": len(names), "draws": draws, "seed": 17,
            "valid_draws": len(samples), "status": "estimated" if point else "unidentifiable",
            **{name: {"estimate": point[i] if point else None,
                      "interval_95": interval([p[i] for p in samples]) if len(samples) == draws else None}
               for i, name in enumerate(("market", "model"))}}


def week_mean(items, blocks, draws=4000):
    groups = {w: [0.0, 0] for w in sorted(set(blocks))}
    for block, value in items:
        groups[block][0] += value
        groups[block][1] += 1
    n = sum(count for _, count in groups.values())
    selected_blocks = sum(count > 0 for _, count in groups.values())
    means = []
    if selected_blocks >= 2:
        rng = Random(13)
        totals = list(groups.values())
        for _ in range(draws):
            chosen = rng.choices(totals, k=len(totals))
            count = sum(x[1] for x in chosen)
            if count:
                means.append(sum(x[0] for x in chosen) / count)
    complete = selected_blocks >= 2 and draws > 0 and len(means) == draws
    status = ("estimated" if complete else "insufficient_selected_weeks" if selected_blocks < 2
              else "incomplete_bootstrap")
    return {"n": n, "mean": sum(x[0] for x in groups.values()) / n if n else None,
            "interval_95": interval(means) if complete else None, "blocks": len(groups),
            "selected_blocks": selected_blocks, "interval_status": status, "valid_draws": len(means), "seed": 13}


def edges(rows):
    for r in rows:
        rates = r.get("fee_rates", [gates.FEE_RATE_SPORTS] * len(r["entry"]))
        for i, (entry, p, rate) in enumerate(zip(r["entry"], r.get("raw", r["model"]), rates, strict=True)):
            if entry is None or not gates.ENTRY_WINDOW[0] <= entry <= gates.ENTRY_WINDOW[1]:
                continue
            if not isfinite(rate) or rate < 0:
                raise ValueError("Invalid per-share fee rate")
            fee = gates.fee_cost(entry, rate)
            payout = r["payouts"][i] if "payouts" in r else int(i == r["outcome"])
            yield {"block": r["block"], "direction": i, "entry": entry,
                   "claimed": p - entry - fee, "realized": payout - entry - fee}


def realization(rows, *, draws=4000):
    bets = list(edges(rows))
    blocks = {r["block"] for r in rows}
    primary = gates.GATES["exec_edge_min"]

    def summary(selected):
        realized = week_mean([(b["block"], 100*b["realized"]) for b in selected], blocks, draws)
        return {"bets": len(selected), "claimed_cents": fmean(100*b["claimed"] for b in selected) if selected else None,
                "realized_cents": realized["mean"], "realized_ci95_cents": realized["interval_95"],
                "selected_blocks": realized["selected_blocks"], "interval_status": realized["interval_status"],
                "valid_draws": realized["valid_draws"]}
    selected = [b for b in bets if b["claimed"] >= primary]
    bands = [(gates.ENTRY_WINDOW[0], 0.30), (0.30, 0.45), (0.45, 0.55), (0.55, gates.ENTRY_WINDOW[1])]
    return {"primary": summary(selected), "bootstrap_seed": 13, "bootstrap_draws": draws,
            "by_minimum_net_edge": {str(t): summary([b for b in bets if b["claimed"] >= t])
                                    for t in (0.03, primary, 0.08)},
            "by_entry_price": [{"lower": lo, "upper": hi, **summary([b for b in selected if lo <= b["entry"]
                              and (b["entry"] < hi or b["entry"] == hi == gates.ENTRY_WINDOW[1])])} for lo, hi in bands]}


def tables(rows):
    return {"information": information(rows), "realization": realization(rows)}
