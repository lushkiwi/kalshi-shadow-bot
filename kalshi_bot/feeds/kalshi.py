"""Kalshi public market data over REST polling.

SHADOW ONLY. This module issues unauthenticated GET requests for public market data and nothing
else: no API key is read, no request is signed, no order endpoint is referenced.

Layout
- pure parsers for the market / order book / trade payloads (unit-tested),
- `KalshiRest`: httpx GET wrapper with a client-side token bucket and retry/backoff,
- `KalshiFeed`: the small interface `LiveSource` consumes, so a WebSocket implementation can
  replace the REST one later without touching anything else,
- `KalshiRestFeed`: discovery + rollover, order book polling, trade polling, settlement polling.

Rate limits (measured 2026-11-26, unauthenticated, per IP; see docs.kalshi.com rate_limits):
token bucket of 600 tokens refilling at ~200 tokens/s. `GET /markets/orderbooks` costs 10 for
any number of tickers, `GET /markets/trades` costs 50 regardless of `limit`, and the CDN-cached
endpoints (`/markets`, `/markets/{ticker}`, `/series/{ticker}`; max-age 5-15 s) carry no charge
headers. Steady state here: 1 order book batch/s (10) + 1 trades request/s (50) = 60 tokens/s,
i.e. ~30% of the refill rate (110/s = 55% during the last minute of a market, when trades are
polled twice as often).
"""
from __future__ import annotations

import asyncio
import logging
import math
import random
import re
import time
from dataclasses import dataclass, field, replace
from datetime import datetime, timezone
from typing import Any, Protocol

import httpx

from kalshi_bot.core import Book, Level, MarketInfo, Side, Trade

log = logging.getLogger(__name__)

DEFAULT_BASE_URL = "https://api.elections.kalshi.com/trade-api/v2"

# Server side: 200 tokens/s refill, 600 burst. We cap ourselves well below both.
BUDGET_RATE = 120.0
BUDGET_BURST = 240.0
COST_BOOKS = 10.0
COST_TRADES = 50.0
COST_CACHED = 1.0      # CDN-cached metadata endpoints: no documented charge, keep a token so they are bounded

TRADES_PAGE = 1000
TRADES_MAX_PAGES = 3
TRADES_MIN_HEADROOM = 150.0   # skip a trades poll when the server-side bucket is known to be below this
TRADES_LOOKBACK = 3           # seconds each trades poll reaches back before the newest print already seen


class KalshiError(Exception):
    pass


class KalshiRejected(KalshiError):
    """A 4xx other than 429: the request itself is wrong, retrying it unchanged cannot help."""


class KalshiRateLimited(KalshiError):
    """429 after the allowed retries."""


# ---------------------------------------------------------------------------------------------
# Parsing (pure)
# ---------------------------------------------------------------------------------------------

def parse_time(s: str) -> float:
    """ISO-8601 UTC ('2026-11-26T06:49:05.27612Z', any number of fractional digits) -> epoch seconds."""
    s = s.strip()
    if s.endswith(("Z", "z")):
        s = s[:-1]
    m = re.fullmatch(r"(\d{4}-\d{2}-\d{2})[T ](\d{2}:\d{2}:\d{2})(?:\.(\d+))?(?:\+00:?00)?", s)
    if not m:
        raise ValueError(f"unparseable time {s!r}")
    base = datetime.strptime(f"{m.group(1)}T{m.group(2)}", "%Y-%m-%dT%H:%M:%S").replace(tzinfo=timezone.utc)
    frac = float("0." + m.group(3)) if m.group(3) else 0.0
    return base.timestamp() + frac


def asset_of(series: str) -> str:
    """KXBTC15M -> BTC."""
    s = series.upper()
    if s.startswith("KX"):
        s = s[2:]
    return re.sub(r"\d+[A-Z]$", "", s) or series


def _f(x: Any) -> float | None:
    if x is None or x == "":
        return None
    try:
        return float(x)
    except (TypeError, ValueError):
        return None


def parse_market(m: dict, series: str | None = None, fee_type: str = "quadratic",
                 fee_multiplier: float = 1.0, asset: str | None = None) -> MarketInfo:
    """Market payload -> MarketInfo. `floor_strike` may be absent right at open -> strike None."""
    ticker = m["ticker"]
    series = series or ticker.split("-", 1)[0]
    return MarketInfo(
        ticker=ticker,
        series=series,
        asset=asset or asset_of(series),
        open_ts=parse_time(m["open_time"]),
        close_ts=parse_time(m["close_time"]),
        strike=_f(m.get("floor_strike")),
        fee_type=fee_type,
        fee_multiplier=float(fee_multiplier),
    )


def parse_levels(raw: list | None, depth: int | None = None) -> tuple[Level, ...]:
    """Kalshi bid levels are [price_str, size_str] ASCENDING by price; return best (highest) first."""
    out: list[Level] = []
    for lvl in reversed(raw or []):
        p, s = float(lvl[0]), float(lvl[1])
        if s <= 0:
            continue
        out.append((round(p, 4), round(s, 2)))
        if depth is not None and len(out) >= depth:
            break
    return tuple(out)


def parse_book(payload: dict, ts: float, depth: int | None = None) -> Book:
    """Accepts either the full response ({'orderbook_fp': {...}}) or the inner object."""
    ob = payload.get("orderbook_fp", payload) or {}
    return Book(ts=ts,
                yes_bids=parse_levels(ob.get("yes_dollars"), depth),
                no_bids=parse_levels(ob.get("no_dollars"), depth))


def parse_trade(t: dict) -> tuple[str, Trade]:
    """Trade payload -> (trade_id, Trade). Trade.taker_side is the outcome the taker went long."""
    side = t.get("taker_outcome_side") or t.get("taker_side")
    if side not in ("yes", "no"):
        raise ValueError(f"bad taker side in trade {t.get('trade_id')!r}: {side!r}")
    yes_price = _f(t.get("yes_price_dollars"))
    if yes_price is None:
        no_price = _f(t.get("no_price_dollars"))
        if no_price is None:
            raise ValueError(f"trade {t.get('trade_id')!r} has no price")
        yes_price = 1.0 - no_price
    return t["trade_id"], Trade(ts=parse_time(t["created_time"]), yes_price=round(yes_price, 4),
                                count=float(t["count_fp"]), taker_side=side)


def parse_result(m: dict) -> tuple[Side, float | None] | None:
    """(result, expiration_value) once the market shows a yes/no result, else None."""
    res = m.get("result")
    if res not in ("yes", "no"):
        return None
    return res, _f(m.get("expiration_value"))


def aggregate_trades(trades: list[Trade]) -> list[Trade]:
    """Collapse prints sharing (whole second, yes_price, taker_side) into one Trade.

    A single taker order sweeping many resting orders prints once per resting order (BTC 15m
    runs ~90 prints/s), which would dominate the size of a tick row. The aggregate keeps what
    fill simulation needs: volume per price per side per second. `ts` is the EARLIEST print in
    the group, so "trade.ts > my order's rest time" still implies all of that volume came later.
    """
    groups: dict[tuple[int, float, str], list[float]] = {}
    for t in trades:
        g = groups.get((int(t.ts), t.yes_price, t.taker_side))
        if g is None:
            groups[(int(t.ts), t.yes_price, t.taker_side)] = [t.ts, t.count]
        else:
            g[0] = min(g[0], t.ts)
            g[1] += t.count
    out = [Trade(ts=v[0], yes_price=k[1], count=round(v[1], 2), taker_side=k[2])  # type: ignore[arg-type]
           for k, v in groups.items()]
    out.sort(key=lambda t: t.ts)
    return out


# ---------------------------------------------------------------------------------------------
# REST client
# ---------------------------------------------------------------------------------------------

class TokenBucket:
    def __init__(self, rate: float, burst: float):
        self.rate, self.burst = rate, burst
        self._tokens = burst
        self._t = time.monotonic()

    def _refill(self) -> None:
        now = time.monotonic()
        self._tokens = min(self.burst, self._tokens + (now - self._t) * self.rate)
        self._t = now

    def try_acquire(self, cost: float) -> bool:
        self._refill()
        if self._tokens >= cost:
            self._tokens -= cost
            return True
        return False

    async def acquire(self, cost: float) -> None:
        cost = min(cost, self.burst)        # a cost above capacity could otherwise never be met
        while not self.try_acquire(cost):
            await asyncio.sleep(max(0.01, (cost - self._tokens) / self.rate))

    def take(self, cost: float) -> None:
        """Spend without waiting (the balance may go negative; later `acquire` calls pay it back)."""
        self._refill()
        self._tokens -= cost


@dataclass
class RestStats:
    requests: int = 0
    errors: int = 0
    rate_limited: int = 0
    last_ok: float = 0.0
    last_error: str = ""
    tokens: float = 0.0         # tokens charged according to the X-RateLimit-Cost headers
    server_remaining: float | None = None
    remaining_at: float = 0.0   # monotonic time of that reading

    def snapshot(self) -> dict:
        return {"req": self.requests, "err": self.errors, "429": self.rate_limited, "tok": round(self.tokens)}


class KalshiRest:
    """Unauthenticated GET-only client. There is deliberately no way to send anything else."""

    def __init__(self, base_url: str = DEFAULT_BASE_URL, timeout: float = 4.0,
                 client: httpx.AsyncClient | None = None,
                 budget_rate: float = BUDGET_RATE, budget_burst: float = BUDGET_BURST):
        self.base_url = base_url.rstrip("/")
        self._own = client is None
        self.client = client or httpx.AsyncClient(
            timeout=httpx.Timeout(timeout, connect=timeout),
            headers={"Accept": "application/json", "User-Agent": "kalshi-shadow-recorder/1.0"},
            limits=httpx.Limits(max_keepalive_connections=8, max_connections=8),
        )
        self.bucket = TokenBucket(budget_rate, budget_burst)
        self.stats = RestStats()

    async def close(self) -> None:
        if self._own:
            await self.client.aclose()

    def server_headroom(self, max_age: float = 3.0) -> float | None:
        """Tokens left in the server-side bucket per the latest X-RateLimit-Remaining, if recent.
        The bucket is per IP, so this also reflects anything else calling Kalshi from this host."""
        if self.stats.server_remaining is None or time.monotonic() - self.stats.remaining_at > max_age:
            return None
        return self.stats.server_remaining

    async def get(self, path: str, params: Any = None, *, cost: float = COST_CACHED, retries: int = 3,
                  retries_429: int | None = None, timeout: float | None = None, urgent: bool = False) -> dict:
        """GET `path`.

        `retries` covers 5xx / network errors / bad JSON, `retries_429` (default: same) covers
        429. Kalshi applies no penalty after a 429, the bucket simply keeps refilling, so those
        retries are short. Requests queue behind our own token bucket, except `urgent` ones
        (the order book poll): those go out immediately, still charged to the bucket so the
        other request types make room, and retry a 429 within 0.1-0.4 s, because an order
        book that arrives a second late is worth little.
        """
        url = self.base_url + path
        if retries_429 is None:
            retries_429 = retries
        last = "?"
        n_err = n_429 = 0
        while True:
            if urgent:
                self.bucket.take(cost)
            else:
                await self.bucket.acquire(cost)
            self.stats.requests += 1
            limited = False
            try:
                kw = {"timeout": timeout} if timeout is not None else {}
                r = await self.client.get(url, params=params, **kw)
            except (httpx.HTTPError, OSError) as e:
                self.stats.errors += 1
                last = self.stats.last_error = f"{type(e).__name__}: {e}"
            else:
                h = r.headers
                if "x-ratelimit-cost" in h:
                    self.stats.tokens += _f(h["x-ratelimit-cost"]) or 0.0
                if "x-ratelimit-remaining" in h:
                    self.stats.server_remaining = _f(h["x-ratelimit-remaining"])
                    self.stats.remaining_at = time.monotonic()
                if r.status_code == 200:
                    try:
                        data = r.json()
                    except ValueError as e:
                        self.stats.errors += 1
                        last = self.stats.last_error = f"bad json: {e}"
                    else:
                        self.stats.last_ok = time.time()
                        return data
                elif r.status_code == 429:
                    self.stats.rate_limited += 1
                    limited = True
                    last = self.stats.last_error = "429 too many requests"
                    if "x-ratelimit-remaining" not in h:
                        self.stats.server_remaining, self.stats.remaining_at = 0.0, time.monotonic()
                elif r.status_code >= 500:
                    self.stats.errors += 1
                    last = self.stats.last_error = f"http {r.status_code}"
                else:
                    self.stats.errors += 1
                    self.stats.last_error = f"http {r.status_code}"
                    raise KalshiRejected(f"GET {path} -> {r.status_code}: {r.text[:200]}")
            if limited:
                n_429 += 1
                if n_429 > retries_429:
                    raise KalshiRateLimited(f"GET {path} -> 429")
                base = 0.1 if urgent else 0.5
                await asyncio.sleep(min(5.0, base * 2 ** (n_429 - 1)) * (0.75 + 0.5 * random.random()))
            else:
                n_err += 1
                if n_err > retries:
                    raise KalshiError(f"GET {path} failed after {n_err} attempts: {last}")
                await asyncio.sleep(min(5.0, 0.25 * 2 ** (n_err - 1)) * (0.5 + random.random()))


# ---------------------------------------------------------------------------------------------
# Feed interface
# ---------------------------------------------------------------------------------------------

@dataclass(frozen=True)
class SettledMarket:
    market: MarketInfo
    result: Side
    expiration_value: float | None


class KalshiFeed(Protocol):
    """What LiveSource needs from Kalshi. Implement this over WebSocket to replace REST polling."""

    async def start(self) -> None: ...
    async def stop(self) -> None: ...

    async def refresh(self) -> None:
        """Bring order books up to date for the tick about to be built (REST: poll now; WS: no-op)."""

    def active(self, now: float) -> list[MarketInfo]:
        """Markets open at `now`. `strike` is the API's floor_strike, None until Kalshi publishes it."""

    def market(self, ticker: str) -> MarketInfo | None: ...

    def book(self, ticker: str) -> Book | None:
        """Latest book; Book.ts is the local receive time. None until one has been received."""

    def take_trades(self, ticker: str) -> tuple[Trade, ...]:
        """Prints received since the previous call, oldest first."""

    def take_settled(self) -> list[SettledMarket]:
        """Markets whose result appeared since the previous call."""

    def watch_settlement(self, market: MarketInfo) -> None:
        """Also resolve this (already closed) market, e.g. one left unsettled by a previous run."""

    def health(self) -> tuple[bool, str]: ...


# ---------------------------------------------------------------------------------------------
# REST implementation
# ---------------------------------------------------------------------------------------------

@dataclass
class _Mkt:
    info: MarketInfo
    book: Book | None = None
    trades: list[Trade] = field(default_factory=list)
    seen: dict[str, float] = field(default_factory=dict)    # trade_id -> ts (pruned)
    trades_from: float = 0.0        # only emit prints at/after this time
    last_trade_ts: float = 0.0
    last_trade_poll: float = 0.0
    settled: bool = False
    next_meta: float = 0.0          # earliest time for the next /markets/{ticker} poll
    meta_fails: int = 0


class KalshiRestFeed:
    def __init__(self, kalshi_cfg: dict, tick_interval: float = 1.0, book_depth: int = 5,
                 rest: KalshiRest | None = None):
        self.cfg = kalshi_cfg
        self.series: list[str] = list(kalshi_cfg.get("series", []))
        self.assets: dict[str, str] = dict(kalshi_cfg.get("assets", {}))
        self.tick_interval = float(tick_interval)
        self.book_depth = int(book_depth)
        self.trade_interval = float(kalshi_cfg.get("trade_poll_interval", 1.0))
        self.aggregate = bool(kalshi_cfg.get("aggregate_trades", True))
        self.schedule_interval = float(kalshi_cfg.get("schedule_interval", 60.0))
        self.rest = rest or KalshiRest(kalshi_cfg.get("base_url", DEFAULT_BASE_URL))
        self._fees: dict[str, tuple[str, float]] = {}
        self._m: dict[str, _Mkt] = {}
        self._settled_out: list[SettledMarket] = []
        self._tasks: list[asyncio.Task] = []
        self._started = time.time()
        self.cache_bust = bool(kalshi_cfg.get("cache_bust", False))
        self.last_book_ok = 0.0
        self.book_errors = 0
        self.trade_skips = 0

    # ---- lifecycle ------------------------------------------------------------------------
    async def start(self) -> None:
        self._started = time.time()
        await asyncio.gather(*(self._load_series(s) for s in self.series))
        for s, r in zip(self.series, await asyncio.gather(*(self._load_schedule(s) for s in self.series),
                                                          return_exceptions=True)):
            if isinstance(r, Exception):
                log.warning("initial schedule load failed for %s: %s (will retry)", s, r)
        self._tasks = [
            asyncio.create_task(self._guard(self._schedule_loop), name="kalshi-schedule"),
            asyncio.create_task(self._guard(self._meta_loop), name="kalshi-meta"),
            asyncio.create_task(self._guard(self._trades_loop), name="kalshi-trades"),
        ]

    async def stop(self) -> None:
        for t in self._tasks:
            t.cancel()
        await asyncio.gather(*self._tasks, return_exceptions=True)
        self._tasks = []
        await self.rest.close()

    async def _guard(self, fn) -> None:
        """Run a loop forever; an unexpected exception is logged and the loop restarts."""
        while True:
            try:
                await fn()
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("kalshi %s crashed; restarting in 1s", fn.__name__)
                await asyncio.sleep(1.0)

    # ---- discovery ------------------------------------------------------------------------
    async def _load_series(self, series: str) -> None:
        try:
            d = await self.rest.get(f"/series/{series}", retries=4)
            s = d.get("series", {})
            self._fees[series] = (str(s.get("fee_type") or "quadratic"), float(s.get("fee_multiplier") or 1.0))
        except Exception as e:
            log.error("could not load series %s (%s); assuming quadratic fees x1", series, e)
            self._fees.setdefault(series, ("quadratic", 1.0))

    async def _load_schedule(self, series: str) -> None:
        """Markets of this series closing within the next 45 minutes (the open one + the next few).

        Upcoming markets exist hours ahead (status 'initialized'), so rollover never depends on
        the 15 s CDN cache of the listing: the next market is known long before it opens and is
        switched on by the clock.
        """
        now = time.time()
        lo = int(now // 900) * 900 + 1      # same URL for a whole 15 minutes, so the CDN can serve it
        d = await self.rest.get("/markets", {"series_ticker": series, "min_close_ts": lo,
                                             "max_close_ts": lo + 3600, "limit": 20}, cost=COST_BOOKS)
        fee_type, fee_mult = self._fees.get(series, ("quadratic", 1.0))
        for raw in d.get("markets", []):
            try:
                info = parse_market(raw, series, fee_type, fee_mult, self.assets.get(series))
            except (KeyError, ValueError) as e:
                log.warning("skipping unparseable market in %s: %s", series, e)
                continue
            if info.close_ts <= now:
                continue
            self._upsert(info, raw)

    def _upsert(self, info: MarketInfo, raw: dict | None = None) -> _Mkt:
        m = self._m.get(info.ticker)
        if m is None:
            m = self._m[info.ticker] = _Mkt(info=info, trades_from=max(self._started, info.open_ts))
        elif info.strike is not None and info.strike != m.info.strike:
            if m.info.strike is not None:
                log.warning("%s strike changed %s -> %s", info.ticker, m.info.strike, info.strike)
            m.info = replace(m.info, strike=info.strike)
        if raw is not None and not m.settled:
            res = parse_result(raw)
            if res is not None:
                self._settle(m, res)
        return m

    def _settle(self, m: _Mkt, res: tuple[Side, float | None]) -> None:
        m.settled = True
        self._settled_out.append(SettledMarket(m.info, res[0], res[1]))

    async def _schedule_loop(self) -> None:
        """Refresh each series' schedule every `schedule_interval`; retry within seconds while a
        series has no open or upcoming market on record (startup failure, API outage)."""
        due = {s: time.time() + self.schedule_interval for s in self.series}
        while True:
            await asyncio.sleep(2.0)
            now = time.time()
            for s in self.series:
                covered = any(m.info.series == s and m.info.close_ts > now + 30 for m in self._m.values())
                if now < due[s] and covered:
                    continue
                if now < due[s] - self.schedule_interval + 5.0:      # at most one retry per 5 s
                    continue
                due[s] = now + self.schedule_interval
                try:
                    await self._load_schedule(s)
                except KalshiError as e:
                    log.warning("schedule refresh failed for %s: %s", s, e)
            self._prune()

    def _prune(self) -> None:
        now = time.time()
        for tk in [tk for tk, m in self._m.items() if m.settled and now - m.info.close_ts > 120]:
            del self._m[tk]

    # ---- strike + settlement polling ----------------------------------------------------
    async def _meta_loop(self) -> None:
        """Poll GET /markets/{ticker} for (a) open markets with no strike yet and (b) closed
        markets with no result yet. The endpoint is CDN-cached for 5 s, so 1 Hz is ample."""
        while True:
            await asyncio.sleep(0.5)
            now = time.time()
            due = [m for m in self._m.values()
                   if not m.settled and now >= m.next_meta
                   and (now >= m.info.close_ts or (now >= m.info.open_ts and m.info.strike is None))]
            if due:
                await asyncio.gather(*(self._poll_meta(m) for m in due))

    async def _poll_meta(self, m: _Mkt) -> None:
        now = time.time()
        late = now - m.info.close_ts
        # fast while a result is expected (a few seconds after close), slower if Kalshi is late
        m.next_meta = now + (1.0 if late < 60 else 5.0 if late < 900 else 60.0)
        # Optional: a throwaway query parameter makes the CDN miss, which shows a new result or
        # strike ~2.5 s sooner on average. Off by default: it deliberately sidesteps Kalshi's cache.
        params = {"_": str(int(now * 2))} if self.cache_bust and late < 60 else None
        try:
            d = await self.rest.get(f"/markets/{m.info.ticker}", params, retries=0)
        except KalshiError as e:
            m.meta_fails += 1
            if m.meta_fails in (5, 50) or m.meta_fails % 500 == 0:
                log.warning("market poll failing for %s (%d): %s", m.info.ticker, m.meta_fails, e)
            return
        m.meta_fails = 0
        raw = d.get("market") or {}
        strike = _f(raw.get("floor_strike"))
        if strike is not None and strike != m.info.strike:
            m.info = replace(m.info, strike=strike)
        if not m.settled:
            res = parse_result(raw)
            if res is not None:
                self._settle(m, res)
            elif raw.get("status") in ("finalized", "settled") and late > 0:
                log.error("%s is %s with result %r; cannot settle it as yes/no",
                          m.info.ticker, raw.get("status"), raw.get("result"))
                m.settled = True

    # ---- order books ------------------------------------------------------------------------
    async def refresh(self) -> None:
        """One order book poll for every open market: a single batch request (cost 10 for any
        number of tickers; a ticker that is not open yet just comes back empty). No retry on
        timeouts or 5xx, the next tick polls again and Book.ts shows the age; a 429 gets two
        quick retries because the bucket refills within milliseconds. If the batch endpoint
        rejects the request, fall back to one request per market."""
        now = time.time()
        tickers = [m.info.ticker for m in self._m.values() if m.info.open_ts <= now < m.info.close_ts]
        if not tickers:
            return
        timeout = max(0.5, min(2.0, 0.8 * self.tick_interval))
        try:
            try:
                d = await self.rest.get("/markets/orderbooks", [("tickers", t) for t in tickers],
                                        cost=COST_BOOKS, retries=0, retries_429=2, timeout=timeout, urgent=True)
            except KalshiRejected as e:
                log.warning("batch order book request rejected (%s); using per-market requests", e)
                await self._refresh_single(tickers, timeout)
                return
            ts = math.floor(time.time() * 1000.0) / 1000.0     # ms, never in the future
            got = set()
            for ob in d.get("orderbooks", []):
                m = self._m.get(ob.get("ticker", ""))
                if m is not None:
                    m.book = parse_book(ob, ts, self.book_depth)
                    got.add(m.info.ticker)
            if got:
                self.last_book_ok = ts
            missing = [t for t in tickers if t not in got]
            if missing:
                await self._refresh_single(missing, timeout)
        except KalshiError as e:
            self.book_errors += 1
            if self.book_errors in (1, 10) or self.book_errors % 100 == 0:
                log.warning("order book poll failed (%d so far): %s", self.book_errors, e)

    async def _refresh_single(self, tickers: list[str], timeout: float) -> None:
        async def one(tk: str) -> None:
            try:
                d = await self.rest.get(f"/markets/{tk}/orderbook", cost=COST_BOOKS, retries=0, retries_429=1,
                                        timeout=timeout, urgent=True)
            except KalshiError:
                self.book_errors += 1
                return
            ts = math.floor(time.time() * 1000.0) / 1000.0     # ms, never in the future
            self._m[tk].book = parse_book(d, ts, self.book_depth)
            self.last_book_ok = ts
        await asyncio.gather(*(one(t) for t in tickers))

    # ---- trades ---------------------------------------------------------------------------
    async def _trades_loop(self) -> None:
        """Round-robin: one trades request per `trade_poll_interval`, least recently polled open
        market first (4 markets -> each every 4 s; every 2 s in the last minute before close).

        Trades are the expensive call (50 tokens) and the least time-critical, so they yield to
        the order books: skipped while the shared per-IP bucket is low, backed off after a 429.
        """
        backoff = 0.0
        while True:
            now = time.time()
            open_ = [m for m in self._m.values() if m.info.open_ts <= now < m.info.close_ts]
            interval = self.trade_interval
            if open_ and min(m.info.close_ts for m in open_) - now < 60.0:
                interval /= 2.0
            headroom = self.rest.server_headroom()
            if open_ and headroom is not None and headroom < TRADES_MIN_HEADROOM:
                self.trade_skips += 1
            elif open_:
                m = min(open_, key=lambda x: x.last_trade_poll)
                m.last_trade_poll = now
                try:
                    await self._poll_trades(m)
                    backoff = 0.0
                except KalshiRateLimited:
                    backoff = min(15.0, max(1.0, backoff * 2))
                    self.trade_skips += 1
                except KalshiError as e:
                    log.debug("trade poll failed for %s: %s", m.info.ticker, e)
            await asyncio.sleep(max(0.05, interval - (time.time() - now), backoff))

    async def _poll_trades(self, m: _Mkt) -> None:
        """Fetch prints newer than the last one seen (newest first, 1000 per page), dedupe by
        trade_id. The window reaches a few seconds back because the API can surface prints
        slightly out of order. All-or-nothing: if a page fails, nothing from this poll is kept,
        so the next poll fetches the same range again instead of leaving a hole."""
        min_ts = int(max(m.trades_from, m.last_trade_ts)) - TRADES_LOOKBACK
        params: dict[str, Any] = {"ticker": m.info.ticker, "limit": TRADES_PAGE, "min_ts": min_ts}
        fresh: list[Trade] = []
        new_ids: list[str] = []
        try:
            for page_no in range(TRADES_MAX_PAGES):
                d = await self.rest.get("/markets/trades", params, cost=COST_TRADES, retries=1, retries_429=0)
                page = d.get("trades", [])
                for raw in page:
                    try:
                        tid, tr = parse_trade(raw)
                    except (KeyError, ValueError) as e:
                        log.debug("bad trade: %s", e)
                        continue
                    if tid in m.seen:
                        continue
                    m.seen[tid] = tr.ts
                    new_ids.append(tid)
                    if tr.ts >= m.trades_from:
                        fresh.append(tr)
                cursor = d.get("cursor")
                if len(page) < TRADES_PAGE or not cursor:
                    break
                if page_no == TRADES_MAX_PAGES - 1:
                    log.warning("%s: more than %d prints since the last poll; the oldest are dropped",
                                m.info.ticker, TRADES_PAGE * TRADES_MAX_PAGES)
                params = {**params, "cursor": cursor}
        except BaseException:
            for tid in new_ids:
                m.seen.pop(tid, None)
            raise
        if fresh:
            fresh.sort(key=lambda t: t.ts)
            m.last_trade_ts = max(m.last_trade_ts, fresh[-1].ts)
            m.trades.extend(aggregate_trades(fresh) if self.aggregate else fresh)
        if len(m.seen) > 5000:
            cut = m.last_trade_ts - 3 * TRADES_LOOKBACK
            m.seen = {k: v for k, v in m.seen.items() if v >= cut}

    # ---- interface ------------------------------------------------------------------------
    def active(self, now: float) -> list[MarketInfo]:
        return [m.info for m in self._m.values() if m.info.open_ts <= now < m.info.close_ts and not m.settled]

    def market(self, ticker: str) -> MarketInfo | None:
        m = self._m.get(ticker)
        return m.info if m else None

    def book(self, ticker: str) -> Book | None:
        m = self._m.get(ticker)
        return m.book if m else None

    def take_trades(self, ticker: str) -> tuple[Trade, ...]:
        m = self._m.get(ticker)
        if m is None or not m.trades:
            return ()
        out, m.trades = tuple(m.trades), []
        return out

    def take_settled(self) -> list[SettledMarket]:
        out, self._settled_out = self._settled_out, []
        return out

    def watch_settlement(self, market: MarketInfo) -> None:
        if market.ticker not in self._m:
            self._m[market.ticker] = _Mkt(info=market, trades_from=float("inf"))

    def health(self) -> tuple[bool, str]:
        now = time.time()
        age = now - self.last_book_ok if self.last_book_ok else float("inf")
        n_open = len(self.active(now))
        ok = n_open > 0 and age < max(5.0, 5 * self.tick_interval)
        s = self.rest.stats.snapshot()
        s.update(open=n_open, book_age=round(age, 1) if age != float("inf") else None,
                 book_err=self.book_errors, trade_skip=self.trade_skips, pending=sum(1 for m in self._m.values()
                                                        if not m.settled and now >= m.info.close_ts))
        if self.rest.stats.last_error and not ok:
            s["last"] = self.rest.stats.last_error[:80]
        return ok, _compact(s)


def _compact(d: dict) -> str:
    import json
    return json.dumps(d, separators=(",", ":"))
