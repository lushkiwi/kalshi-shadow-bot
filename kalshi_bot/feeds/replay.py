"""Replay recorded ticks and settlements in the order live produced them.

    for ev in ReplaySource(store, start_ts, end_ts, tickers).events(): ...

Ticks are rebuilt from `ticks` + `markets` exactly as LiveSource emitted them (same codec, same
strike-visibility rule), ordered by (ts, ticker). Each settled market yields one Settlement at
its `settled_ts`, placed before any tick with the same or a later timestamp, which is where live
put it. Rows are read in bounded chunks by keyset pagination, so memory stays flat and no cursor
is held open across the consumer's own writes to the same database.
"""
from __future__ import annotations

from typing import Iterable, Iterator

from kalshi_bot.core import Event, MarketInfo, Settlement
from kalshi_bot.feeds.record import (TICK_COLUMNS, hide_strike, load_markets, row_to_market, row_to_settlement,
                                     row_to_tick, strike_visible_from)

CHUNK = 5000


class ReplaySource:
    def __init__(self, store, start_ts: float | None = None, end_ts: float | None = None,
                 tickers: Iterable[str] | None = None):
        self.store = store
        self.start_ts = start_ts
        self.end_ts = end_ts
        self.tickers = sorted(set(tickers)) if tickers is not None else None

    def events(self) -> Iterator[Event]:
        rows = load_markets(self.store)
        by_close = {(r[1], r[4]): r for r in rows.values()}          # (series, close_ts) -> row
        full: dict[str, MarketInfo] = {}
        hidden: dict[str, MarketInfo] = {}
        visible_from: dict[str, float] = {}
        for tk, r in rows.items():
            m = full[tk] = row_to_market(r)
            hidden[tk] = hide_strike(m)
            prev = by_close.get((m.series, m.open_ts))
            visible_from[tk] = strike_visible_from(m.open_ts, prev is not None, prev[11] if prev is not None else None)

        lo = float("-inf") if self.start_ts is None else self.start_ts
        hi = float("inf") if self.end_ts is None else self.end_ts
        wanted = set(self.tickers) if self.tickers is not None else None
        settlements: list[Settlement] = sorted(
            (row_to_settlement(r) for tk, r in rows.items()
             if r[8] is not None and r[11] is not None and lo <= r[11] <= hi and (wanted is None or tk in wanted)),
            key=lambda s: (s.ts, s.market.ticker))
        si, ns = 0, len(settlements)

        for r in self._tick_rows(lo, hi):
            ts, tk = r[0], r[1]
            while si < ns and settlements[si].ts <= ts:
                yield settlements[si]
                si += 1
            market = full.get(tk)
            if market is None:
                continue        # a tick whose market row is gone cannot be rebuilt
            if ts < visible_from[tk]:
                market = hidden[tk]
            yield row_to_tick(r, market)
        while si < ns:
            yield settlements[si]
            si += 1

    def _tick_rows(self, lo: float, hi: float) -> Iterator[tuple]:
        """Rows in (ts, ticker) order. The ticks_ts index on a WITHOUT ROWID table is (ts, ticker),
        so each chunk is one index range scan."""
        where = "ts <= ?"
        tail: list = [hi]
        if self.tickers is not None:
            if not self.tickers:
                return
            where += f" AND ticker IN ({','.join('?' * len(self.tickers))})"
            tail += self.tickers
        sql_first = f"SELECT {TICK_COLUMNS} FROM ticks WHERE ts >= ? AND {where} ORDER BY ts, ticker LIMIT {CHUNK}"
        sql_next = (f"SELECT {TICK_COLUMNS} FROM ticks WHERE (ts, ticker) > (?, ?) AND {where} "
                    f"ORDER BY ts, ticker LIMIT {CHUNK}")
        db = self.store.db
        chunk = db.execute(sql_first, [lo, *tail]).fetchall()
        while chunk:
            yield from chunk
            if len(chunk) < CHUNK:
                return
            last = chunk[-1]
            chunk = db.execute(sql_next, [last[0], last[1], *tail]).fetchall()
