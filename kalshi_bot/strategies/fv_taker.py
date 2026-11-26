"""fv_taker: buy the side whose ask is below (shrunk) model fair value by more than fee + min_edge.

One class, two configured instances: "fv_taker" over the whole market and "fv_late" in the
final ~75 seconds where the averaging mechanics dominate.
"""
from __future__ import annotations

import math
from typing import Any

from ..core import OrderIntent, Position, Tick, taker_fee
from ..model import floor_tick, taker_fee_per_contract
from .base import BaseStrategy


class FvTaker(BaseStrategy):
    kind = "fv_taker"
    DEFAULTS: dict[str, Any] = {
        "tau_min": 60.0,          # do not enter with fewer seconds than this to close
        "tau_max": 840.0,         # do not enter with more seconds than this to close
        "min_edge": 0.02,         # required edge per contract after fees, dollars
        "market_weight": 0.75,    # 0 = pure model, 1 = pure market mid
        "kelly_fraction": 0.10,   # fraction of full Kelly staked
        "max_qty": 25.0,          # contracts per order
        "min_qty": 1.0,           # skip orders smaller than this
        "cooldown": 30.0,         # seconds between entries in one market
        "price_min": 0.10,        # only buy when the ask is inside [price_min, price_max]
        "price_max": 0.90,
        "slippage": 0.0,          # dollars above the seen ask the IOC limit may reach
    }

    def __init__(self, name: str, version: str = "1", params: dict[str, Any] | None = None):
        super().__init__(name, version, params)
        if not 0.0 <= self.params["market_weight"] <= 1.0:
            raise ValueError(f"{name}: market_weight must be in [0, 1]")
        self._last_entry: dict[str, float] = {}

    def forget(self, ticker: str) -> None:
        self._last_entry.pop(ticker, None)

    def on_tick(self, tick: Tick, pos: Position) -> list[OrderIntent]:
        P = self.params
        tau = tick.tau
        if tau < P["tau_min"] or tau > P["tau_max"] or pos.pending_qty > 0:
            return []
        ticker = tick.market.ticker
        last = self._last_entry.get(ticker)
        if last is not None and tick.ts - last < P["cooldown"]:
            return []
        sig = self.signal(tick)
        if sig is None or sig.mid is None:
            return []
        p = self.shrink(sig.p_model, sig.mid, P["market_weight"])
        mult = tick.market.fee_multiplier

        best = None   # (edge, side, ask, p_side, fee_pc)
        for side in ("yes", "no"):
            ask = tick.book.best_ask(side)
            if ask is None or ask < P["price_min"] or ask > P["price_max"]:
                continue
            p_side = p if side == "yes" else 1.0 - p
            fee_pc = taker_fee_per_contract(ask, mult)
            edge = p_side - ask - fee_pc
            if edge > P["min_edge"] and (best is None or edge > best[0]):
                best = (edge, side, ask, p_side, fee_pc)
        if best is None:
            return []
        edge, side, ask, p_side, fee_pc = best

        # Fractional Kelly on a binary bought at all-in cost c: f* = (p - c) / (1 - c).
        c = ask + fee_pc
        equity = max(0.0, pos.bankroll + min(0.0, pos.realized_pnl))
        free = max(0.0, equity - pos.open_cost)
        stake = P["kelly_fraction"] * (edge / (1.0 - c)) * equity
        room = P["max_cost_per_market"] - (pos.cost + pos.fees)
        qty = math.floor(min(stake, room, free) / c + 1e-9)
        qty = min(qty, math.floor(P["max_qty"]))
        if qty < P["min_qty"] or qty <= 0:
            return []
        # The fee is rounded up to the cent per order, which matters for small orders.
        fee = taker_fee(ask, qty, mult)
        edge = p_side - ask - fee / qty
        if edge <= P["min_edge"]:
            return []

        limit = ask
        if P["slippage"] > 0:
            # Never chase past the price where the edge would fall below min_edge.
            limit = max(ask, floor_tick(min(ask + P["slippage"], p_side - fee_pc - P["min_edge"])))
        self._last_entry[ticker] = tick.ts
        meta = self.meta(sig, p, side, edge, ask=ask, fee=fee, market_weight=P["market_weight"])
        return [OrderIntent(side=side, kind="taker", price=limit, qty=float(qty),
                            reason=f"fv edge {edge:.3f}", meta=meta)]
