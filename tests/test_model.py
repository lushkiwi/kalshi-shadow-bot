"""Pricing model: closed forms against Monte Carlo, distribution helpers, sigma selection, ticks."""
from __future__ import annotations

import math
import random
from itertools import accumulate

import pytest

from kalshi_bot.model import (ceil_tick, floor_tick, norm_cdf, pick_sigma, prob_yes, settle_moments,
                              t_cdf, taker_fee_per_contract, tick_down, tick_size, tick_up)

L = 60
N_PATHS = 10000
TOL = 0.015     # ~3 standard errors of a 10k-path estimate near p = 0.3


def mc_prob(spot, strike, tau, sigma, avg_so_far=None, basis_std=0.0, n=N_PATHS, seed=7,
            discrete=False):
    """Simulate a driftless Brownian path at 1s steps and count how often YES wins.

    discrete=False: time average by the trapezoid rule (the continuous average the formulas assume).
    discrete=True:  the plain mean of the 60 one-second prints at T-60 .. T-1, as the index does it.
    """
    rng = random.Random(seed)
    gauss = rng.gauss
    step = sigma * spot
    wins = 0
    for _ in range(n):
        if tau >= L:
            start = spot + step * math.sqrt(tau - L) * gauss(0.0, 1.0)
            path = list(accumulate((step * gauss(0.0, 1.0) for _ in range(L)), initial=start))
            if discrete:
                final = sum(path[:L]) / L
            else:
                final = (sum(path) - 0.5 * (path[0] + path[-1])) / L
        else:
            rem = int(tau)
            path = list(accumulate((step * gauss(0.0, 1.0) for _ in range(rem)), initial=spot))
            rest = (sum(path) - 0.5 * (path[0] + path[-1])) / rem
            final = ((L - rem) * avg_so_far + rem * rest) / L
        if basis_std:
            final /= 1.0 + basis_std * gauss(0.0, 1.0)     # official = composite / (1 + noise)
        wins += final >= strike
    return wins / n


# ---- Monte Carlo agreement ------------------------------------------------------------------

@pytest.mark.parametrize("tau,strike", [
    (75.0, 100.04),     # just before the window: the L/3 term is most of the variance
    (200.0, 99.92),
    (600.0, 100.15),
    (60.0, 100.03),     # exactly at the window start
])
def test_pre_window_matches_monte_carlo(tau, strike):
    sigma = 8e-5
    model = prob_yes(100.0, strike, tau, sigma, dof=None, clamp=0.0)
    assert 0.08 < model < 0.92            # a scenario where the variance formula actually matters
    assert abs(model - mc_prob(100.0, strike, tau, sigma)) < TOL


@pytest.mark.parametrize("tau,avg,strike", [
    (50.0, 100.02, 100.035),    # 10s elapsed
    (30.0, 99.97, 99.975),      # 30s elapsed
    (10.0, 100.05, 100.045),    # 50s elapsed: nearly determined by the running mean
    (45.0, 100.00, 99.98),
])
def test_in_window_matches_monte_carlo(tau, avg, strike):
    sigma = 8e-5
    model = prob_yes(100.0, strike, tau, sigma, avg_so_far=avg, dof=None, clamp=0.0)
    assert 0.05 < model < 0.95
    assert abs(model - mc_prob(100.0, strike, tau, sigma, avg_so_far=avg)) < TOL


def test_basis_noise_matches_monte_carlo():
    sigma, basis = 8e-5, 0.0004
    for tau, avg, strike in [(120.0, None, 100.05), (20.0, 100.03, 100.012)]:
        model = prob_yes(100.0, strike, tau, sigma, avg_so_far=avg, basis_std=basis, dof=None, clamp=0.0)
        mc = mc_prob(100.0, strike, tau, sigma, avg_so_far=avg, basis_std=basis)
        assert abs(model - mc) < TOL
        # and the noise really moves the answer toward 0.5
        sharp = prob_yes(100.0, strike, tau, sigma, avg_so_far=avg, basis_std=0.0, dof=None, clamp=0.0)
        assert abs(model - 0.5) < abs(sharp - 0.5)


def test_discrete_one_second_prints_are_close_to_the_continuous_formula():
    # The index averages 60 discrete prints; the formula assumes a continuous average.
    sigma = 8e-5
    for tau, strike in [(75.0, 100.04), (300.0, 99.9)]:
        model = prob_yes(100.0, strike, tau, sigma, dof=None, clamp=0.0)
        assert abs(model - mc_prob(100.0, strike, tau, sigma, discrete=True)) < 0.02


def test_window_variance_is_not_the_point_in_time_variance():
    # Guard against the classic mistake of pricing the average like the final price.
    d, sd = settle_moments(100.0, 100.0, 60.0, 1e-4)
    assert sd == pytest.approx(1e-4 * math.sqrt(20.0))
    d, sd = settle_moments(100.0, 100.0, 30.0, 1e-4, avg_so_far=100.0)
    assert sd == pytest.approx(0.5 * 1e-4 * math.sqrt(10.0))
    d, sd = settle_moments(100.0, 100.0, 900.0, 1e-4)
    assert sd == pytest.approx(1e-4 * math.sqrt(840.0 + 20.0))


# ---- shape, symmetry, edge cases ------------------------------------------------------------

def test_in_window_equals_required_remaining_average_form():
    # P(remaining average >= (L*K - e*A) / (L - e)), the form in the spec.
    spot, strike, sigma, tau, avg = 100.0, 100.03, 9e-5, 24.0, 100.06
    e = L - tau
    need = (L * strike - e * avg) / (L - e)
    z = (spot - need) / (spot * sigma * math.sqrt((L - e) / 3.0))
    assert prob_yes(spot, strike, tau, sigma, avg_so_far=avg, dof=None, clamp=0.0) == pytest.approx(
        norm_cdf(z), abs=2e-4)


def test_monotonic_and_symmetric():
    sigma = 8e-5
    ps = [prob_yes(100.0 + x, 100.0, 300.0, sigma) for x in (-0.3, -0.1, 0.0, 0.1, 0.3)]
    assert ps == sorted(ps)
    assert ps[2] == pytest.approx(0.5)
    assert ps[1] + ps[3] == pytest.approx(1.0, abs=1e-3)
    # more time or more vol pulls toward 0.5
    assert prob_yes(100.1, 100.0, 600.0, sigma) < prob_yes(100.1, 100.0, 120.0, sigma)
    assert prob_yes(100.1, 100.0, 300.0, sigma, vol_mult=2.0) < prob_yes(100.1, 100.0, 300.0, sigma)


def test_clamp_and_determined_outcomes():
    assert prob_yes(110.0, 100.0, 300.0, 8e-5) == 0.995
    assert prob_yes(90.0, 100.0, 300.0, 8e-5, clamp=0.01) == 0.01
    # window finished, no basis noise: decided by the running mean alone
    assert prob_yes(99.0, 100.0, 0.0, 8e-5, avg_so_far=100.01, clamp=0.0) == 1.0
    assert prob_yes(101.0, 100.0, 0.0, 8e-5, avg_so_far=99.99, clamp=0.0) == 0.0
    # ... but with basis noise a 1bp lead is far from certain
    p = prob_yes(100.01, 100.0, 0.5, 8e-5, avg_so_far=100.01, basis_std=0.0003, dof=None)
    assert 0.55 < p < 0.70
    with pytest.raises(ValueError):
        prob_yes(100.0, 100.0, 300.0, 8e-5, dof=2.0)
    with pytest.raises(ValueError):
        prob_yes(100.0, 0.0, 300.0, 8e-5)


def test_basis_bias_shifts_the_strike():
    # Composite reads 5bp above the index: a composite 5bp above the strike is really at the money.
    assert prob_yes(100.05, 100.0, 300.0, 8e-5, basis_bias=0.0005) == pytest.approx(0.5, abs=1e-6)
    assert prob_yes(100.0, 100.0, 300.0, 8e-5, basis_bias=0.0005) < 0.5


def test_student_t_cdf_known_values():
    assert t_cdf(2.015, 5) == pytest.approx(0.95, abs=2e-4)
    assert t_cdf(1.812, 10) == pytest.approx(0.95, abs=2e-4)
    assert t_cdf(-2.447, 6) == pytest.approx(0.025, abs=2e-4)
    assert t_cdf(1.0, 1) == pytest.approx(0.75, abs=1e-9)          # Cauchy
    assert t_cdf(0.0, 4) == pytest.approx(0.5)
    x = 1.3                                                        # dof=2 has a closed form
    assert t_cdf(x, 2) == pytest.approx(0.5 + x / (2 * math.sqrt(2 + x * x)), abs=1e-10)
    for z in (-3.0, -1.0, 0.3, 2.5):
        assert t_cdf(z, 1e5) == pytest.approx(norm_cdf(z), abs=1e-4)
        assert t_cdf(z, 7) + t_cdf(-z, 7) == pytest.approx(1.0, abs=1e-12)


def test_fat_tails_are_variance_matched():
    sigma = 8e-5
    # far from the strike the t model is less sure than the normal ...
    far_t = prob_yes(100.9, 100.0, 300.0, sigma, dof=6, clamp=0.0)
    far_n = prob_yes(100.9, 100.0, 300.0, sigma, dof=None, clamp=0.0)
    assert far_t < far_n
    # ... near it, slightly surer (same variance, more mass in the centre)
    near_t = prob_yes(100.07, 100.0, 300.0, sigma, dof=6, clamp=0.0)
    near_n = prob_yes(100.07, 100.0, 300.0, sigma, dof=None, clamp=0.0)
    assert near_n < near_t < near_n + 0.04
    # variance of the rescaled t is 1: check by numeric integration of z^2 dF
    dof, scale = 6.0, math.sqrt(6.0 / 4.0)
    grid = [i * 0.01 for i in range(-6000, 6001)]
    cdf = [t_cdf(z * scale, dof) for z in grid]
    var = sum(((a + b) / 2) ** 2 * (cb - ca) for a, b, ca, cb in zip(grid, grid[1:], cdf, cdf[1:]))
    assert var == pytest.approx(1.0, abs=0.01)


# ---- sigma selection ------------------------------------------------------------------------

def test_pick_sigma_blend_and_warmup():
    s = {"60": 1e-4, "300": 8e-5, "1800": 6e-5}
    want = math.sqrt(0.2 * 1e-8 + 0.5 * 64e-10 + 0.3 * 36e-10)
    assert pick_sigma(s) == pytest.approx(want)
    # missing optional lookbacks: weights renormalise over what is there
    assert pick_sigma({"300": 8e-5}) == pytest.approx(8e-5)
    assert pick_sigma({"60": 1e-4, "300": 8e-5}) == pytest.approx(
        math.sqrt((0.2 * 1e-8 + 0.5 * 64e-10) / 0.7))
    # not enough history: the required 5-minute estimate is missing or unusable
    assert pick_sigma({}) is None
    assert pick_sigma({"60": 1e-4}) is None
    assert pick_sigma({"60": 1e-4, "300": float("nan")}) is None
    assert pick_sigma({"300": -1.0}) is None
    assert pick_sigma({"60": 1e-4}, required=()) == pytest.approx(1e-4)
    assert pick_sigma({"1800": 5e-5}, weights={"60": 1.0}, required=()) is None


def test_pick_sigma_floor_and_custom_weights():
    assert pick_sigma({"300": 1e-6}) == 2e-5
    assert pick_sigma({"300": 0.0}, floor=3e-5) == 3e-5
    assert pick_sigma({"60": 2e-4, "300": 1e-4}, weights={"60": 1.0, "300": 0.0}) == pytest.approx(2e-4)


# ---- ticks and fees -------------------------------------------------------------------------

def test_tick_rounding():
    assert tick_size(0.05) == 0.001 and tick_size(0.95) == 0.001
    assert tick_size(0.10) == 0.01 and tick_size(0.50) == 0.01 and tick_size(0.90) == 0.01
    assert floor_tick(0.5049) == 0.50 and ceil_tick(0.5049) == 0.51
    assert floor_tick(0.0957) == 0.095 and ceil_tick(0.0951) == 0.096
    assert floor_tick(0.9057) == 0.905 and ceil_tick(0.9051) == 0.906
    assert floor_tick(0.105) == 0.10 and ceil_tick(0.895) == 0.90
    assert floor_tick(0.57) == 0.57 and ceil_tick(0.57) == 0.57       # float-safe on valid prices
    assert floor_tick(1.5) == 0.999 and floor_tick(-1.0) == 0.001
    assert tick_up(0.90) == 0.901 and tick_down(0.90) == 0.89
    assert tick_up(0.10) == 0.11 and tick_down(0.10) == 0.099
    assert tick_up(0.50) == 0.51 and tick_down(0.50) == 0.49
    for cents in range(1, 100):
        p = cents / 100.0
        assert floor_tick(p) == pytest.approx(p) and ceil_tick(p) == pytest.approx(p)


def test_fee_per_contract():
    assert taker_fee_per_contract(0.5) == pytest.approx(0.0175)
    assert taker_fee_per_contract(0.9) == pytest.approx(0.0063)
    assert taker_fee_per_contract(0.5, fee_multiplier=2.0) == pytest.approx(0.035)
