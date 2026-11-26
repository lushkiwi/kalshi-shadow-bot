"""Real-time spot composite from public exchange WebSockets, plus the math built on it.

Kalshi's 15-minute crypto markets settle on CF Benchmarks real-time indices (BRTI etc.), which
are computed from the order books of a handful of USD spot venues. We cannot subscribe to the
index itself without authentication, so we approximate it:

    composite = median of the fresh best-bid/ask mids of Coinbase, Kraken, Bitstamp, Gemini

Why the median: one venue with a thin or momentarily dislocated book (Gemini's top of book is
often several bps wide) must not drag the estimate. With four sources the median is the mean
of the middle two, with two it is the mean, with one it is that venue (n_sources says so).
The residual error against the real index is measured, not assumed: see `Basis`.

Feeds used (all public, verified 2026-11-26 for BTC, ETH, SOL, XRP):
- coinbase  wss://ws-feed.exchange.coinbase.com   level2_batch (50 ms L2 deltas) + heartbeat
- kraken    wss://ws.kraken.com/v2                 ticker, event_trigger=bbo
- bitstamp  wss://ws.bitstamp.net                  order_book_<pair> (top-100 snapshots)
- gemini    wss://api.gemini.com/v2/marketdata     l2 (deltas)
All four are complete best-bid/offer streams: if the top of book changes we are told.

Staleness. A quote's `ts` is the last local time it was *confirmed current*: the receive time
of the last message about that asset's book, or of any later message on the same connection
(heartbeats included), since a live complete-BBO stream that says nothing means nothing
changed. That second rule is capped: after `max_quiet` seconds without a single message about
the asset itself, the quote ages regardless. A quote older than `stale_after` is dropped from
the composite. `Spot.ts` is the freshest contributing quote's `ts`.
"""
from __future__ import annotations

import asyncio
import json
import logging
import math
import random
import statistics
import time
from collections import deque
from dataclasses import dataclass
from datetime import datetime
from typing import Iterable, Sequence

import websockets

from kalshi_bot.core import SETTLE_WINDOW_SECONDS, Basis, SettleWindow, Spot

log = logging.getLogger(__name__)

WINDOW = int(SETTLE_WINDOW_SECONDS)
MIN_WINDOW_SAMPLES = 54        # need >= 90% of the 60 samples before we call it "our value"
SIGMA_MIN_COVERAGE = 0.9       # fraction of a lookback that must hold valid 1 s returns
BASIS_SETTLEMENTS = 50
BASIS_MIN_N = 5                # below this the prior std is kept and bias stays 0
BASIS_PRIOR_STD = Basis().std
BASIS_STD_FLOOR = 1e-5         # 0.1 bp: MAD of a handful of near-identical ratios must not read as "exact"
BASIS_MAX_ABS = 0.01           # |our/official - 1| above 1% is a broken feed, not basis


# ---------------------------------------------------------------------------------------------
# Math (pure)
# ---------------------------------------------------------------------------------------------

def composite(mids: dict[str, float], max_dev: float = 0.005) -> tuple[float, dict[str, float]] | None:
    """Median of the mids. Returns (price, sources actually used) or None if there are none.

    With three or more sources, any mid further than `max_dev` (fractional) from the median is
    discarded first; it is a broken book, not a price.
    """
    used = {k: v for k, v in mids.items() if v is not None and v > 0 and math.isfinite(v)}
    if not used:
        return None
    if len(used) >= 3:
        med = statistics.median(used.values())
        kept = {k: v for k, v in used.items() if abs(v / med - 1.0) <= max_dev}
        if len(kept) >= 2:
            used = kept
    return statistics.median(used.values()), used


def sig(x: float, digits: int) -> float:
    """Round to significant digits (keeps stored JSON short; values survive a JSON round trip exactly)."""
    return float(f"{x:.{digits}g}")


class History:
    """1 Hz samples of one asset's composite, addressed by integer epoch second.

    Seconds with no price are stored as gaps. Running sums of the 1-second log returns make
    sigma over any lookback O(1). A return exists only between two consecutive valid seconds.
    """

    def __init__(self, maxlen: int = 1900):
        self.maxlen = int(maxlen)
        self._sec0 = 0                 # epoch second of index 0
        self._lp: list[float] = []     # log price or nan
        self._cn: list[int] = []       # cumulative count of valid returns up to and including index i
        self._c1: list[float] = []     # cumulative sum of returns
        self._c2: list[float] = []     # cumulative sum of squared returns

    def __len__(self) -> int:
        return len(self._lp)

    @property
    def last_sec(self) -> int | None:
        return self._sec0 + len(self._lp) - 1 if self._lp else None

    def add(self, sec: int, price: float | None) -> None:
        """Append the sample for second `sec`. Seconds must increase; skipped ones become gaps."""
        last = self.last_sec
        if last is not None:
            if sec <= last:
                return
            if sec - last > self.maxlen:           # everything we hold is too old to matter
                self._lp, self._cn, self._c1, self._c2 = [], [], [], []
                last = None
            else:
                for _ in range(sec - last - 1):
                    self._push(math.nan)
        if last is None:
            self._sec0 = sec
        self._push(math.log(price) if price is not None and price > 0 else math.nan)
        if len(self._lp) > 2 * self.maxlen + 64:
            self._trim()

    def _push(self, lp: float) -> None:
        cn, c1, c2 = (self._cn[-1], self._c1[-1], self._c2[-1]) if self._lp else (0, 0.0, 0.0)
        if self._lp and not math.isnan(lp) and not math.isnan(self._lp[-1]):
            r = lp - self._lp[-1]
            cn, c1, c2 = cn + 1, c1 + r, c2 + r * r
        self._lp.append(lp)
        self._cn.append(cn)
        self._c1.append(c1)
        self._c2.append(c2)

    def _trim(self) -> None:
        k = len(self._lp) - self.maxlen
        n0, s1, s2 = self._cn[k - 1], self._c1[k - 1], self._c2[k - 1]
        self._lp = self._lp[k:]
        self._cn = [x - n0 for x in self._cn[k:]]
        self._c1 = [x - s1 for x in self._c1[k:]]
        self._c2 = [x - s2 for x in self._c2[k:]]
        self._sec0 += k

    def price_at(self, sec: int) -> float | None:
        i = sec - self._sec0
        if 0 <= i < len(self._lp) and not math.isnan(self._lp[i]):
            return math.exp(self._lp[i])
        return None

    def sigma(self, lookback: int, min_coverage: float = SIGMA_MIN_COVERAGE) -> float | None:
        """Sample std of the 1-second log returns over the last `lookback` seconds, i.e. vol per
        sqrt(second). None until at least `min_coverage` of the window holds valid returns, so a
        missing key always means "not enough history", never a quietly shorter estimate."""
        i = len(self._lp) - 1
        j = i - int(lookback)
        if j < 0:
            return None
        n = self._cn[i] - self._cn[j]
        if n < 2 or n < min_coverage * lookback:
            return None
        s1 = self._c1[i] - self._c1[j]
        s2 = self._c2[i] - self._c2[j]
        var = (s2 - s1 * s1 / n) / (n - 1)
        return math.sqrt(var) if var > 0 else 0.0

    def ret(self, lookback: int) -> float | None:
        """Log return from the sample `lookback` seconds before the latest sample to the latest."""
        i = len(self._lp) - 1
        j = i - int(lookback)
        if j < 0 or math.isnan(self._lp[i]) or math.isnan(self._lp[j]):
            return None
        return self._lp[i] - self._lp[j]

    def window(self, start_sec: int, end_sec: int) -> tuple[float, int]:
        """(sum, count) of valid samples with start_sec <= second < end_sec."""
        a = max(0, start_sec - self._sec0)
        b = min(len(self._lp), end_sec - self._sec0)
        tot, n = 0.0, 0
        for i in range(a, b):
            lp = self._lp[i]
            if not math.isnan(lp):
                tot += math.exp(lp)
                n += 1
        return tot, n


def settle_window(hist: History, close_ts: float, now: float) -> SettleWindow:
    """State of the [close-60, close) averaging window on our 1 Hz composite samples.

    The index prints once per second; the settlement value averages the 60 prints of the last
    minute, which we take to be the seconds close-60 ... close-1.
    """
    close = int(round(close_ts))
    start = close - WINDOW
    elapsed = min(float(WINDOW), max(0.0, now - start))
    if elapsed <= 0:
        return SettleWindow()
    tot, n = hist.window(start, close)
    return SettleWindow(elapsed=round(elapsed, 3), avg_so_far=(tot / n if n else None), n=n)


def window_value(hist: History, close_ts: float, min_samples: int = MIN_WINDOW_SAMPLES) -> float | None:
    """Our composite's 60 s average for a closed market, or None if we saw too little of the window."""
    close = int(round(close_ts))
    tot, n = hist.window(close - WINDOW, close)
    return tot / n if n >= min_samples else None


def basis_from(ratios: Sequence[float], prior_std: float = BASIS_PRIOR_STD, min_n: int = BASIS_MIN_N) -> Basis:
    """Robust tracking-error stats from fractional errors (our_value / expiration_value - 1).

    bias = median, std = 1.4826 * MAD (the normal-consistent scale), n = sample count.
    With fewer than `min_n` settlements the prior is returned (bias 0, prior std) with the true
    n, because a MAD over two or three points is meaningless and usually far too small.
    """
    xs = [x for x in ratios if x is not None and math.isfinite(x)]
    n = len(xs)
    if n < min_n:
        return Basis(bias=0.0, std=prior_std, n=n)
    med = statistics.median(xs)
    mad = statistics.median(abs(x - med) for x in xs)
    return Basis(bias=med, std=max(1.4826 * mad, BASIS_STD_FLOOR), n=n)


class BasisTracker:
    """Per-asset rolling basis over the last `maxlen` settlements."""

    def __init__(self, maxlen: int = BASIS_SETTLEMENTS):
        self.maxlen = maxlen
        self._r: dict[str, deque[float]] = {}
        self._b: dict[str, Basis] = {}

    def add(self, asset: str, our_value: float | None, expiration_value: float | None) -> float | None:
        """Record one settlement; returns the fractional error if it was usable."""
        if not our_value or not expiration_value or our_value <= 0 or expiration_value <= 0:
            return None
        x = our_value / expiration_value - 1.0
        if abs(x) > BASIS_MAX_ABS:
            log.warning("%s: our settle value %.6g vs official %.6g is off by %.1f bps; not used for basis",
                        asset, our_value, expiration_value, x * 1e4)
            return None
        self._r.setdefault(asset, deque(maxlen=self.maxlen)).append(x)
        self._b[asset] = basis_from(self._r[asset])
        return x

    def get(self, asset: str) -> Basis:
        return self._b.get(asset) or Basis()

    def load(self, store) -> None:
        """Rebuild from the markets table (oldest first so the deque ends with the newest)."""
        self._r.clear()
        self._b.clear()
        assets = [r[0] for r in store.query("SELECT DISTINCT asset FROM markets")]
        for asset in assets:
            rows = store.query(
                "SELECT our_value, expiration_value FROM markets WHERE asset=? AND result IS NOT NULL "
                "AND our_value IS NOT NULL AND expiration_value IS NOT NULL "
                "ORDER BY close_ts DESC LIMIT ?", (asset, self.maxlen))
            for r in reversed(rows):
                self.add(asset, r[0], r[1])


# ---------------------------------------------------------------------------------------------
# Exchange connections
# ---------------------------------------------------------------------------------------------

@dataclass
class Quote:
    bid: float
    ask: float
    ts: float      # receive time of the last message about this asset's book

    @property
    def mid(self) -> float:
        return (self.bid + self.ask) / 2.0


class L2Book:
    """Price -> size per side with a cached best level, for exchanges that stream L2 deltas."""
    __slots__ = ("bids", "asks", "best_bid", "best_ask")

    def __init__(self) -> None:
        self.bids: dict[float, float] = {}
        self.asks: dict[float, float] = {}
        self.best_bid: float | None = None
        self.best_ask: float | None = None

    def clear(self) -> None:
        self.bids.clear()
        self.asks.clear()
        self.best_bid = self.best_ask = None

    def load(self, bids: Iterable, asks: Iterable) -> None:
        self.bids = {float(p): float(s) for p, s, *_ in bids if float(s) > 0}
        self.asks = {float(p): float(s) for p, s, *_ in asks if float(s) > 0}
        self.best_bid = max(self.bids) if self.bids else None
        self.best_ask = min(self.asks) if self.asks else None

    def set(self, is_bid: bool, price: float, size: float) -> None:
        if is_bid:
            if size <= 0:
                if self.bids.pop(price, None) is not None and price == self.best_bid:
                    self.best_bid = max(self.bids) if self.bids else None
            else:
                self.bids[price] = size
                if self.best_bid is None or price > self.best_bid:
                    self.best_bid = price
        else:
            if size <= 0:
                if self.asks.pop(price, None) is not None and price == self.best_ask:
                    self.best_ask = min(self.asks) if self.asks else None
            else:
                self.asks[price] = size
                if self.best_ask is None or price < self.best_ask:
                    self.best_ask = price


class Exchange:
    """One WebSocket connection to one exchange covering every asset. Reconnects forever."""
    name = "?"
    url = ""
    idle_timeout = 15.0          # no message at all for this long -> reconnect

    def __init__(self, assets: Sequence[str]):
        self.assets = list(assets)
        self.symbols = {self.symbol(a): a for a in self.assets}
        self.quotes: dict[str, Quote] = {}
        self.last_msg = 0.0            # receive time of the last message of any kind
        self.connected = False
        self.connects = 0
        self.messages = 0
        self.last_error = ""
        self.clock_skew: float | None = None     # local minus exchange clock (s), where the feed allows measuring it
        self._clock_warned = 0.0
        self._crossed_since: dict[str, float] = {}

    # -- per exchange --
    def symbol(self, asset: str) -> str:
        raise NotImplementedError

    def subscriptions(self) -> list[dict]:
        raise NotImplementedError

    def handle(self, msg, ts: float) -> None:
        raise NotImplementedError

    def reset(self) -> None:
        """Called on every (re)connect before any message is processed."""

    # -- shared --
    def update(self, asset: str, bid: float | None, ask: float | None, ts: float) -> None:
        if bid is None or ask is None or bid <= 0 or ask <= 0:
            return
        if bid >= ask:
            # A crossed book means we missed a delta. Tolerate a blip, then resync.
            since = self._crossed_since.setdefault(asset, ts)
            if ts - since > 3.0:
                raise RuntimeError(f"{asset} book crossed for 3s ({bid} >= {ask}); resyncing")
            return
        self._crossed_since.pop(asset, None)
        q = self.quotes.get(asset)
        if q is None:
            self.quotes[asset] = Quote(bid, ask, ts)
        else:
            q.bid, q.ask, q.ts = bid, ask, ts

    def touch(self, asset: str, ts: float) -> None:
        """A message about this asset's book arrived that left the top unchanged."""
        q = self.quotes.get(asset)
        if q is not None and asset not in self._crossed_since:
            q.ts = ts

    async def run(self) -> None:
        backoff = 1.0
        while True:
            started = time.monotonic()
            try:
                await self._session()
            except asyncio.CancelledError:
                raise
            except Exception as e:  # network errors, protocol errors, parse errors: all mean reconnect
                self.last_error = f"{type(e).__name__}: {e}"[:160]
                log.warning("spot %s disconnected: %s", self.name, self.last_error)
            finally:
                self.connected = False
            if time.monotonic() - started > 60.0:
                backoff = 1.0
            await asyncio.sleep(backoff * (0.5 + random.random()))
            backoff = min(30.0, backoff * 2.0)

    async def _session(self) -> None:
        loop = asyncio.get_running_loop()
        async with websockets.connect(self.url, max_size=None, open_timeout=10, ping_interval=20,
                                      ping_timeout=20, close_timeout=2) as ws:
            self.reset()
            self._crossed_since.clear()
            for sub in self.subscriptions():
                await ws.send(json.dumps(sub))
            self.connected = True
            self.connects += 1
            async with asyncio.timeout(self.idle_timeout) as guard:
                async for raw in ws:
                    ts = time.time()
                    guard.reschedule(loop.time() + self.idle_timeout)
                    self.last_msg = ts
                    self.messages += 1
                    self.handle(json.loads(raw), ts)


class Coinbase(Exchange):
    name = "coinbase"
    url = "wss://ws-feed.exchange.coinbase.com"

    def symbol(self, asset: str) -> str:
        return f"{asset}-USD"

    def subscriptions(self) -> list[dict]:
        return [{"type": "subscribe", "product_ids": list(self.symbols), "channels": ["level2_batch", "heartbeat"]}]

    def reset(self) -> None:
        self.books = {a: L2Book() for a in self.assets}

    def _clock(self, server_time: str | None, ts: float) -> None:
        """Heartbeats are stamped on the whole second by Coinbase's clock: local receive time
        minus that stamp is network latency plus our clock error. tau and the 60 s settlement
        window are only as good as the local clock, so a large value is worth a warning."""
        try:
            skew = ts - datetime.fromisoformat(server_time.replace("Z", "+00:00")).timestamp()
        except (AttributeError, ValueError):
            return
        self.clock_skew = skew if self.clock_skew is None else 0.9 * self.clock_skew + 0.1 * skew
        if abs(self.clock_skew) > 0.5 and ts - self._clock_warned > 600:
            self._clock_warned = ts
            log.warning("local clock differs from Coinbase's by %+.2fs; check NTP", self.clock_skew)

    def handle(self, msg, ts: float) -> None:
        kind = msg.get("type")
        asset = self.symbols.get(msg.get("product_id"))
        if asset is None:
            if kind == "error":
                raise RuntimeError(f"coinbase error: {msg.get('message')} {msg.get('reason', '')}")
            return
        book = self.books[asset]
        if kind == "l2update":
            for side, price, size in msg["changes"]:
                book.set(side == "buy", float(price), float(size))
        elif kind == "snapshot":
            book.load(msg.get("bids", ()), msg.get("asks", ()))
        elif kind == "heartbeat":
            self.touch(asset, ts)
            self._clock(msg.get("time"), ts)
            return
        else:
            return
        self.update(asset, book.best_bid, book.best_ask, ts)


class Kraken(Exchange):
    name = "kraken"
    url = "wss://ws.kraken.com/v2"

    def symbol(self, asset: str) -> str:
        return f"{asset}/USD"

    def subscriptions(self) -> list[dict]:
        return [{"method": "subscribe", "params": {"channel": "ticker", "symbol": list(self.symbols),
                                                   "event_trigger": "bbo", "snapshot": True}}]

    def handle(self, msg, ts: float) -> None:
        if msg.get("channel") == "ticker":
            for d in msg.get("data", ()):
                asset = self.symbols.get(d.get("symbol"))
                if asset is not None:
                    self.update(asset, float(d["bid"]), float(d["ask"]), ts)
        elif msg.get("method") == "subscribe" and msg.get("success") is False:
            raise RuntimeError(f"kraken subscribe failed: {msg.get('error')}")


class Bitstamp(Exchange):
    name = "bitstamp"
    url = "wss://ws.bitstamp.net"

    def symbol(self, asset: str) -> str:
        return f"order_book_{asset.lower()}usd"

    def subscriptions(self) -> list[dict]:
        return [{"event": "bts:subscribe", "data": {"channel": ch}} for ch in self.symbols]

    def handle(self, msg, ts: float) -> None:
        ev = msg.get("event")
        if ev == "data":
            asset = self.symbols.get(msg.get("channel"))
            d = msg.get("data") or {}
            if asset is not None and d.get("bids") and d.get("asks"):
                self.update(asset, float(d["bids"][0][0]), float(d["asks"][0][0]), ts)
        elif ev == "bts:request_reconnect":
            raise RuntimeError("bitstamp asked us to reconnect")
        elif ev == "bts:error":
            raise RuntimeError(f"bitstamp error: {msg.get('data')}")


class Gemini(Exchange):
    name = "gemini"
    url = "wss://api.gemini.com/v2/marketdata"

    def symbol(self, asset: str) -> str:
        return f"{asset}USD"

    def subscriptions(self) -> list[dict]:
        return [{"type": "subscribe", "subscriptions": [{"name": "l2", "symbols": list(self.symbols)}]}]

    def reset(self) -> None:
        self.books = {a: L2Book() for a in self.assets}

    def handle(self, msg, ts: float) -> None:
        if msg.get("type") != "l2_updates":
            return
        asset = self.symbols.get(msg.get("symbol"))
        if asset is None:
            return
        book = self.books[asset]
        for side, price, size in msg["changes"]:
            book.set(side == "buy", float(price), float(size))
        self.update(asset, book.best_bid, book.best_ask, ts)


EXCHANGES: dict[str, type[Exchange]] = {c.name: c for c in (Coinbase, Kraken, Bitstamp, Gemini)}


# ---------------------------------------------------------------------------------------------
# The feed
# ---------------------------------------------------------------------------------------------

class SpotFeed:
    """Composite spot per asset, sampled at 1 Hz into a ring buffer."""

    def __init__(self, spot_cfg: dict, assets: Sequence[str]):
        self.assets = list(dict.fromkeys(assets))
        self.stale_after = float(spot_cfg.get("stale_after", 5.0))
        self.max_quiet = float(spot_cfg.get("max_quiet", 30.0))
        self.max_dev = float(spot_cfg.get("max_dev", 0.005))
        self.sigma_lookbacks = [int(x) for x in spot_cfg.get("sigma_lookbacks", [60, 300, 1800])]
        self.ret_lookbacks = [int(x) for x in spot_cfg.get("ret_lookbacks", [10, 60, 300])]
        self.exchanges: list[Exchange] = []
        for name in spot_cfg.get("exchanges", list(EXCHANGES)):
            cls = EXCHANGES.get(name)
            if cls is None:
                log.error("unknown spot exchange %r in config; ignored", name)
                continue
            self.exchanges.append(cls(self.assets))
        maxlen = max(self.sigma_lookbacks + self.ret_lookbacks + [WINDOW]) + 120
        self.history: dict[str, History] = {a: History(maxlen) for a in self.assets}
        self._stats: dict[str, tuple[dict[str, float], dict[str, float]]] = {a: ({}, {}) for a in self.assets}
        self._tasks: list[asyncio.Task] = []
        self.max_lag = 0.0       # worst lateness of the 1 Hz sampler since last read

    # ---- lifecycle ------------------------------------------------------------------------
    async def start(self) -> None:
        self._tasks = [asyncio.create_task(ex.run(), name=f"spot-{ex.name}") for ex in self.exchanges]
        self._tasks.append(asyncio.create_task(self._sampler(), name="spot-sampler"))

    async def stop(self) -> None:
        for t in self._tasks:
            t.cancel()
        await asyncio.gather(*self._tasks, return_exceptions=True)
        self._tasks = []

    async def wait_ready(self, timeout: float = 5.0) -> bool:
        """Wait until every exchange has quoted every asset (or `timeout`). Avoids starting on a
        one-venue composite that then jumps as the other venues connect."""
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if all(a in ex.quotes for ex in self.exchanges for a in self.assets):
                return True
            await asyncio.sleep(0.05)
        return False

    # ---- composite ------------------------------------------------------------------------
    def quote_ts(self, ex: Exchange, q: Quote) -> float:
        """Last time this quote was confirmed current (see module docstring)."""
        return max(q.ts, min(ex.last_msg, q.ts + self.max_quiet))

    def fresh(self, asset: str, now: float) -> dict[str, tuple[float, float]]:
        """exchange -> (mid, confirmed ts) for every exchange with a non-stale quote."""
        out: dict[str, tuple[float, float]] = {}
        for ex in self.exchanges:
            q = ex.quotes.get(asset)
            if q is None:
                continue
            ts = self.quote_ts(ex, q)
            if now - ts <= self.stale_after:
                out[ex.name] = (q.mid, ts)
        return out

    def price(self, asset: str, now: float) -> tuple[float, dict[str, float], float] | None:
        """(composite, sources used, freshest ts) or None when every exchange is stale."""
        fresh = self.fresh(asset, now)
        c = composite({k: v[0] for k, v in fresh.items()}, self.max_dev)
        if c is None:
            return None
        return c[0], c[1], max(fresh[k][1] for k in c[1])

    def spot(self, asset: str, now: float | None = None) -> Spot | None:
        now = time.time() if now is None else now
        p = self.price(asset, now)
        if p is None:
            return None
        price, used, ts = p
        sigma, ret = self._stats[asset]
        return Spot(ts=min(round(ts, 3), now), price=sig(price, 9), n_sources=len(used),
                    sources={k: sig(v, 9) for k, v in used.items()}, sigma=dict(sigma), ret=dict(ret))

    # ---- 1 Hz sampling ------------------------------------------------------------------
    async def _sampler(self) -> None:
        while True:
            now = time.time()
            target = math.floor(now) + 1
            await asyncio.sleep(target - now)
            now = time.time()
            self.max_lag = max(self.max_lag, now - target)
            self.sample(int(math.floor(now)), now)

    def sample(self, sec: int, now: float) -> None:
        """Record the composite for second `sec` and refresh sigma / ret."""
        for a in self.assets:
            p = self.price(a, now)
            self.add_sample(a, sec, p[0] if p else None)

    def add_sample(self, asset: str, sec: int, price: float | None) -> None:
        h = self.history[asset]
        h.add(sec, price)
        sigma = {}
        for lb in self.sigma_lookbacks:
            s = h.sigma(lb)
            if s is not None:
                sigma[str(lb)] = sig(s, 4)
        ret = {}
        for lb in self.ret_lookbacks:
            r = h.ret(lb)
            if r is not None:
                ret[str(lb)] = round(r, 7)
        self._stats[asset] = (sigma, ret)

    def seed(self, asset: str, samples: Iterable[tuple[float, float]]) -> int:
        """Warm the ring buffer from recorded (ts, price) pairs, e.g. recent ticks after a restart."""
        h = self.history.get(asset)
        n = 0
        if h is None:
            return 0
        for ts, price in samples:
            sec = int(ts)
            if h.last_sec is None or sec > h.last_sec:
                h.add(sec, price)
                n += 1
        return n

    # ---- settle window --------------------------------------------------------------------
    def window(self, asset: str, close_ts: float, now: float) -> SettleWindow:
        return settle_window(self.history[asset], close_ts, now)

    def window_value(self, asset: str, close_ts: float) -> float | None:
        return window_value(self.history[asset], close_ts)

    # ---- health -----------------------------------------------------------------------------
    def health(self, now: float | None = None) -> dict[str, tuple[bool, str]]:
        now = time.time() if now is None else now
        out = {}
        for ex in self.exchanges:
            fresh = [a for a in self.assets
                     if (q := ex.quotes.get(a)) is not None and now - self.quote_ts(ex, q) <= self.stale_after]
            d = {"fresh": len(fresh), "of": len(self.assets), "conn": ex.connects, "msgs": ex.messages}
            if ex.clock_skew is not None:
                d["clock"] = round(ex.clock_skew, 3)
            if len(fresh) < len(self.assets):
                d["stale"] = [a for a in self.assets if a not in fresh]
                if ex.last_error:
                    d["err"] = ex.last_error[:80]
            out[ex.name] = (len(fresh) == len(self.assets), json.dumps(d, separators=(",", ":")))
        return out
