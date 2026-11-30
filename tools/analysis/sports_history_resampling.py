"""UTC-week block bootstrap for the two preregistered historical market studies."""

import math
from collections import defaultdict
from functools import lru_cache
from random import Random

from tools.analysis.sports_forward_scores import AUDIT

SEED = 20261130
DRAWS = 10000
MIN_WEEKS = 8


def quantile(values, fraction):
    """Linearly interpolated percentile of sorted data (Hyndman–Fan type 7)."""
    index = fraction * (len(values) - 1)
    lo = math.floor(index)
    return values[lo] + (values[math.ceil(index)] - values[lo]) * (index - lo)


@lru_cache(maxsize=12)
def week_draws(n, draws):
    rng = Random(SEED)
    return tuple(tuple(rng.choices(range(n), k=n)) for _ in range(draws))


def uncertainty(weeks, values, draws):
    valid = sorted(v for v in values if v is not None and math.isfinite(v))
    result = {"weeks": weeks, "draws": draws, "valid_draws": len(valid), "interval_95": None}
    if weeks < MIN_WEEKS:
        return result | {"status": "fewer_than_eight_weeks"}
    if len(valid) != draws:
        return result | {"status": "some_week_resamples_unidentifiable"}
    return result | {"status": "estimated", "interval_95": [quantile(valid, q) for q in (0.025, 0.975)]}


def mean_summary(items, draws=DRAWS):
    """Mean per observation, keeping all directions of a fixture in its kickoff week."""
    grouped = defaultdict(list)
    for week, value in items:
        grouped[week].append(value)
    totals = [(math.fsum(grouped[w]), len(grouped[w])) for w in sorted(grouped)]
    total = sum(count for _, count in totals)
    means = []
    if len(totals) >= MIN_WEEKS:
        sums, counts = zip(*totals)
        for sample in week_draws(len(totals), draws):
            means.append(sum(sums[w] for w in sample) / sum(counts[w] for w in sample))
    return {
        "n": total,
        "mean": math.fsum(s for s, _ in totals) / total if total else None,
        **uncertainty(len(totals), means, draws),
    }


def fit_logistic(points, weights):
    """Unpenalized weighted logistic MLE; singular or separated fits return None."""
    if not points or not any(weights):
        return None
    width = len(points[0][0])
    beta = [0.0] * width
    for _ in range(70):
        gradient = [0.0] * width
        hess = [[0.0] * width for _ in range(width)]
        for (x, count, successes), weight in zip(points, weights, strict=True):
            if not weight:
                continue
            z = max(-40, min(40, sum(a * b for a, b in zip(x, beta, strict=True))))
            p = 1 / (1 + math.exp(-z))
            diff = weight * (successes - count * p)
            h = weight * count * p * (1 - p)
            for i in range(width):
                gradient[i] += x[i] * diff
                for j in range(width):
                    hess[i][j] += x[i] * x[j] * h
        # The solver can return a spurious zero step from a numerically singular
        # Hessian when the score is already zero (for example two identical predictors).
        scale = max(abs(hess[i][i]) for i in range(width))
        triangular = [row[:] for row in hess]
        for col in range(width):
            pivot = triangular[col][col]
            if pivot <= 1e-12 * scale:
                return None
            for i in range(col + 1, width):
                factor = triangular[i][col] / pivot
                for j in range(col + 1, width):
                    triangular[i][j] -= factor * triangular[col][j]
        try:
            step = AUDIT["solve"](hess, gradient)
        except (ValueError, ZeroDivisionError, OverflowError):
            return None
        size = max(map(abs, step))
        if not math.isfinite(size):
            return None
        if size < 1e-8 and max(map(abs, beta)) < 100:
            return beta
        beta = [b + v * min(1, 5 / size) for b, v in zip(beta, step, strict=True)]
    return None


def _numpy_fits(np, points, membership, samples, weeks):
    """Refit each bootstrap sample. Batched normal equations keep allocations bounded."""
    design = np.array([row[0] for row in points], dtype=float)
    counts = np.array([row[1] for row in points], dtype=float)
    wins = np.array([row[2] for row in points], dtype=float)
    width = design.shape[1]
    outer = (design[:, :, None] * design[:, None, :]).reshape(len(design), -1)
    membership = np.array(membership)
    results = []
    for begin in range(0, len(samples), 48):
        picks = samples[begin : begin + 48]
        multiplicities = np.array([np.bincount(s, minlength=weeks) for s in picks])
        w = multiplicities[:, membership]
        betas = np.zeros((len(w), width))
        result = [None] * len(w)
        remaining = np.arange(len(w))
        for _ in range(70):
            if not remaining.size:
                break
            b = betas[remaining]
            weights = w[remaining]
            prob = 1 / (1 + np.exp(-np.clip(b @ design.T, -40, 40)))
            gradient = (weights * (wins - counts * prob)) @ design
            hess = ((weights * counts * prob * (1 - prob)) @ outer).reshape(-1, width, width)
            eig = np.linalg.eigvalsh(hess)
            keep = eig[:, 0] > 1e-12 * eig[:, -1]
            remaining = remaining[keep]
            if not remaining.size:
                break
            step = np.linalg.solve(hess[keep], gradient[keep, :, None])[:, :, 0]
            sizes = np.max(np.abs(step), axis=1)
            finished = sizes < 1e-8
            for i in remaining[finished]:
                if np.max(np.abs(betas[i])) < 100:
                    result[i] = betas[i].tolist()
            ids = remaining[~finished]
            if ids.size:
                betas[ids] += step[~finished] * np.minimum(1, 5 / sizes[~finished])[:, None]
            remaining = ids
        results.extend(result)
    return results


def coefficients(observations, names, *, interval, draws=DRAWS):
    """Fit an intercept and one market logit per named source; discard boundary rows."""
    grouped = defaultdict(lambda: [0, 0])
    boundaries = 0
    for week, probabilities, outcome in observations:
        if any(not 0 < p < 1 for p in probabilities):
            boundaries += 1
            continue
        x = (1.0, *(math.log(p / (1 - p)) for p in probabilities))
        group = grouped[week, x]
        group[0] += 1
        group[1] += outcome
    weeks = sorted({week for week, _ in grouped})
    ids = {week: i for i, week in enumerate(weeks)}
    points = [(x, *grouped[week, x]) for week, x in sorted(grouped)]
    member = [ids[week] for week, _ in sorted(grouped)]
    estimate = fit_logistic(points, [1] * len(points))
    fits = []
    if interval and estimate is not None and len(weeks) >= MIN_WEEKS:
        samples = week_draws(len(weeks), draws)
        try:
            import numpy as np
        except ImportError:
            for sample in samples:
                mult = [sample.count(i) for i in range(len(weeks))]
                fits.append(fit_logistic(points, [mult[i] for i in member]))
        else:
            fits = _numpy_fits(np, points, member, samples, len(weeks))
    coefficients_by_name = {}
    for i, name in enumerate(("intercept", *names)):
        entry = {"estimate": None if estimate is None else estimate[i]}
        if interval:
            entry.update(uncertainty(len(weeks), [b[i] if b is not None else None for b in fits], draws))
        coefficients_by_name[name] = entry
    return {
        "fitted_rows": sum(n for _, n, _ in points),
        "boundary_rows": boundaries,
        "fit": "identified" if estimate is not None else "unidentifiable",
        "coefficients": coefficients_by_name,
    }
