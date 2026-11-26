"""Pricing model for Kalshi 15-minute crypto binaries. Pure functions, standard library only.

The contract pays $1 on YES if the simple average of the index over the final L = 60 seconds
is >= the strike. Modelling the index as a driftless Brownian motion with volatility `sigma`
(std of log returns per sqrt(second)):

Before the window (tau >= L seconds to close)
    The final average, seen from now, is centred on the current price with fractional variance
        sigma^2 * ((tau - L) + L/3)
    (tau - L) is the diffusion up to the start of the window; L/3 is the variance of the time
    average of a Brownian path over a window of length L.

Inside the window (tau < L, e = L - tau seconds elapsed, running mean A)
    final = (e*A + (L-e)*R) / L, where R is the average over the remaining L-e seconds.
    YES needs R >= (L*K - e*A) / (L-e). R is centred on the current price with fractional
    variance sigma^2 * (L-e)/3, so the final average has standard deviation
        (L-e)/L * sigma * sqrt((L-e)/3)
    around (e*A + (L-e)*S) / L. The two statements are the same test; the second form is used
    because the basis noise below is naturally expressed on the final average.

Basis (we do not see the real index)
    `basis_bias` is the mean of composite/official - 1, so the strike is moved into composite
    terms (K * (1 + bias)). `basis_std` is the std of our 60s average against the official one
    and is added in quadrature. This is what keeps the model unsure when spot is within a few
    basis points of the strike, however little time is left.

Fat tails
    With `dof` set, the standardised distance is evaluated under a Student-t that is rescaled
    to unit variance, so `sigma * vol_mult` keeps its meaning as a standard deviation and `dof`
    only changes the shape (heavier tails, sharper centre). `dof=None` gives the normal.

The formulas use continuous averaging; the real index is 60 discrete one-second prints, which
changes the variance term by about half a second's worth of diffusion (immaterial).
"""
from __future__ import annotations

import math
from typing import Mapping

from .core import SETTLE_WINDOW_SECONDS

DEFAULT_DOF: float | None = 6.0      # excess kurtosis 3; typical for minute-scale crypto returns
DEFAULT_CLAMP = 0.005                # the model never claims more than 99.5% / less than 0.5%
DEFAULT_SIGMA_WEIGHTS: dict[str, float] = {"60": 0.2, "300": 0.5, "1800": 0.3}
DEFAULT_SIGMA_REQUIRED: tuple[str, ...] = ("300",)
DEFAULT_SIGMA_FLOOR = 2e-5           # per sqrt(second); about 11% annualised
TAKER_FEE_RATE = 0.07

_SQRT2 = math.sqrt(2.0)


# ---- distributions -------------------------------------------------------------------------

def norm_cdf(z: float) -> float:
    return 0.5 * math.erfc(-z / _SQRT2)


def _betacf(a: float, b: float, x: float) -> float:
    """Continued fraction for the incomplete beta function (modified Lentz)."""
    tiny = 1e-300
    qab, qap, qam = a + b, a + 1.0, a - 1.0
    c = 1.0
    d = 1.0 - qab * x / qap
    if abs(d) < tiny:
        d = tiny
    d = 1.0 / d
    h = d
    for m in range(1, 300):
        m2 = 2 * m
        aa = m * (b - m) * x / ((qam + m2) * (a + m2))
        d = 1.0 + aa * d
        if abs(d) < tiny:
            d = tiny
        c = 1.0 + aa / c
        if abs(c) < tiny:
            c = tiny
        d = 1.0 / d
        h *= d * c
        aa = -(a + m) * (qab + m) * x / ((a + m2) * (qap + m2))
        d = 1.0 + aa * d
        if abs(d) < tiny:
            d = tiny
        c = 1.0 + aa / c
        if abs(c) < tiny:
            c = tiny
        d = 1.0 / d
        delta = d * c
        h *= delta
        if abs(delta - 1.0) < 1e-13:
            break
    return h


def betainc(a: float, b: float, x: float) -> float:
    """Regularised incomplete beta function I_x(a, b)."""
    if x <= 0.0:
        return 0.0
    if x >= 1.0:
        return 1.0
    ln_front = (math.lgamma(a + b) - math.lgamma(a) - math.lgamma(b)
                + a * math.log(x) + b * math.log1p(-x))
    front = math.exp(ln_front)
    if x < (a + 1.0) / (a + b + 2.0):
        return front * _betacf(a, b, x) / a
    return 1.0 - front * _betacf(b, a, 1.0 - x) / b


def t_cdf(t: float, dof: float) -> float:
    """CDF of a standard Student-t with `dof` degrees of freedom (not variance-normalised)."""
    if dof <= 0:
        raise ValueError("dof must be positive")
    if math.isinf(t):
        return 1.0 if t > 0 else 0.0
    if dof > 1e6:
        return norm_cdf(t)
    tail = 0.5 * betainc(0.5 * dof, 0.5, dof / (dof + t * t))
    return 1.0 - tail if t > 0 else tail


# ---- the settlement average ----------------------------------------------------------------

def settle_moments(spot: float, strike: float, tau: float, sigma: float, *,
                   avg_so_far: float | None = None,
                   basis_bias: float = 0.0, basis_std: float = 0.0,
                   vol_mult: float = 1.0,
                   window: float = SETTLE_WINDOW_SECONDS) -> tuple[float, float]:
    """(d, sd): expected final average relative to the strike (fractional) and its std.

    P(YES) = P(d + sd * Z >= 0). `avg_so_far` is only used inside the window (tau < window);
    if it is missing there the current spot stands in for it.
    """
    if spot <= 0 or strike <= 0:
        raise ValueError("spot and strike must be positive")
    k = strike * (1.0 + basis_bias)          # strike expressed on our composite
    vol = max(0.0, sigma) * vol_mult
    if tau >= window:
        mean = spot
        var_time = (tau - window) + window / 3.0
        sd_path = vol * math.sqrt(var_time)
    else:
        rem = max(0.0, tau)
        e = window - rem
        a = spot if avg_so_far is None else avg_so_far
        mean = (e * a + rem * spot) / window
        sd_path = (rem / window) * vol * math.sqrt(rem / 3.0)
    d = mean / k - 1.0
    sd = math.sqrt((sd_path * spot / k) ** 2 + basis_std ** 2)
    return d, sd


def prob_yes(spot: float, strike: float, tau: float, sigma: float, *,
             avg_so_far: float | None = None,
             basis_bias: float = 0.0, basis_std: float = 0.0,
             dof: float | None = DEFAULT_DOF, vol_mult: float = 1.0,
             clamp: float = DEFAULT_CLAMP,
             window: float = SETTLE_WINDOW_SECONDS) -> float:
    """P(final `window`-second average >= strike), clamped to [clamp, 1 - clamp].

    spot        current composite price
    strike      market strike (official index terms)
    tau         seconds until the market closes; tau < window means the averaging has started
    sigma       volatility of log returns per sqrt(second)
    avg_so_far  running mean of the composite inside the window (ignored before the window)
    basis_bias  mean of composite/official - 1
    basis_std   std of composite/official - 1 for the 60s average
    dof         Student-t degrees of freedom (> 2), or None for a normal
    vol_mult    multiplier on sigma
    """
    d, sd = settle_moments(spot, strike, tau, sigma, avg_so_far=avg_so_far,
                           basis_bias=basis_bias, basis_std=basis_std,
                           vol_mult=vol_mult, window=window)
    if sd <= 0.0:
        p = 0.5 if d == 0.0 else (1.0 if d > 0.0 else 0.0)
    else:
        z = d / sd
        if dof is None:
            p = norm_cdf(z)
        else:
            if dof <= 2.0:
                raise ValueError("dof must be > 2 (the variance must exist)")
            p = t_cdf(z * math.sqrt(dof / (dof - 2.0)), dof)
    return min(1.0 - clamp, max(clamp, p))


# ---- volatility selection ------------------------------------------------------------------

def pick_sigma(sigmas: Mapping[str, float],
               weights: Mapping[str, float] | None = None,
               floor: float = DEFAULT_SIGMA_FLOOR,
               required: tuple[str, ...] | list[str] = DEFAULT_SIGMA_REQUIRED) -> float | None:
    """Blend the trailing vol estimates in `Spot.sigma` into one number, or None if warming up.

    The blend is a weighted average of VARIANCES over the lookbacks that are present
    (weights renormalised over those), then floored:
        sigma = max(floor, sqrt(sum(w_k * sigma_k^2) / sum(w_k)))
    Default weights 60s: 0.2, 300s: 0.5, 1800s: 0.3 - the 5-minute estimate anchors it, the
    1-minute one lets it react, the 30-minute one stops it collapsing in a quiet minute.
    Every key in `required` must be present with a finite, non-negative value, otherwise there
    is not enough history and the result is None (strategies skip the tick).
    """
    w = DEFAULT_SIGMA_WEIGHTS if weights is None else weights

    def ok(v) -> bool:
        return isinstance(v, (int, float)) and math.isfinite(v) and v >= 0.0

    for key in required:
        if not ok(sigmas.get(str(key))):
            return None
    num = den = 0.0
    for key, wk in w.items():
        v = sigmas.get(str(key))
        if wk > 0.0 and ok(v):
            num += wk * v * v
            den += wk
    if den <= 0.0:
        return None
    return max(floor, math.sqrt(num / den))


# ---- prices and fees -----------------------------------------------------------------------

def tick_size(price: float) -> float:
    """$0.001 below $0.10 and above $0.90, $0.01 in between."""
    return 0.001 if (price < 0.10 - 1e-9 or price > 0.90 + 1e-9) else 0.01


def floor_tick(price: float) -> float:
    """Largest valid price <= `price` (use for bids and buy limits), within [0.001, 0.999]."""
    p = min(0.999, max(0.001, price))
    if 0.10 <= p < 0.90:
        out = math.floor(p * 100.0 + 1e-6) / 100.0
    else:
        out = math.floor(p * 1000.0 + 1e-6) / 1000.0
    return round(out, 4)


def ceil_tick(price: float) -> float:
    """Smallest valid price >= `price`, within [0.001, 0.999]."""
    p = min(0.999, max(0.001, price))
    if 0.10 < p <= 0.90:
        out = math.ceil(p * 100.0 - 1e-6) / 100.0
    else:
        out = math.ceil(p * 1000.0 - 1e-6) / 1000.0
    return round(out, 4)


def tick_up(price: float) -> float:
    """Next valid price strictly above `price`."""
    return ceil_tick(price + 1e-4)


def tick_down(price: float) -> float:
    """Next valid price strictly below `price`."""
    return floor_tick(price - 1e-4)


def taker_fee_per_contract(price: float, fee_multiplier: float = 1.0,
                           rate: float = TAKER_FEE_RATE) -> float:
    """Unrounded taker fee per contract; the real fee is rounded up to the cent per order."""
    return rate * fee_multiplier * price * (1.0 - price)
