"""fv_maker: rest bids on both sides at fair value minus a margin.

Each tick it returns the full quote set it wants (at most one bid per side); returning nothing
makes the broker cancel whatever is resting. It never crosses the book, never bids above
fair - margin (- inventory skew), and by default only joins the best bid rather than improving.
"""
from __future__ import annotations

import math
from typing import Any

from ..core import OrderIntent, Position, Tick, maker_fee
from ..model import floor_tick, tick_down, tick_up
from .base import BaseStrategy


class FvMaker(BaseStrategy):
    kind = "fv_maker"
    DEFAULTS: dict[str, Any] = {
        "tau_min": 120.0,         # stop quoting (cancel) with fewer seconds than this to close
        "tau_max": 840.0,         # start quoting once fewer seconds than this remain
        "margin": 0.01,           # bid no higher than fair value minus this, dollars
        "inv_skew": 0.005,        # quote shift at full inventory (lower on the long side, higher on the other)
        "market_weight": 0.75,    # 0 = pure model, 1 = pure market mid
        "quote_qty": 10.0,        # contracts per quote
        "max_inventory": 30.0,    # max net contracts (|yes - no|) per market
        "improve": False,         # True: may bid one tick above the best bid; False: join only
        "requote_band": 0.01,     # keep an existing quote (and its queue spot) if within this of target
        "price_min": 0.10,        # only quote bids inside [price_min, price_max]
        "price_max": 0.90,
    }

    def __init__(self, name: str, version: str = "1", params: dict[str, Any] | None = None):
        super().__init__(name, version, params)
        P = self.params
        if not 0.0 <= P["market_weight"] <= 1.0:
            raise ValueError(f"{name}: market_weight must be in [0, 1]")
        if P["inv_skew"] > P["margin"]:
            raise ValueError(f"{name}: inv_skew must not exceed margin (quotes would lose their edge)")
        if P["max_inventory"] <= 0 or P["quote_qty"] <= 0:
            raise ValueError(f"{name}: max_inventory and quote_qty must be positive")

    def on_tick(self, tick: Tick, pos: Position) -> list[OrderIntent]:
        P = self.params
        tau = tick.tau
        if tau < P["tau_min"] or tau > P["tau_max"]:
            return []
        sig = self.signal(tick)
        if sig is None or sig.mid is None:
            return []      # stale or missing inputs: pull every quote
        p = self.shrink(sig.p_model, sig.mid, P["market_weight"])
        m = tick.market
        net = pos.yes_qty - pos.no_qty
        budget = P["max_cost_per_market"] - (pos.cost + pos.fees)
        resting = {side: price for side, price, _ in pos.resting}

        out: list[OrderIntent] = []
        for side in ("yes", "no"):
            fair = p if side == "yes" else 1.0 - p
            inv = net if side == "yes" else -net           # inventory already on this side
            if inv >= P["max_inventory"]:
                continue
            shift = P["inv_skew"] * max(-1.0, min(1.0, inv / P["max_inventory"]))
            target = floor_tick(fair - P["margin"] - shift)   # the most we are willing to bid
            best_bid = tick.book.best_bid(side)
            best_ask = tick.book.best_ask(side)

            price = target
            if best_bid is not None:
                top = tick_up(best_bid) if P["improve"] else best_bid
                price = min(price, top)        # behind the book if target < best bid
            if best_ask is not None and price >= best_ask - 1e-9:
                price = tick_down(best_ask)    # never cross
            old = resting.get(side)
            if (old is not None and old <= target + 1e-9 and abs(price - old) <= P["requote_band"] + 1e-9
                    and (best_ask is None or old < best_ask - 1e-9)):
                price = old                    # still has its edge: keep the queue position
            if price < P["price_min"] or price > P["price_max"]:
                continue
            qty = math.floor(min(P["quote_qty"], P["max_inventory"] - inv, budget / price) + 1e-9)
            if qty < 1:
                continue
            budget -= qty * price
            fee_pc = maker_fee(price, qty, m.fee_type, m.fee_multiplier) / qty
            edge = fair - price - fee_pc
            meta = self.meta(sig, p, side, edge, target=target, best_bid=best_bid,
                             best_ask=best_ask, inventory=net, market_weight=P["market_weight"])
            out.append(OrderIntent(side=side, kind="maker", price=price, qty=float(qty),
                                   reason=f"fv quote edge {edge:.3f}", meta=meta))
        return out
