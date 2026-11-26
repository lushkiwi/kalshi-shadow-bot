"""Deliberately dumb control strategies.

random_taker    coin-flip side at pre-drawn random times, small fixed size. It has no edge by
                construction, so its P&L per contract measures the pure cost of trading
                (half-spread + taker fee) under the shadow fill model.
favorite_taker  buys the favourite when its ask sits in a band late in the market. Tests the
                favourite/longshot bias: if favourites win more often than their price implies,
                this makes money despite knowing nothing.

Both go through the same input-health gate as the model strategies and record the model's
probability in meta, so their trades are comparable with the fv strategies' trades.
"""
from __future__ import annotations

from typing import Any

from ..core import OrderIntent, Position, Side, Tick, taker_fee
from .base import BaseStrategy


class RandomTaker(BaseStrategy):
    kind = "random_taker"
    DEFAULTS: dict[str, Any] = {
        "entries_per_market": 2,   # entry times drawn uniformly in [tau_min, tau_max] per market
        "qty": 10.0,               # contracts per entry
        "tau_min": 30.0,
        "tau_max": 870.0,
        "price_min": 0.05,         # skip the entry if the chosen side's ask is outside the band
        "price_max": 0.95,
        "seed": 1,                 # with instance name + ticker, fixes the schedule and the sides
    }

    def __init__(self, name: str, version: str = "1", params: dict[str, Any] | None = None):
        super().__init__(name, version, params)
        # ticker -> list of (entry_tau, side) still to fire, latest entry_tau first
        self._plan: dict[str, list[tuple[float, Side]]] = {}

    def forget(self, ticker: str) -> None:
        self._plan.pop(ticker, None)

    def _plan_for(self, ticker: str, first_tau: float) -> list[tuple[float, Side]]:
        plan = self._plan.get(ticker)
        if plan is None:
            P = self.params
            rng = self.rng_for(ticker)
            drawn = [(rng.uniform(P["tau_min"], P["tau_max"]), "yes" if rng.random() < 0.5 else "no")
                     for _ in range(int(P["entries_per_market"]))]
            # Entries scheduled before we first saw this market are dropped, not fired late in a burst.
            plan = sorted((e for e in drawn if e[0] <= first_tau + 2.0), reverse=True)
            self._plan[ticker] = plan
        return plan

    def on_tick(self, tick: Tick, pos: Position) -> list[OrderIntent]:
        P = self.params
        tau = tick.tau
        if tau <= 0:
            return []
        plan = self._plan_for(tick.market.ticker, tau)
        if not plan or plan[0][0] < tau:
            return []                       # next entry time not reached yet
        if tau < P["tau_min"]:
            plan.clear()                    # too late for anything left
            return []
        if pos.pending_qty > 0:
            return []
        sig = self.signal(tick)
        if sig is None:
            return []                       # inputs unhealthy: wait for the next tick
        _, side = plan.pop(0)
        ask = tick.book.best_ask(side)
        if ask is None or ask < P["price_min"] or ask > P["price_max"]:
            return []                       # entry consumed without trading
        qty = float(P["qty"])
        fee = taker_fee(ask, qty, tick.market.fee_multiplier)
        p = sig.p_model
        edge = (p if side == "yes" else 1.0 - p) - ask - fee / qty
        meta = self.meta(sig, p, side, edge, ask=ask, fee=fee)
        return [OrderIntent(side=side, kind="taker", price=ask, qty=qty, reason="random", meta=meta)]


class FavoriteTaker(BaseStrategy):
    kind = "favorite_taker"
    DEFAULTS: dict[str, Any] = {
        "price_lo": 0.85,              # buy the favourite when its ask is inside [price_lo, price_hi]
        "price_hi": 0.97,
        "tau_min": 60.0,
        "tau_max": 300.0,
        "qty": 10.0,                   # contracts per entry
        "max_entries_per_market": 1,
        "cooldown": 60.0,              # seconds between entries in one market
    }

    def __init__(self, name: str, version: str = "1", params: dict[str, Any] | None = None):
        super().__init__(name, version, params)
        self._entries: dict[str, tuple[int, float]] = {}   # ticker -> (count, last entry ts)

    def forget(self, ticker: str) -> None:
        self._entries.pop(ticker, None)

    def on_tick(self, tick: Tick, pos: Position) -> list[OrderIntent]:
        P = self.params
        tau = tick.tau
        if tau < P["tau_min"] or tau > P["tau_max"] or pos.pending_qty > 0:
            return []
        ticker = tick.market.ticker
        count, last = self._entries.get(ticker, (0, float("-inf")))
        # pos.n_fills covers a restart mid-market: do not re-enter a market we already hold.
        if max(count, pos.n_fills) >= P["max_entries_per_market"] or tick.ts - last < P["cooldown"]:
            return []
        sig = self.signal(tick)
        if sig is None or sig.mid is None or sig.mid == 0.5:
            return []
        side: Side = "yes" if sig.mid > 0.5 else "no"
        ask = tick.book.best_ask(side)
        if ask is None or ask < P["price_lo"] or ask > P["price_hi"]:
            return []
        qty = float(P["qty"])
        fee = taker_fee(ask, qty, tick.market.fee_multiplier)
        p = sig.p_model
        edge = (p if side == "yes" else 1.0 - p) - ask - fee / qty
        self._entries[ticker] = (count + 1, tick.ts)
        meta = self.meta(sig, p, side, edge, ask=ask, fee=fee)
        return [OrderIntent(side=side, kind="taker", price=ask, qty=qty, reason="favorite", meta=meta)]
