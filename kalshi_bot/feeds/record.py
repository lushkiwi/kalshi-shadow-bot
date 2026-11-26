"""Tick <-> row codec and the DB writer shared by LiveSource (write) and ReplaySource (read).

Everything that decides what a stored tick looks like lives here, so that what replay rebuilds
is by construction what live emitted.
"""
from __future__ import annotations

import json
import math
import sqlite3
from dataclasses import replace
from typing import Iterable

from kalshi_bot.core import Basis, Book, MarketInfo, SettleWindow, Settlement, Spot, Tick, Trade

# A market's strike is the previous market's settlement value, which Kalshi publishes several
# seconds after the new market has opened (measured: result at ~+8 s, floor_strike at ~+11 s).
# So the first ticks of a market carry strike=None. To let replay reproduce exactly which ticks
# those were without an extra column, the strike becomes visible by a rule both sides apply:
#
#   visible from  min(settled_ts of the previous market in the series, open_ts + 30 s)
#   or from the start if the previous market is not in the `markets` table at all
#
# (the previous market is the one in the same series whose close_ts equals this open_ts).
STRIKE_REVEAL_TIMEOUT = 30.0


def strike_visible_from(open_ts: float, prev_known: bool, prev_settled_ts: float | None) -> float:
    if not prev_known:
        return -math.inf
    limit = open_ts + STRIKE_REVEAL_TIMEOUT
    return limit if prev_settled_ts is None else min(prev_settled_ts, limit)


def _dumps(x) -> str:
    return json.dumps(x, separators=(",", ":"))


TICK_COLUMNS = ("ts, ticker, book_ts, yes_bids, no_bids, spot_ts, spot, n_sources, sources, sigma, ret, "
                "win_elapsed, win_avg, win_n, basis_bias, basis_std, basis_n, trades")
TICK_INSERT = f"INSERT OR REPLACE INTO ticks ({TICK_COLUMNS}) VALUES ({','.join('?' * 18)})"


def tick_to_row(t: Tick) -> tuple:
    return (
        t.ts, t.market.ticker,
        t.book.ts, _dumps(t.book.yes_bids), _dumps(t.book.no_bids),
        t.spot.ts, t.spot.price, t.spot.n_sources, _dumps(t.spot.sources), _dumps(t.spot.sigma), _dumps(t.spot.ret),
        t.window.elapsed, t.window.avg_so_far, t.window.n,
        t.basis.bias, t.basis.std, t.basis.n,
        _dumps([(x.ts, x.yes_price, x.count, x.taker_side) for x in t.trades]),
    )


def _levels(s: str) -> tuple:
    return tuple((p, q) for p, q in json.loads(s)) if s != "[]" else ()


def row_to_tick(r, market: MarketInfo) -> Tick:
    """`r` is a row selected with TICK_COLUMNS (index access, so tuples and sqlite3.Row both work)."""
    trades = r[17]
    return Tick(
        ts=r[0],
        market=market,
        book=Book(ts=r[2], yes_bids=_levels(r[3]), no_bids=_levels(r[4])),
        spot=Spot(ts=r[5], price=r[6], n_sources=r[7], sources=json.loads(r[8]),
                  sigma=json.loads(r[9]), ret=json.loads(r[10])),
        window=SettleWindow(elapsed=r[11], avg_so_far=r[12], n=r[13]),
        basis=Basis(bias=r[14], std=r[15], n=r[16]),
        trades=tuple(Trade(ts=a, yes_price=b, count=c, taker_side=d) for a, b, c, d in json.loads(trades))
        if trades != "[]" else (),
    )


MARKET_COLUMNS = ("ticker, series, asset, open_ts, close_ts, strike, fee_type, fee_multiplier, "
                  "result, expiration_value, our_value, settled_ts")


def row_to_market(r) -> MarketInfo:
    return MarketInfo(ticker=r[0], series=r[1], asset=r[2], open_ts=r[3], close_ts=r[4], strike=r[5],
                      fee_type=r[6], fee_multiplier=r[7])


def row_to_settlement(r) -> Settlement:
    return Settlement(ts=r[11], market=row_to_market(r), result=r[8], expiration_value=r[9], our_value=r[10])


class Recorder:
    """Buffers tick rows and writes markets / heartbeats. Call `flush()` every second or two."""

    def __init__(self, store):
        self.store = store
        self._ticks: list[tuple] = []
        self._dirty = False
        self.ticks_written = 0

    def market(self, m: MarketInfo) -> None:
        """Insert or refresh the static fields; never touches the settlement columns."""
        self.store.execute(
            "INSERT INTO markets (ticker, series, asset, open_ts, close_ts, strike, fee_type, fee_multiplier) "
            "VALUES (?,?,?,?,?,?,?,?) ON CONFLICT(ticker) DO UPDATE SET "
            "series=excluded.series, asset=excluded.asset, open_ts=excluded.open_ts, close_ts=excluded.close_ts, "
            "strike=COALESCE(excluded.strike, markets.strike), fee_type=excluded.fee_type, "
            "fee_multiplier=excluded.fee_multiplier",
            (m.ticker, m.series, m.asset, m.open_ts, m.close_ts, m.strike, m.fee_type, m.fee_multiplier))
        self._dirty = True

    def our_value(self, ticker: str, value: float | None) -> None:
        """Stored the moment the window closes, so it survives a restart before settlement."""
        self.store.execute("UPDATE markets SET our_value=? WHERE ticker=?", (value, ticker))
        self._dirty = True

    def settlement(self, s: Settlement) -> None:
        self.market(s.market)
        self.store.execute(
            "UPDATE markets SET result=?, expiration_value=?, our_value=?, settled_ts=? WHERE ticker=?",
            (s.result, s.expiration_value, s.our_value, s.ts, s.market.ticker))
        self._dirty = True

    def tick(self, t: Tick) -> None:
        self._ticks.append(tick_to_row(t))

    def heartbeat(self, ts: float, component: str, ok: bool, detail: str = "") -> None:
        self.store.execute("INSERT OR REPLACE INTO heartbeats (ts, component, ok, detail) VALUES (?,?,?,?)",
                           (ts, component, 1 if ok else 0, detail))
        self._dirty = True

    def flush(self) -> int:
        n = len(self._ticks)
        if n:
            self.store.executemany(TICK_INSERT, self._ticks)
            self._ticks = []
            self.ticks_written += n
        if n or self._dirty:
            self.store.commit()
            self._dirty = False
        return n


def load_markets(store) -> dict[str, sqlite3.Row]:
    return {r[0]: r for r in store.query(f"SELECT {MARKET_COLUMNS} FROM markets")}


def hide_strike(m: MarketInfo) -> MarketInfo:
    return m if m.strike is None else replace(m, strike=None)


def chunks(xs: list, n: int) -> Iterable[list]:
    for i in range(0, len(xs), n):
        yield xs[i:i + n]
