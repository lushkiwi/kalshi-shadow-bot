"""Pure-Python statistics used by kalshi_bot.report (standard library only).

Everything here is deterministic: the bootstrap takes an explicit seed.
"""
from __future__ import annotations

import math
import random
from typing import Iterable, Sequence


def mean(xs: Sequence[float]) -> float | None:
    return sum(xs) / len(xs) if xs else None


def stdev(xs: Sequence[float]) -> float | None:
    """Sample standard deviation (n-1). None with fewer than 2 points."""
    n = len(xs)
    if n < 2:
        return None
    m = sum(xs) / n
    return math.sqrt(sum((x - m) ** 2 for x in xs) / (n - 1))


def quantile(sorted_xs: Sequence[float], q: float) -> float | None:
    """Linear-interpolated quantile of an already sorted sequence."""
    n = len(sorted_xs)
    if n == 0:
        return None
    if n == 1:
        return sorted_xs[0]
    pos = min(max(q, 0.0), 1.0) * (n - 1)
    lo = int(math.floor(pos))
    hi = min(lo + 1, n - 1)
    return sorted_xs[lo] + (sorted_xs[hi] - sorted_xs[lo]) * (pos - lo)


def median(xs: Sequence[float]) -> float | None:
    return quantile(sorted(xs), 0.5)


def mad(xs: Sequence[float]) -> float | None:
    """Median absolute deviation from the median (raw, not scaled to sigma)."""
    med = median(xs)
    if med is None:
        return None
    return median([abs(x - med) for x in xs])


def _betacf(a: float, b: float, x: float) -> float:
    fpmin = 1e-300
    qab, qap, qam = a + b, a + 1.0, a - 1.0
    c = 1.0
    d = 1.0 - qab * x / qap
    if abs(d) < fpmin:
        d = fpmin
    d = 1.0 / d
    h = d
    for m in range(1, 500):
        m2 = 2 * m
        aa = m * (b - m) * x / ((qam + m2) * (a + m2))
        d = 1.0 + aa * d
        if abs(d) < fpmin:
            d = fpmin
        c = 1.0 + aa / c
        if abs(c) < fpmin:
            c = fpmin
        d = 1.0 / d
        h *= d * c
        aa = -(a + m) * (qab + m) * x / ((a + m2) * (qap + m2))
        d = 1.0 + aa * d
        if abs(d) < fpmin:
            d = fpmin
        c = 1.0 + aa / c
        if abs(c) < fpmin:
            c = fpmin
        d = 1.0 / d
        delta = d * c
        h *= delta
        if abs(delta - 1.0) < 3e-14:
            break
    return h


def betai(a: float, b: float, x: float) -> float:
    """Regularized incomplete beta function I_x(a, b)."""
    if x <= 0.0:
        return 0.0
    if x >= 1.0:
        return 1.0
    bt = math.exp(math.lgamma(a + b) - math.lgamma(a) - math.lgamma(b)
                  + a * math.log(x) + b * math.log(1.0 - x))
    if x < (a + 1.0) / (a + b + 2.0):
        return bt * _betacf(a, b, x) / a
    return 1.0 - bt * _betacf(b, a, 1.0 - x) / b


def t_two_sided_p(t: float | None, df: float) -> float | None:
    """Two-sided p-value of a Student t statistic with `df` degrees of freedom."""
    if t is None or df <= 0 or math.isnan(t):
        return None
    if math.isinf(t):
        return 0.0
    return min(1.0, max(0.0, betai(df / 2.0, 0.5, df / (df + t * t))))


def one_sample(xs: Sequence[float]) -> dict:
    """Mean, sample sd, standard error, t-stat and two-sided p of H0: mean == 0.

    `xs` must already be independent units (here: P&L per 15-minute window).
    t and p are None when they cannot be computed (n < 2 or zero variance).
    """
    n = len(xs)
    out = {"n": n, "mean": None, "sd": None, "se": None, "t": None, "p": None}
    if n == 0:
        return out
    m = sum(xs) / n
    out["mean"] = m
    sd = stdev(xs)
    if sd is None:
        return out
    out["sd"] = sd
    se = sd / math.sqrt(n)
    out["se"] = se
    if se > 0:
        out["t"] = m / se
        out["p"] = t_two_sided_p(out["t"], n - 1)
    return out


def bootstrap_mean_ci(xs: Sequence[float], n_boot: int = 2000, seed: int = 20261126,
                      alpha: float = 0.05, max_draws: int = 4_000_000) -> tuple[float | None, float | None, int]:
    """Percentile bootstrap CI for the mean of `xs`, resampling whole units with replacement.

    Returns (lo, hi, resamples_used). The resample count is reduced for very long inputs so
    the cost stays bounded (never below 400).
    """
    n = len(xs)
    if n < 2:
        return None, None, 0
    b = n_boot if n * n_boot <= max_draws else max(400, max_draws // n)
    rng = random.Random(seed)
    choices = rng.choices
    xs = list(xs)
    means = sorted(sum(choices(xs, k=n)) / n for _ in range(b))
    return quantile(means, alpha / 2.0), quantile(means, 1.0 - alpha / 2.0), b


def clustered_mean(clusters: Iterable[tuple[float, float]]) -> dict:
    """Mean of per-observation values with a cluster-robust standard error.

    `clusters` yields (sum of values, number of observations) per cluster. The estimate is
    sum(S)/sum(n); the variance is the linearised (ratio-estimator) cluster-robust variance
    G/(G-1) * sum((S_g - n_g*mean)^2) / N^2.
    """
    cl = [(float(s), float(c)) for s, c in clusters if c > 0]
    g = len(cl)
    n = sum(c for _, c in cl)
    out = {"clusters": g, "n": n, "mean": None, "se": None, "t": None}
    if n <= 0:
        return out
    m = sum(s for s, _ in cl) / n
    out["mean"] = m
    if g < 2:
        return out
    var = g / (g - 1.0) * sum((s - c * m) ** 2 for s, c in cl) / (n * n)
    se = math.sqrt(var)
    out["se"] = se
    if se > 0:
        out["t"] = m / se
    return out


def max_drawdown(pnls: Iterable[float]) -> float:
    """Largest peak-to-trough fall of the cumulative sum (>= 0). The peak starts at 0."""
    cum = peak = mdd = 0.0
    for x in pnls:
        cum += x
        if cum > peak:
            peak = cum
        elif peak - cum > mdd:
            mdd = peak - cum
    return mdd


def pearson(xs: Sequence[float], ys: Sequence[float]) -> float | None:
    n = len(xs)
    if n < 3 or n != len(ys):
        return None
    mx, my = sum(xs) / n, sum(ys) / n
    sxx = sum((x - mx) ** 2 for x in xs)
    syy = sum((y - my) ** 2 for y in ys)
    if sxx <= 0 or syy <= 0:
        return None
    return sum((x - mx) * (y - my) for x, y in zip(xs, ys)) / math.sqrt(sxx * syy)
