"""Shadow broker: turns OrderIntents into simulated orders and fills. SHADOW ONLY - no network.

The fill model is meant to be honest about us being slow (1 Hz polling against professional
market makers). Summary of the rules, all enforced here:

Takers (immediate-or-cancel buys)
  * A decision made on tick t can only fill against a LATER book: one whose `book.ts` is
    >= t + latency and newer than the book the decision saw. Never the decision book.
  * It gets exactly one attempt, on the first such book: walk the ask levels up to the limit
    price taking at most `participation` x displayed size per level. Whatever does not fill
    is gone (status 'missed' if nothing filled, 'partial' otherwise).
  * If no usable book shows up within `max_fill_delay` seconds after t + latency, or the
    market closes first, the order is 'cancelled' (a data gap, not a market miss).
  * Fee: core.taker_fee per price level, each rounded up to the cent.

Makers (resting bids; the intents of a tick are the full quote set for that strategy+market)
  * A new quote is live only from t + latency. A quote that stops being re-stated stays
    fillable for `latency` seconds after the cancel decision (the cancel is in flight) -
    this is where stale quotes get picked off.
  * Fills come from public prints: a bid on side S at price P fills when a taker sold S
    (bought the other side) strictly through P - always, up to the print size - or exactly
    at P only once the displayed size that was ahead of us at P when we joined has traded.
    Cancels ahead of us never advance our queue position.
  * Additionally (`maker_cross_fill`, on by default): if a later book offers S at or below
    our bid, the bid is filled in full at its price. Without this a stale bid would look
    safe whenever the market moved through it without a print.
  * Re-stating the same (side, price) keeps the queue position; asking for more size at a
    level adds a new order at the back of the queue; asking for less trims the newest first.
  * Quotes that would cross the visible book are rejected (post-only). Fee: core.maker_fee.

Limits (every order): cost + fees already in the market + everything still working there must
stay within the strategy's max_cost_per_market, and strategy-wide within
bankroll + min(0, realized P&L) - open cost - working orders. Orders are clipped to fit;
what cannot fit at all is rejected (counted in `rejected`, not persisted). A cancelled quote
frees its budget at once but can still be filled by a late-delivered print; if newer quotes
have used that budget, fills are cut back (oldest fill first) so the market cap always holds.
YES and NO holdings in one market are NOT netted: both stay on the books until settlement.
"""
from __future__ import annotations

import json
import logging
import math
import time
from collections import Counter
from typing import Any

from .core import (Book, OrderIntent, Position, Settlement, Side, Strategy, Tick, maker_fee,
                   other, taker_fee)

log = logging.getLogger(__name__)

EPS = 1e-9
MIN_QTY = 0.01     # Kalshi's smallest contract fraction; fills are floored to this


def _floor_qty(q: float, step: float = MIN_QTY) -> float:
    """Round a quantity down to a multiple of `step` (0.01 or 1 contract)."""
    if step >= 1.0:
        return float(math.floor(q + 1e-6))
    return math.floor(q * 100.0 + 1e-6) / 100.0


def _lot(requested: float) -> float:
    """Orders asked for in whole contracts are clipped to whole contracts, others to 0.01."""
    return 1.0 if abs(requested - round(requested)) < 1e-9 else MIN_QTY


class _Pos:
    __slots__ = ("yes_qty", "no_qty", "cost", "fees", "n_fills", "last_fill_ts")

    def __init__(self) -> None:
        self.yes_qty = 0.0
        self.no_qty = 0.0
        self.cost = 0.0
        self.fees = 0.0
        self.n_fills = 0
        self.last_fill_ts: float | None = None


class _Taker:
    __slots__ = ("id", "side", "price", "qty", "decision_ts", "book_ts", "fee_mult", "reserve", "meta")

    def __init__(self, id: int, side: Side, price: float, qty: float, decision_ts: float,
                 book_ts: float, fee_mult: float, meta: dict[str, Any]) -> None:
        self.id = id
        self.side = side
        self.price = price
        self.qty = qty
        self.decision_ts = decision_ts
        self.book_ts = book_ts
        self.fee_mult = fee_mult
        self.reserve = qty * price + taker_fee(price, qty, fee_mult)
        self.meta = meta


class _Quote:
    __slots__ = ("id", "side", "price", "qty", "remaining", "filled", "cross", "ahead",
                 "active_from", "cancel_at", "fee_type", "fee_mult", "meta")

    def __init__(self, id: int, side: Side, price: float, qty: float, ahead: float,
                 active_from: float, fee_type: str, fee_mult: float, meta: dict[str, Any]) -> None:
        self.id = id
        self.side = side
        self.price = price
        self.qty = qty
        self.remaining = qty
        self.filled = 0.0
        self.cross = 0.0                       # part of `filled` that came from the crossed-book rule
        self.ahead = ahead                     # displayed size that must trade at our price first
        self.active_from = active_from
        self.cancel_at: float | None = None    # set once a cancel is in flight
        self.fee_type = fee_type
        self.fee_mult = fee_mult
        self.meta = meta

    @property
    def reserve(self) -> float:
        return self.remaining * self.price + maker_fee(self.price, self.remaining, self.fee_type, self.fee_mult)


class _Work:
    """Working orders of one strategy in one market."""
    __slots__ = ("takers", "quotes", "zombies", "ghosts")

    def __init__(self) -> None:
        self.takers: list[_Taker] = []
        self.quotes: dict[tuple[Side, float], list[_Quote]] = {}   # live quotes, FIFO per level
        self.zombies: list[_Quote] = []                            # cancel in flight
        # Cancel has landed, but a print from before the cancel may still be delivered: the
        # feed hands over prints several seconds late. Kept only so such a print can fill them.
        self.ghosts: list[_Quote] = []

    def all_quotes(self) -> list[_Quote]:
        out = [q for lst in self.quotes.values() for q in lst]
        out.extend(self.zombies)
        out.extend(self.ghosts)
        return out

    def reserved(self) -> float:
        total = 0.0
        for t in self.takers:
            total += t.reserve
        for lst in self.quotes.values():
            for q in lst:
                total += q.reserve
        for q in self.zombies:
            total += q.reserve
        return total

    def empty(self) -> bool:
        return not (self.takers or self.quotes or self.zombies or self.ghosts)


class _Strat:
    def __init__(self, name: str) -> None:
        self.name = name
        self.version = "?"
        self.registered = False
        self.bankroll = 0.0
        self.max_cost = 0.0
        self.realized = 0.0
        self.open_cost = 0.0
        self.pos: dict[str, _Pos] = {}
        self.work: dict[str, _Work] = {}


class ShadowBroker:
    """See the module docstring for the fill model. `broker_cfg` is the [broker] config table.

    Keys read (with defaults): latency 1.0, bankroll 1000.0, max_cost_per_market 50.0,
    participation 0.25, max_fill_delay 5.0, maker_cross_fill true, trade_lag 6.0, commit_interval 1.0 (wall
    seconds between commits), commit_every 500 (writes that force a commit).
    """

    def __init__(self, store, broker_cfg: dict[str, Any] | None = None, run: str = "live") -> None:
        cfg = dict(broker_cfg or {})
        self.store = store
        self.run = run
        self.latency = float(cfg.get("latency", 1.0))
        self.default_bankroll = float(cfg.get("bankroll", 1000.0))
        self.default_max_cost = float(cfg.get("max_cost_per_market", 50.0))
        self.participation = float(cfg.get("participation", 0.25))
        self.max_fill_delay = float(cfg.get("max_fill_delay", 5.0))
        self.maker_cross_fill = bool(cfg.get("maker_cross_fill", True))
        self.trade_lag = float(cfg.get("trade_lag", 6.0))
        self.commit_interval = float(cfg.get("commit_interval", 1.0))
        self.commit_every = int(cfg.get("commit_every", 500))
        if self.latency < 0 or not 0.0 < self.participation <= 1.0:
            raise ValueError("broker: latency must be >= 0 and participation in (0, 1]")

        self._strats: dict[str, _Strat] = {}
        self._by_ticker: dict[str, dict[str, _Work]] = {}    # ticker -> strategy name -> work
        self.rejected: Counter[str] = Counter()              # strategy name -> intents refused
        self._dirty = 0
        self._last_commit = time.monotonic()

        if run == "live":
            self._recover()
        elif self.store.query("SELECT 1 FROM orders WHERE run = ? LIMIT 1", (run,)):
            log.warning("run %r already has orders in the database; new results will be mixed "
                        "with them (call clear_run() first for a clean replay)", run)

    # ---- setup -----------------------------------------------------------------------------

    def register(self, strategy: Strategy, ts: float | None = None) -> None:
        """Record the strategy version (first time seen) and set its bankroll and market cap."""
        st = self._strat(strategy.name)
        params = strategy.params or {}
        st.version = str(strategy.version)
        st.bankroll = float(params.get("bankroll", self.default_bankroll))
        st.max_cost = float(params.get("max_cost_per_market", self.default_max_cost))
        st.registered = True
        kind = getattr(strategy, "kind", None) or type(strategy).__name__
        params_json = json.dumps(params, sort_keys=True, default=str)
        rows = self.store.query("SELECT params FROM strategy_versions WHERE strategy = ? AND version = ?",
                                (st.name, st.version))
        if not rows:
            self.store.execute(
                "INSERT INTO strategy_versions (strategy, version, kind, params, first_ts) VALUES (?,?,?,?,?)",
                (st.name, st.version, kind, params_json, time.time() if ts is None else ts))
            self.store.commit()
        elif rows[0]["params"] != params_json:
            log.warning("strategy %s version %s is running with params that differ from the ones "
                        "first recorded for that version; bump the version", st.name, st.version)

    def clear_run(self) -> None:
        """Delete this run's orders and fills (replays only) and reset in-memory state."""
        if self.run == "live":
            raise ValueError("refusing to clear the live run")
        self.store.execute("DELETE FROM fills WHERE run = ?", (self.run,))
        self.store.execute("DELETE FROM orders WHERE run = ?", (self.run,))
        self.store.commit()
        self._by_ticker.clear()
        for st in self._strats.values():
            st.realized = st.open_cost = 0.0
            st.pos.clear()
            st.work.clear()

    # ---- queries ---------------------------------------------------------------------------

    def position(self, strategy_name: str, ticker: str) -> Position:
        st = self._strats[strategy_name]
        p = st.pos.get(ticker)
        w = st.work.get(ticker)
        pending = 0.0
        resting: tuple[tuple[Side, float, float], ...] = ()
        if w is not None:
            for t in w.takers:
                pending += t.qty
            if w.quotes:
                resting = tuple((side, price, sum(q.remaining for q in lst))
                                for (side, price), lst in w.quotes.items())
        if p is None:
            return Position(pending_qty=pending, resting=resting, open_cost=st.open_cost,
                            realized_pnl=st.realized, bankroll=st.bankroll)
        return Position(yes_qty=p.yes_qty, no_qty=p.no_qty, cost=p.cost, fees=p.fees,
                        n_fills=p.n_fills, last_fill_ts=p.last_fill_ts, pending_qty=pending,
                        resting=resting, open_cost=st.open_cost, realized_pnl=st.realized,
                        bankroll=st.bankroll)

    def summary(self) -> dict[str, dict[str, float]]:
        """Per-strategy totals, for logging and tests."""
        return {name: {"bankroll": st.bankroll, "realized_pnl": st.realized, "open_cost": st.open_cost,
                       "open_markets": len(st.pos), "rejected": self.rejected.get(name, 0)}
                for name, st in self._strats.items()}

    # ---- order entry -----------------------------------------------------------------------

    def submit(self, strategy: Strategy, tick: Tick, intents: list[OrderIntent]) -> None:
        """Accept one strategy's intents for one tick. Maker intents are the full quote set."""
        st = self._strats.get(strategy.name)
        if st is None or not st.registered:
            raise KeyError(f"strategy {strategy.name!r} is not registered with the broker")
        ticker = tick.market.ticker
        if not intents and ticker not in st.work:
            return
        closed = tick.ts >= tick.market.close_ts
        makers: list[OrderIntent] = []
        for it in intents:
            if (it.side not in ("yes", "no") or not (0.0 < it.price < 1.0) or not (it.qty > 0)
                    or it.kind not in ("taker", "maker") or closed):
                self.rejected[st.name] += 1
                continue
            if it.kind == "maker":
                makers.append(it)
            else:
                self._submit_taker(st, tick, it)
        self._reconcile_quotes(st, tick, makers)
        self._maybe_commit()

    def _submit_taker(self, st: _Strat, tick: Tick, it: OrderIntent) -> None:
        m = tick.market
        if tick.ts + self.latency >= m.close_ts:
            self.rejected[st.name] += 1          # could not reach the exchange before the close
            return
        room = self._room(st, m.ticker)
        price = round(it.price, 4)
        unit = price + 0.07 * m.fee_multiplier * price * (1.0 - price)
        step = _lot(it.qty)
        qty = _floor_qty(min(it.qty, max(0.0, room) / unit), step)
        while qty >= MIN_QTY and qty * price + taker_fee(price, qty, m.fee_multiplier) > room + EPS:
            qty = _floor_qty(qty - step, step)
        if qty < MIN_QTY:
            self.rejected[st.name] += 1
            return
        meta = self._meta(it, tick)
        oid = self._insert_order(st, tick, it.side, "taker", price, qty, "pending", it.reason, meta)
        self._work(st, m.ticker).takers.append(
            _Taker(oid, it.side, price, qty, tick.ts, tick.book.ts, m.fee_multiplier, meta))

    def _reconcile_quotes(self, st: _Strat, tick: Tick, makers: list[OrderIntent]) -> None:
        m = tick.market
        ticker = m.ticker
        w = st.work.get(ticker)
        if w is None and not makers:
            return
        wanted: dict[tuple[Side, float], tuple[float, OrderIntent]] = {}
        for it in makers:
            key = (it.side, round(it.price, 4))
            prev = wanted.get(key)
            wanted[key] = (it.qty + (prev[0] if prev else 0.0), it)

        if w is not None and w.quotes:
            cancel_at = tick.ts + self.latency
            for key in [k for k in w.quotes if k not in wanted]:
                for q in w.quotes.pop(key):
                    q.cancel_at = cancel_at          # still fillable until the cancel lands
                    w.zombies.append(q)

        for key, (qty, it) in wanted.items():
            side, price = key
            lst = w.quotes.get(key) if w is not None else None
            have = sum(q.remaining for q in lst) if lst else 0.0
            if lst and qty < have - EPS:
                cut = have - qty                     # trim the newest first: keeps the best queue spot
                for q in reversed(list(lst)):
                    if cut < MIN_QTY:
                        break
                    c = min(q.remaining, cut)
                    q.remaining -= c
                    cut -= c
                    q.qty = q.filled + q.remaining
                    if q.remaining < MIN_QTY:
                        lst.remove(q)
                        self._close_quote(q, tick.ts, cancelled=True)
                    else:
                        self.store.execute("UPDATE orders SET qty = ? WHERE id = ?", (q.qty, q.id))
                        self._dirty += 1
                if not lst:
                    del w.quotes[key]
            elif qty > have + EPS:
                best_ask = tick.book.best_ask(side)
                if best_ask is not None and price >= best_ask - EPS:
                    self.rejected[st.name] += 1      # post-only: would cross the book
                    continue
                room = self._room(st, ticker)
                unit = price + maker_fee(price, 1.0, m.fee_type, m.fee_multiplier)
                add = _floor_qty(min(qty - have, max(0.0, room) / unit), _lot(qty - have))
                if add < MIN_QTY:
                    self.rejected[st.name] += 1
                    continue
                meta = self._meta(it, tick)
                oid = self._insert_order(st, tick, side, "maker", price, add, "resting", it.reason, meta)
                q = _Quote(oid, side, price, add, self._queue_ahead(tick.book, side, price),
                           tick.ts + self.latency, m.fee_type, m.fee_multiplier, meta)
                self._work(st, ticker).quotes.setdefault(key, []).append(q)
                w = st.work[ticker]
        self._drop_if_empty(st, ticker)

    @staticmethod
    def _queue_ahead(book: Book, side: Side, price: float) -> float:
        """Displayed size we queue behind when joining `price`.

        Above the best bid or in a gap between levels: nothing. Below the deepest level we
        can see: unknown, treated as infinite (such a quote only fills on a trade through it).
        """
        bids = book.bids(side)
        if not bids:
            return 0.0
        for p, size in bids:
            if abs(p - price) < 1e-6:
                return float(size)
        return math.inf if price < bids[-1][0] else 0.0

    # ---- market data -----------------------------------------------------------------------

    def on_tick(self, tick: Tick) -> None:
        """Process fills for this tick's market. Call BEFORE strategies see the tick."""
        ticker = tick.market.ticker
        works = self._by_ticker.get(ticker)
        if not works:
            return
        closed = tick.ts >= tick.market.close_ts
        for name in list(works):
            st = self._strats[name]
            w = works[name]
            if w.quotes or w.zombies or w.ghosts:
                self._tick_quotes(st, w, tick, closed)
            if w.takers:
                self._tick_takers(st, w, tick, closed)
            self._drop_if_empty(st, ticker)
        self._maybe_commit()

    def _tick_takers(self, st: _Strat, w: _Work, tick: Tick, closed: bool) -> None:
        book = tick.book
        ticker = tick.market.ticker
        for o in list(w.takers):
            ready = o.decision_ts + self.latency
            if closed:
                w.takers.remove(o)
                self._close_taker(o, "cancelled", 0.0, tick.ts, note="market_closed")
            elif ready <= book.ts <= ready + self.max_fill_delay and book.ts > o.book_ts:
                w.takers.remove(o)               # one attempt only (IOC)
                cap = self._room(st, ticker)     # this order is no longer in the working set
                got = cost = fees = 0.0
                remaining = o.qty
                asks = book.asks(o.side)
                for price, size in asks:
                    if price > o.price + EPS or remaining < MIN_QTY:
                        break
                    take = _floor_qty(min(remaining, self.participation * size))
                    fee = taker_fee(price, take, o.fee_mult)
                    while take >= MIN_QTY and cost + fees + take * price + fee > cap + EPS:
                        take = _floor_qty(take - 0.01)      # only at the very edge of a limit
                        fee = taker_fee(price, take, o.fee_mult)
                    if take < MIN_QTY:
                        continue
                    got += take
                    cost += take * price
                    fees += fee
                    remaining -= take
                o.meta["fill_delay"] = round(book.ts - o.decision_ts, 3)
                o.meta["fill_ask"] = asks[0][0] if asks else None
                if got >= MIN_QTY:
                    self._record_fill(st, o.id, ticker, o.side, "taker", cost / got, got, fees, tick.ts)
                    status = "filled" if got >= o.qty - MIN_QTY / 2 else "partial"
                else:
                    status = "missed"
                self._close_taker(o, status, got, tick.ts)
            elif tick.ts > ready + self.max_fill_delay:
                w.takers.remove(o)
                self._close_taker(o, "cancelled", 0.0, tick.ts, note="no_fresh_book")

    def _tick_quotes(self, st: _Strat, w: _Work, tick: Tick, closed: bool) -> None:
        ticker = tick.market.ticker
        close_ts = tick.market.close_ts
        quotes = w.all_quotes()
        got: dict[int, list] = {}     # quote id -> [quote, qty filled this tick, last fill ts]

        def fill(q: _Quote, qty: float, ts: float) -> float:
            qty = _floor_qty(min(qty, q.remaining) + 1e-9)
            if qty < MIN_QTY:
                return 0.0
            q.remaining -= qty
            q.filled += qty
            rec = got.setdefault(q.id, [q, 0.0, ts])
            rec[1] += qty
            rec[2] = ts
            return qty

        for tr in tick.trades:
            if tr.ts >= close_ts or tr.count <= 0:
                continue
            side = other(tr.taker_side)          # the resting side that got hit
            ps = tr.yes_price if side == "yes" else 1.0 - tr.yes_price
            live = [q for q in quotes
                    if q.side == side and q.remaining >= MIN_QTY and q.price >= ps - EPS
                    and q.active_from <= tr.ts and (q.cancel_at is None or tr.ts < q.cancel_at)]
            if not live:
                continue
            live.sort(key=lambda q: (-q.price, q.id))
            budget = float(tr.count)
            at_level: float | None = None       # print size left when we reach the print's own price
            used = 0.0
            for q in live:
                if q.price > ps + EPS:
                    # The print traded through our price: we were first in line for it.
                    q.ahead = 0.0
                    budget -= fill(q, budget, tr.ts)
                else:
                    if at_level is None:
                        at_level = budget
                    eaten = min(q.ahead, at_level)   # the queue ahead of us trades first
                    q.ahead -= eaten
                    used += fill(q, at_level - eaten - used, tr.ts)

        bts = tick.book.ts
        if self.maker_cross_fill and bts < close_ts:
            for q in quotes:
                if (q.remaining >= MIN_QTY and q.active_from <= bts
                        and (q.cancel_at is None or bts < q.cancel_at)):
                    ask = tick.book.best_ask(q.side)
                    if ask is not None and ask <= q.price + EPS:
                        q.cross += fill(q, q.remaining, bts)

        # Oldest fill first, so that when the cap binds it is the later fill that gives way.
        for q, qty, ts in sorted(got.values(), key=lambda rec: (rec[2], rec[0].id)):
            keep = self._fit_cap(st, ticker, q, qty)
            if keep < qty:                       # over the market cap: the excess stays unfilled
                q.filled -= qty - keep
                q.remaining += qty - keep
                q.cross = min(q.cross, q.filled)
                qty = keep
            if qty >= MIN_QTY:
                fee = maker_fee(q.price, qty, q.fee_type, q.fee_mult)
                self._record_fill(st, q.id, ticker, q.side, "maker", q.price, qty, fee, ts)
            if q.remaining >= MIN_QTY:
                self.store.execute("UPDATE orders SET filled_qty = ? WHERE id = ?", (q.filled, q.id))
                self._dirty += 1

        # Close what is done: fully filled, cancel landed, or market closed.
        for key in list(w.quotes):
            keep = []
            for q in w.quotes[key]:
                if q.remaining < MIN_QTY or closed:
                    self._close_quote(q, tick.ts, cancelled=q.remaining >= MIN_QTY)
                else:
                    keep.append(q)
            if keep:
                w.quotes[key] = keep
            else:
                del w.quotes[key]
        if w.zombies:
            keep = []
            for q in w.zombies:
                if q.remaining < MIN_QTY or closed:
                    self._close_quote(q, min(tick.ts, q.cancel_at), cancelled=q.remaining >= MIN_QTY)
                elif q.cancel_at <= tick.ts:
                    w.ghosts.append(q)       # cancelled, but late prints may still show a fill
                else:
                    keep.append(q)
            w.zombies = keep
        if w.ghosts:
            keep = []
            for q in w.ghosts:
                if q.remaining < MIN_QTY or closed or q.cancel_at + self.trade_lag <= tick.ts:
                    self._close_quote(q, q.cancel_at, cancelled=q.remaining >= MIN_QTY)
                else:
                    keep.append(q)
            w.ghosts = keep

    # ---- settlement ------------------------------------------------------------------------

    def on_settle(self, s: Settlement) -> None:
        """Mark this run's fills in the market with result/payout/pnl and release the position."""
        self._settle(s.market.ticker, s.result, s.ts)
        self.flush()

    def _settle(self, ticker: str, result: Side, ts: float) -> None:
        self.store.execute(
            "UPDATE fills SET result = ?, "
            "payout = CASE WHEN side = ? THEN qty ELSE 0 END, "
            "pnl = (CASE WHEN side = ? THEN qty ELSE 0 END) - price * qty - fee "
            "WHERE run = ? AND ticker = ? AND result IS NULL",
            (result, result, result, self.run, ticker))
        self._dirty += 1
        for st in self._strats.values():
            w = st.work.pop(ticker, None)
            if w is not None:
                for o in w.takers:
                    self._close_taker(o, "cancelled", 0.0, ts, note="settled")
                for q in w.all_quotes():
                    self._close_quote(q, ts, cancelled=q.remaining >= MIN_QTY)
            p = st.pos.pop(ticker, None)
            if p is not None:
                payout = p.yes_qty if result == "yes" else p.no_qty
                st.realized += payout - p.cost - p.fees
                st.open_cost = sum(x.cost + x.fees for x in st.pos.values())
        self._by_ticker.pop(ticker, None)

    # ---- persistence -----------------------------------------------------------------------

    def flush(self) -> None:
        """Commit anything pending."""
        self.store.commit()
        self._dirty = 0
        self._last_commit = time.monotonic()

    def close(self) -> None:
        self.flush()

    def _maybe_commit(self) -> None:
        if self._dirty and (self._dirty >= self.commit_every
                            or time.monotonic() - self._last_commit >= self.commit_interval):
            self.flush()

    @staticmethod
    def _meta(it: OrderIntent, tick: Tick) -> dict[str, Any]:
        meta = dict(it.meta)
        meta.setdefault("tau", round(tick.tau, 3))
        meta.setdefault("mid", tick.book.mid)
        meta.setdefault("spot", tick.spot.price)
        return meta

    def _insert_order(self, st: _Strat, tick: Tick, side: Side, kind: str, price: float, qty: float,
                      status: str, reason: str, meta: dict[str, Any]) -> int:
        cur = self.store.execute(
            "INSERT INTO orders (run, ts, strategy, version, ticker, side, kind, price, qty, status, "
            "reason, meta) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
            (self.run, tick.ts, st.name, st.version, tick.market.ticker, side, kind, price, qty,
             status, reason, json.dumps(meta, default=str)))
        self._dirty += 1
        return cur.lastrowid

    def _close_taker(self, o: _Taker, status: str, filled: float, ts: float, note: str = "") -> None:
        if note:
            o.meta["broker_note"] = note
        self.store.execute(
            "UPDATE orders SET status = ?, filled_qty = ?, closed_ts = ?, meta = ? WHERE id = ?",
            (status, filled, ts, json.dumps(o.meta, default=str), o.id))
        self._dirty += 1

    def _close_quote(self, q: _Quote, ts: float, cancelled: bool) -> None:
        if cancelled:
            status = "partial" if q.filled >= MIN_QTY else "cancelled"
        else:
            status = "filled"
        if q.cross >= MIN_QTY:
            q.meta["cross_filled"] = round(q.cross, 2)     # share filled by the crossed-book rule
            self.store.execute(
                "UPDATE orders SET status = ?, filled_qty = ?, closed_ts = ?, meta = ? WHERE id = ?",
                (status, q.filled, ts, json.dumps(q.meta, default=str), q.id))
        else:
            self.store.execute("UPDATE orders SET status = ?, filled_qty = ?, closed_ts = ? WHERE id = ?",
                               (status, q.filled, ts, q.id))
        self._dirty += 1

    def _record_fill(self, st: _Strat, order_id: int, ticker: str, side: Side, kind: str,
                     price: float, qty: float, fee: float, ts: float) -> None:
        p = st.pos.get(ticker)
        if p is None:
            p = st.pos[ticker] = _Pos()
        if side == "yes":
            p.yes_qty += qty
        else:
            p.no_qty += qty
        cost = price * qty
        p.cost += cost
        p.fees += fee
        p.n_fills += 1
        p.last_fill_ts = ts
        st.open_cost += cost + fee
        self.store.execute(
            "INSERT INTO fills (run, order_id, ts, strategy, version, ticker, side, kind, price, qty, fee) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            (self.run, order_id, ts, st.name, st.version, ticker, side, kind, price, qty, fee))
        self._dirty += 1

    # ---- internals -------------------------------------------------------------------------

    def _strat(self, name: str) -> _Strat:
        st = self._strats.get(name)
        if st is None:
            st = self._strats[name] = _Strat(name)
        return st

    def _work(self, st: _Strat, ticker: str) -> _Work:
        w = st.work.get(ticker)
        if w is None:
            w = st.work[ticker] = _Work()
            self._by_ticker.setdefault(ticker, {})[st.name] = w
        return w

    def _drop_if_empty(self, st: _Strat, ticker: str) -> None:
        w = st.work.get(ticker)
        if w is not None and w.empty():
            del st.work[ticker]
            works = self._by_ticker.get(ticker)
            if works is not None:
                works.pop(st.name, None)
                if not works:
                    del self._by_ticker[ticker]

    def _fit_cap(self, st: _Strat, ticker: str, q: _Quote, qty: float) -> float:
        """How much of a maker fill of `qty` fits under the strategy's cap for this market.

        Working quotes are reserved against the cap, so their fills always fit. The exception
        is a quote whose cancel has landed (a ghost): its budget is free for new quotes, yet a
        late-delivered print can still fill it. With real fill notices the strategy would have
        known about that fill before sending the newer quotes, so whichever fill comes later
        is cut back rather than letting the position exceed max_cost_per_market.
        """
        p = st.pos.get(ticker)
        room = st.max_cost - ((p.cost + p.fees) if p is not None else 0.0)

        def cost(n: float) -> float:
            return n * q.price + maker_fee(q.price, n, q.fee_type, q.fee_mult)

        if cost(qty) <= room + EPS:
            return qty
        step = _lot(qty)
        keep = _floor_qty(min(qty, max(0.0, room) / q.price), step)
        while keep >= MIN_QTY and cost(keep) > room + EPS:
            keep = _floor_qty(keep - step, step)
        return keep if keep >= MIN_QTY else 0.0

    def _room(self, st: _Strat, ticker: str) -> float:
        """Dollars this strategy may still commit in `ticker`, after everything already working."""
        p = st.pos.get(ticker)
        w = st.work.get(ticker)
        used = (p.cost + p.fees) if p is not None else 0.0
        in_market = st.max_cost - used - (w.reserved() if w is not None else 0.0)
        working = sum(x.reserved() for x in st.work.values())
        overall = st.bankroll + min(0.0, st.realized) - st.open_cost - working
        return min(in_market, overall)

    def _recover(self) -> None:
        """Rebuild open positions and realized P&L of the live run after a restart.

        Orders that were pending or resting when the process died are closed as cancelled:
        nothing is carried over except filled contracts. Markets that settled while we were
        down (result present in `markets`) are settled here.
        """
        now = time.time()
        self.store.execute(
            "UPDATE orders SET status = CASE WHEN filled_qty > 0 THEN 'partial' ELSE 'cancelled' END, "
            "closed_ts = ? WHERE run = ? AND status IN ('pending', 'resting')", (now, self.run))
        for r in self.store.query(
                "SELECT strategy, SUM(pnl) AS pnl FROM fills WHERE run = ? AND result IS NOT NULL "
                "GROUP BY strategy", (self.run,)):
            self._strat(r["strategy"]).realized = float(r["pnl"] or 0.0)
        open_tickers: set[str] = set()
        for r in self.store.query(
                "SELECT strategy, ticker, side, SUM(qty) AS q, SUM(price * qty) AS c, SUM(fee) AS f, "
                "COUNT(*) AS n, MAX(ts) AS t FROM fills WHERE run = ? AND result IS NULL "
                "GROUP BY strategy, ticker, side", (self.run,)):
            st = self._strat(r["strategy"])
            p = st.pos.get(r["ticker"])
            if p is None:
                p = st.pos[r["ticker"]] = _Pos()
            if r["side"] == "yes":
                p.yes_qty += r["q"]
            else:
                p.no_qty += r["q"]
            p.cost += r["c"]
            p.fees += r["f"]
            p.n_fills += r["n"]
            p.last_fill_ts = r["t"] if p.last_fill_ts is None else max(p.last_fill_ts, r["t"])
            open_tickers.add(r["ticker"])
        for st in self._strats.values():
            st.open_cost = sum(x.cost + x.fees for x in st.pos.values())
        tickers = sorted(open_tickers)
        for i in range(0, len(tickers), 500):
            chunk = tickers[i:i + 500]
            marks = ",".join("?" * len(chunk))
            for r in self.store.query(
                    f"SELECT ticker, result FROM markets WHERE result IS NOT NULL AND ticker IN ({marks})",
                    tuple(chunk)):
                self._settle(r["ticker"], r["result"], now)
        self.store.commit()
        self._dirty = 0
        if self._strats:
            log.info("recovered live state: %s", self.summary())
