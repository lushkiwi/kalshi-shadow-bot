"""Shared plumbing for shadow strategies: params, input-health gating, the model call, meta.

Every strategy (including the dumb controls) goes through `BaseStrategy.signal`, so they all
trade only when the same inputs are healthy and every order carries the same analysis keys.
"""
from __future__ import annotations

import hashlib
import random
from dataclasses import dataclass
from typing import Any

from ..core import SETTLE_WINDOW_SECONDS, OrderIntent, Position, Settlement, Side, Tick
from ..model import (DEFAULT_CLAMP, DEFAULT_DOF, DEFAULT_SIGMA_FLOOR, DEFAULT_SIGMA_WEIGHTS,
                     pick_sigma, prob_yes)

# Params every kind accepts. `bankroll` and `max_cost_per_market` are also read by the broker.
COMMON_DEFAULTS: dict[str, Any] = {
    "bankroll": 1000.0,             # starting bankroll for this strategy, dollars
    "max_cost_per_market": 25.0,    # cap on cost + fees per market, dollars
    "max_spot_age": 3.0,            # skip if the freshest spot input is older than this (s)
    "max_book_age": 3.0,            # skip if the Kalshi book is older than this (s)
    "min_sources": 2,               # skip if fewer exchanges feed the composite
    "sigma_weights": dict(DEFAULT_SIGMA_WEIGHTS),   # variance-blend weights by lookback seconds
    "sigma_required": ["300"],      # lookbacks that must exist before we trust the vol
    "sigma_floor": DEFAULT_SIGMA_FLOOR,
    "vol_mult": 1.0,                # multiplier on the blended sigma
    "dof": DEFAULT_DOF,             # Student-t dof (> 2); 0 or negative means normal
    "basis_std_floor": 0.00015,     # never assume the composite tracks the index better than 1.5bp
    "p_clamp": DEFAULT_CLAMP,       # model probability is kept inside [p_clamp, 1 - p_clamp]
    "min_window_coverage": 0.5,     # inside the window, need samples for this share of elapsed secs
}

REQUIRED_META = ("p", "p_side", "edge", "mid", "spot", "strike", "sigma", "tau")


@dataclass(frozen=True)
class Signal:
    """Model view of one tick."""
    p_model: float          # model P(YES), before any shrink toward the market
    sigma: float            # blended vol actually used (before vol_mult)
    tau: float
    spot: float
    strike: float
    mid: float | None       # YES mid, None if the book is one-sided


class BaseStrategy:
    kind: str = ""
    DEFAULTS: dict[str, Any] = {}

    def __init__(self, name: str, version: str = "1", params: dict[str, Any] | None = None):
        defaults = {**COMMON_DEFAULTS, **self.DEFAULTS}
        given = dict(params or {})
        unknown = sorted(set(given) - set(defaults))
        if unknown:
            raise ValueError(f"strategy {name!r} (kind {self.kind!r}): unknown params {unknown}; "
                             f"known: {sorted(defaults)}")
        self.name = name
        self.version = str(version)
        self.params: dict[str, Any] = {**defaults, **given}
        self.params["sigma_weights"] = {str(k): float(v)
                                        for k, v in dict(self.params["sigma_weights"]).items()}
        self.params["sigma_required"] = [str(k) for k in self.params["sigma_required"]]
        self._sigma_required = tuple(self.params["sigma_required"])
        dof = self.params["dof"]
        self._dof = float(dof) if dof and dof > 0 else None
        if self._dof is not None and self._dof <= 2.0:
            raise ValueError(f"strategy {name!r}: dof must be > 2 (or 0 for a normal)")

    # -- protocol ---------------------------------------------------------------------------
    def on_tick(self, tick: Tick, pos: Position) -> list[OrderIntent]:   # pragma: no cover
        raise NotImplementedError

    def on_settle(self, s: Settlement) -> None:
        self.forget(s.market.ticker)

    def forget(self, ticker: str) -> None:
        """Drop per-market state. Subclasses with state override this."""

    # -- shared helpers ---------------------------------------------------------------------
    def signal(self, tick: Tick) -> Signal | None:
        """Model inputs for this tick, or None when anything it depends on is missing or stale."""
        P = self.params
        m = tick.market
        tau = m.close_ts - tick.ts
        if m.strike is None or m.strike <= 0 or tau <= 0:
            return None
        spot = tick.spot
        if spot.price <= 0 or spot.n_sources < P["min_sources"]:
            return None
        if tick.ts - spot.ts > P["max_spot_age"] or tick.ts - tick.book.ts > P["max_book_age"]:
            return None
        sigma = pick_sigma(spot.sigma, P["sigma_weights"], P["sigma_floor"], self._sigma_required)
        if sigma is None:
            return None
        avg = None
        if tau < SETTLE_WINDOW_SECONDS:
            elapsed = SETTLE_WINDOW_SECONDS - tau
            w = tick.window
            have = w.avg_so_far is not None and w.n > 0
            # The window mean is built from 1s samples; if we hold far fewer samples than
            # seconds elapsed (e.g. the bot started mid-window) the mean is not the real one.
            if have and w.n >= P["min_window_coverage"] * elapsed - 1.0:
                avg = w.avg_so_far
            elif elapsed > 3.0:
                return None      # deep in the window without a trustworthy running mean
        p = prob_yes(spot.price, m.strike, tau, sigma, avg_so_far=avg,
                     basis_bias=tick.basis.bias,
                     basis_std=max(tick.basis.std, P["basis_std_floor"]),
                     dof=self._dof, vol_mult=P["vol_mult"], clamp=P["p_clamp"])
        return Signal(p_model=p, sigma=sigma, tau=tau, spot=spot.price, strike=m.strike,
                      mid=tick.book.mid)

    @staticmethod
    def shrink(p_model: float, mid: float, market_weight: float) -> float:
        """Pull the model toward the market mid: the market is usually right."""
        return (1.0 - market_weight) * p_model + market_weight * mid

    @staticmethod
    def meta(sig: Signal, p: float, side: Side, edge: float, **extra: Any) -> dict[str, Any]:
        """The analysis keys the report depends on, plus anything strategy-specific.

        p       probability of YES the decision was based on (after any shrink to the market)
        p_side  probability that the side we are buying wins
        edge    expected value per contract after fees, dollars
        """
        out: dict[str, Any] = {
            "p": round(p, 5),
            "p_side": round(p if side == "yes" else 1.0 - p, 5),
            "edge": round(edge, 5),
            "mid": None if sig.mid is None else round(sig.mid, 5),
            "spot": sig.spot,
            "strike": sig.strike,
            "sigma": sig.sigma,
            "tau": round(sig.tau, 3),
            "p_model": round(sig.p_model, 5),
        }
        out.update(extra)
        return out

    def rng_for(self, ticker: str) -> random.Random:
        """Deterministic RNG from params['seed'] + instance name + ticker (stable across runs)."""
        key = f"{self.params.get('seed', 0)}|{self.name}|{ticker}".encode()
        return random.Random(int.from_bytes(hashlib.sha256(key).digest()[:8], "big"))
