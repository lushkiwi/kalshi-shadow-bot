"""Shared contract for the Kalshi 15-minute crypto shadow-trading bot.

Every module (feeds, model, strategies, shadow broker, replay, report) talks through the
types in this file. Changing a type here means changing every module, so keep it stable.

Conventions
- Time: epoch seconds (float, UTC) everywhere.
- Prices: dollars per contract in [0, 1]. A YES contract pays $1 if the market resolves yes.
- Quantities: contracts (float; Kalshi supports fractional contracts).
- Vol (`sigma`): standard deviation of log returns per sqrt(second).
- SHADOW ONLY: nothing in this package may send an order to Kalshi.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any, Literal, Protocol, runtime_checkable

Side = Literal["yes", "no"]
Level = tuple[float, float]  # (price, size)

SETTLE_WINDOW_SECONDS = 60.0  # settlement value = simple average of the last 60 one-second BRTI prints


def other(side: Side) -> Side:
    return "no" if side == "yes" else "yes"


@dataclass(frozen=True)
class MarketInfo:
    ticker: str            # e.g. KXBTC15M-26NOV260145-45
    series: str            # e.g. KXBTC15M
    asset: str             # e.g. BTC
    open_ts: float
    close_ts: float
    strike: float | None   # Kalshi `floor_strike`: YES wins if settle average >= strike. None until known.
    fee_type: str = "quadratic"
    fee_multiplier: float = 1.0


@dataclass(frozen=True)
class Book:
    """Kalshi order book. Kalshi only publishes bids; the YES ask is 1 - best NO bid."""
    ts: float                                  # local time the book was received
    yes_bids: tuple[Level, ...] = ()           # best (highest price) first
    no_bids: tuple[Level, ...] = ()            # best (highest price) first

    def bids(self, side: Side) -> tuple[Level, ...]:
        return self.yes_bids if side == "yes" else self.no_bids

    def asks(self, side: Side) -> tuple[Level, ...]:
        """Levels you can BUY `side` at, cheapest first."""
        return tuple((round(1.0 - p, 4), s) for p, s in self.bids(other(side)))

    def best_bid(self, side: Side) -> float | None:
        b = self.bids(side)
        return b[0][0] if b else None

    def best_ask(self, side: Side) -> float | None:
        a = self.asks(side)
        return a[0][0] if a else None

    @property
    def mid(self) -> float | None:
        """YES mid price, or None if either side of the book is empty."""
        b, a = self.best_bid("yes"), self.best_ask("yes")
        return None if b is None or a is None else (a + b) / 2.0


@dataclass(frozen=True)
class Spot:
    """Our real-time estimate of the CF Benchmarks index for the asset (composite of exchange mids)."""
    ts: float                                   # time of the freshest input
    price: float                                # composite price
    n_sources: int                              # exchanges contributing (fresh) to `price`
    sources: dict[str, float] = field(default_factory=dict)   # exchange -> mid
    sigma: dict[str, float] = field(default_factory=dict)     # lookback seconds (str) -> vol per sqrt(second)
    ret: dict[str, float] = field(default_factory=dict)       # lookback seconds (str) -> trailing log return


@dataclass(frozen=True)
class SettleWindow:
    """State of the final-60s averaging window for a market, measured on our composite."""
    elapsed: float = 0.0            # seconds into the window, 0 if it has not started, max 60
    avg_so_far: float | None = None  # mean of composite 1s samples inside the window so far
    n: int = 0                       # samples in avg_so_far


@dataclass(frozen=True)
class Basis:
    """How our composite compares to the real BRTI, learned from past settlements.

    For each settled market we compare our own 60s average with Kalshi's `expiration_value`.
    bias/std are fractional (composite/brti - 1).
    """
    bias: float = 0.0
    std: float = 0.0003   # prior: 3 bps until measured
    n: int = 0


@dataclass(frozen=True)
class Trade:
    """A public Kalshi print."""
    ts: float
    yes_price: float
    count: float
    taker_side: Side   # outcome side the taker bought


@dataclass(frozen=True)
class Tick:
    """Everything a strategy may look at for one market at one instant (~1 Hz per market)."""
    ts: float
    market: MarketInfo
    book: Book
    spot: Spot
    window: SettleWindow
    basis: Basis
    trades: tuple[Trade, ...] = ()   # prints for this market since the previous tick

    @property
    def tau(self) -> float:
        """Seconds until the market closes."""
        return self.market.close_ts - self.ts


@dataclass(frozen=True)
class Settlement:
    ts: float
    market: MarketInfo
    result: Side
    expiration_value: float | None   # the official BRTI 60s average
    our_value: float | None = None   # our composite's 60s average over the same window, if recorded


Event = Tick | Settlement


@dataclass(frozen=True)
class OrderIntent:
    """What a strategy wants. Buy-only: to reduce a YES position, buy NO (Kalshi nets them).

    kind="taker": immediate-or-cancel buy of `side`, paying at most `price`.
    kind="maker": a resting bid for `side` at `price`. Maker intents are a full quote set:
        each tick the strategy returns every quote it wants resting in that market, and the
        broker cancels anything not re-stated. Re-stating the same (side, price) keeps queue
        position; `qty` is the total size wanted at that level.
    """
    side: Side
    kind: Literal["taker", "maker"]
    price: float
    qty: float
    reason: str = ""
    meta: dict[str, Any] = field(default_factory=dict)   # model p, edge, sigma, ... saved for analysis


@dataclass
class Position:
    """A strategy's holdings in one market, plus strategy-wide totals for risk limits."""
    yes_qty: float = 0.0
    no_qty: float = 0.0
    cost: float = 0.0             # dollars paid for contracts in this market (ex fees)
    fees: float = 0.0             # fees paid in this market
    n_fills: int = 0
    last_fill_ts: float | None = None
    pending_qty: float = 0.0      # taker qty submitted in this market, not yet filled or cancelled
    resting: tuple[tuple[Side, float, float], ...] = ()   # (side, price, remaining qty) maker quotes
    # strategy-wide
    open_cost: float = 0.0        # dollars (cost + fees) tied up in unsettled markets
    realized_pnl: float = 0.0     # settled P&L net of fees, since inception of this strategy id
    bankroll: float = 0.0         # configured starting bankroll


@runtime_checkable
class Strategy(Protocol):
    name: str        # instance name from config, e.g. "fv_taker"
    version: str     # bump whenever logic or params change so results stay attributable
    params: dict[str, Any]

    def on_tick(self, tick: Tick, pos: Position) -> list[OrderIntent]: ...

    def on_settle(self, s: Settlement) -> None: ...


def taker_fee(price: float, qty: float, fee_multiplier: float = 1.0, rate: float = 0.07) -> float:
    """Kalshi quadratic taker fee in dollars: rate * mult * qty * p * (1-p), rounded UP to the cent.

    Rounding up per order is the conservative reading of the fee schedule.
    """
    if qty <= 0:
        return 0.0
    raw = rate * fee_multiplier * qty * price * (1.0 - price)
    return math.ceil(raw * 100.0 - 1e-9) / 100.0


def maker_fee(price: float, qty: float, fee_type: str = "quadratic", fee_multiplier: float = 1.0,
              rate: float = 0.0175) -> float:
    """Maker fee: zero unless the series is `quadratic_with_maker_fees`."""
    if qty <= 0 or fee_type != "quadratic_with_maker_fees":
        return 0.0
    raw = rate * fee_multiplier * qty * price * (1.0 - price)
    return math.ceil(raw * 100.0 - 1e-9) / 100.0
