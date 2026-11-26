"""Live event source: Kalshi order books + spot composite -> Tick / Settlement events, recorded.

SHADOW ONLY: this reads public market data and writes to the local SQLite store. Nothing here
can send an order.

    src = LiveSource(store, cfg["bot"], cfg["kalshi"], cfg["spot"])
    async with contextlib.aclosing(src.events()) as events:
        async for ev in events: ...

Each `tick_interval` the source polls the books, then yields any Settlement that arrived and one
Tick per open market that has a book and a spot price. Staleness is never hidden: `Book.ts` is
when that book was received and `Spot.ts` when the freshest contributing quote was last
confirmed, so `tick.ts - tick.book.ts` and `tick.ts - tick.spot.ts` are the true ages.

Standalone:  python -m kalshi_bot.feeds.live --db data/smoke.db --seconds 120
"""
from __future__ import annotations

import argparse
import asyncio
import contextlib
import json
import logging
import math
import time
from dataclasses import dataclass, replace
from typing import AsyncIterator

from kalshi_bot.core import Event, MarketInfo, Settlement, Tick
from kalshi_bot.feeds.kalshi import KalshiFeed, KalshiRestFeed, asset_of
from kalshi_bot.feeds.record import MARKET_COLUMNS, Recorder, row_to_market, strike_visible_from
from kalshi_bot.feeds.spot import BasisTracker, SpotFeed

log = logging.getLogger(__name__)

FLUSH_EVERY = 2.0             # seconds between DB commits
PENDING_MAX_AGE = 7 * 86400   # unsettled markets from earlier runs older than this are left alone


@dataclass
class _Link:
    """What we know about a market for chaining it to the next one in its series."""
    ticker: str
    settled_ts: float | None = None
    expiration_value: float | None = None


def _same(a: float | None, b: float | None) -> bool:
    return a is not None and b is not None and abs(a - b) <= 1e-9 * max(1.0, abs(b))


class LiveSource:
    def __init__(self, store, bot_cfg: dict, kalshi_cfg: dict, spot_cfg: dict,
                 kalshi: KalshiFeed | None = None, spot: SpotFeed | None = None):
        self.store = store
        self.interval = float(bot_cfg.get("tick_interval", 1.0))
        self.depth = int(bot_cfg.get("book_depth", 5))
        series = list(kalshi_cfg.get("series", []))
        amap = dict(kalshi_cfg.get("assets", {}))
        self.assets = list(dict.fromkeys(amap.get(s) or asset_of(s) for s in series))
        self.kalshi: KalshiFeed = kalshi or KalshiRestFeed(kalshi_cfg, self.interval, self.depth)
        self.spot: SpotFeed = spot or SpotFeed(spot_cfg, self.assets)
        self.rec = Recorder(store)
        self.basis = BasisTracker()
        self._chain: dict[tuple[str, float], _Link] = {}     # (series, close_ts) -> link
        self._strike: dict[str, float | None] = {}           # ticker -> strike as stored in `markets`
        self._api_strike: dict[str, float | None] = {}       # ticker -> floor_strike as last seen
        self._shown: dict[str, MarketInfo] = {}              # ticker -> MarketInfo last put in a Tick
        self._open: dict[str, MarketInfo] = {}
        self._our: dict[str, float | None] = {}              # ticker -> our 60 s average, set at close
        self._warned: set[str] = set()
        self._running = False
        # health counters, reset every heartbeat
        self._hb_minute: int | None = None
        self._hb_ticks = 0
        self._hb_lag = 0.0
        self._hb_cycle = 0.0
        self._hb_skipped = 0
        self.ticks_emitted = 0
        self.settlements_emitted = 0

    # ---- startup / shutdown -------------------------------------------------------------
    async def _start(self) -> None:
        self._running = True
        now = time.time()
        self.basis.load(self.store)
        for r in self.store.query(f"SELECT {MARKET_COLUMNS} FROM markets WHERE close_ts > ?", (now - PENDING_MAX_AGE,)):
            info = row_to_market(r)
            if r["close_ts"] > now - 3600:
                self._chain[(info.series, info.close_ts)] = _Link(info.ticker, r["settled_ts"], r["expiration_value"])
                self._strike[info.ticker] = info.strike
            if r["result"] is None and info.close_ts <= now:
                # left unsettled by a previous run: resolve it so downstream positions get settled
                self._our[info.ticker] = r["our_value"]
                self._strike[info.ticker] = info.strike
                self.kalshi.watch_settlement(info)
        self._seed_spot(now)
        await self.spot.start()
        await self.kalshi.start()
        if not await self.spot.wait_ready(5.0):
            log.warning("starting with some spot exchanges not yet quoting: %s",
                        {k: v[1] for k, v in self.spot.health().items() if not v[0]})

    def _seed_spot(self, now: float) -> None:
        """Warm the 1 Hz ring buffers from recently recorded ticks so a restart does not cost
        30 minutes of sigma history."""
        span = max(h.maxlen for h in self.spot.history.values()) if self.spot.history else 0
        if not span:
            return
        per_asset: dict[str, list[tuple[float, float]]] = {}
        rows = self.store.db.execute(
            "SELECT m.asset, t.ts, t.spot FROM ticks t JOIN markets m ON m.ticker = t.ticker "
            "WHERE t.ts >= ? ORDER BY t.ts", (now - span,))
        for asset, ts, price in rows:
            per_asset.setdefault(asset, []).append((ts, price))
        for asset, samples in per_asset.items():
            n = self.spot.seed(asset, samples)
            if n:
                log.info("seeded %d s of %s spot history from the store", n, asset)

    async def _stop(self) -> None:
        if not self._running:
            return
        self._running = False
        with contextlib.suppress(Exception):
            self.rec.flush()
        for feed in (self.kalshi, self.spot):
            try:
                await feed.stop()
            except Exception:
                log.exception("error stopping %s", type(feed).__name__)

    # ---- main loop ------------------------------------------------------------------------
    async def events(self) -> AsyncIterator[Event]:
        last_flush = time.time()
        try:
            await self._start()
            next_t = math.ceil(time.time() / self.interval) * self.interval
            while True:
                delay = next_t - time.time()
                if delay > 0:
                    await asyncio.sleep(delay)
                began = time.time()
                self._hb_lag = max(self._hb_lag, began - next_t)
                await self.kalshi.refresh()
                now = math.ceil(time.time() * 1000.0) / 1000.0     # ms, never earlier than a receive time

                self._close_markets(now)
                for s in self._settlements(now):
                    self.settlements_emitted += 1
                    yield s
                for t in self._ticks(now):
                    self.ticks_emitted += 1
                    self._hb_ticks += 1
                    yield t

                done = time.time()
                self._hb_cycle = max(self._hb_cycle, done - began)
                self._heartbeats(done)
                if done - last_flush >= FLUSH_EVERY:
                    self.rec.flush()
                    last_flush = done
                next_t += self.interval
                if next_t < done:      # fell behind (slow consumer or stalled loop): skip, do not burst
                    missed = math.floor((done - next_t) / self.interval) + 1
                    self._hb_skipped += missed
                    next_t += missed * self.interval
        finally:
            await self._stop()

    # ---- markets --------------------------------------------------------------------------
    def _remember(self, info: MarketInfo) -> None:
        """Keep the `markets` row and our strike bookkeeping current for an open market.

        `info.strike` is Kalshi's floor_strike (None for the first seconds). The stored strike is
        that, or until it shows up the previous market's expiration_value, which is the same
        number by Kalshi's rules; a disagreement is logged.
        """
        tk = info.ticker
        new = tk not in self._api_strike
        prev = self._chain.get((info.series, info.open_ts))
        if new:
            self._chain.setdefault((info.series, info.close_ts), _Link(tk))
        api = info.strike
        if api is not None and prev is not None and prev.expiration_value is not None \
                and not _same(api, prev.expiration_value) and tk not in self._warned:
            self._warned.add(tk)
            log.warning("%s strike %s != previous market %s expiration_value %s",
                        tk, api, prev.ticker, prev.expiration_value)
        stored = api if api is not None else self._strike.get(tk)
        if stored is None and prev is not None:
            stored = prev.expiration_value
        if new or stored != self._strike.get(tk) or api != self._api_strike.get(tk):
            self._strike[tk] = stored
            self._api_strike[tk] = api
            self.rec.market(replace(info, strike=stored))

    def _visible(self, info: MarketInfo, now: float) -> MarketInfo:
        """The MarketInfo a Tick at `now` carries (see record.strike_visible_from)."""
        prev = self._chain.get((info.series, info.open_ts))
        strike = self._strike.get(info.ticker)
        if strike is not None and now < strike_visible_from(info.open_ts, prev is not None,
                                                           prev.settled_ts if prev else None):
            strike = None
        shown = self._shown.get(info.ticker)
        if shown is None or shown.strike != strike:
            shown = self._shown[info.ticker] = replace(info, strike=strike)
        return shown

    def _close_markets(self, now: float) -> None:
        for tk, info in list(self._open.items()):
            if now >= info.close_ts:
                self._close(info)

    def _close(self, info: MarketInfo) -> None:
        """The averaging window is over: fix our 60 s value now and store it straight away, so it
        is not lost if the process restarts before Kalshi publishes the result."""
        tk = info.ticker
        self._open.pop(tk, None)
        self._shown.pop(tk, None)
        self._api_strike.pop(tk, None)
        ours = self.spot.window_value(info.asset, info.close_ts)
        self._our[tk] = ours
        self.rec.our_value(tk, ours)

    def _settlements(self, now: float) -> list[Settlement]:
        out = []
        for sm in self.kalshi.take_settled():
            m = sm.market
            strike = m.strike if m.strike is not None else self._strike.get(m.ticker)
            m = replace(m, strike=strike)
            if m.ticker in self._open:          # result arrived before our clock said closed
                self._close(self._open[m.ticker])
            s = Settlement(ts=now, market=m, result=sm.result, expiration_value=sm.expiration_value,
                           our_value=self._our.pop(m.ticker, None))
            self.rec.settlement(s)
            self._strike.pop(m.ticker, None)
            link = self._chain.setdefault((m.series, m.close_ts), _Link(m.ticker))
            link.settled_ts, link.expiration_value = now, sm.expiration_value
            err = self.basis.add(m.asset, s.our_value, s.expiration_value)
            log.info("settled %s %s official=%s ours=%s err=%s", m.ticker, s.result, s.expiration_value,
                     s.our_value, f"{err * 1e4:+.2f}bp" if err is not None else "n/a")
            out.append(s)
        # forget links nothing can chain to any more
        for key in [k for k in self._chain if k[1] < now - 3600]:
            del self._chain[key]
        return out

    def _ticks(self, now: float) -> list[Tick]:
        out = []
        for info in sorted(self.kalshi.active(now), key=lambda m: m.ticker):
            self._remember(info)
            self._open[info.ticker] = info
            book = self.kalshi.book(info.ticker)
            if book is None:
                continue
            spot = self.spot.spot(info.asset, now)
            if spot is None:
                continue
            t = Tick(ts=now, market=self._visible(info, now), book=book, spot=spot,
                     window=self.spot.window(info.asset, info.close_ts, now),
                     basis=self.basis.get(info.asset),
                     trades=self.kalshi.take_trades(info.ticker))
            self.rec.tick(t)
            out.append(t)
        return out

    # ---- health -----------------------------------------------------------------------------
    def _heartbeats(self, now: float) -> None:
        minute = int(now // 60)
        if minute == self._hb_minute:
            return
        self._hb_minute = minute
        ts = round(now, 3)
        ok, detail = self.kalshi.health()
        self.rec.heartbeat(ts, "kalshi", ok, detail)
        for name, (ex_ok, ex_detail) in self.spot.health(now).items():
            self.rec.heartbeat(ts, f"spot:{name}", ex_ok, ex_detail)
        d = {"ticks": self._hb_ticks, "open": len(self._open), "lag": round(self._hb_lag, 3),
             "cycle": round(self._hb_cycle, 3), "skipped": self._hb_skipped,
             "sampler_lag": round(self.spot.max_lag, 3)}
        self.rec.heartbeat(ts, "engine", self._hb_skipped == 0 and (self._hb_ticks > 0 or not self._open),
                           json.dumps(d, separators=(",", ":")))
        self._hb_ticks, self._hb_lag, self._hb_cycle, self._hb_skipped = 0, 0.0, 0.0, 0
        self.spot.max_lag = 0.0


# ---------------------------------------------------------------------------------------------
# Standalone runner
# ---------------------------------------------------------------------------------------------

def _fmt_tick(t: Tick) -> str:
    yb, ya = t.book.best_bid("yes"), t.book.best_ask("yes")
    sg = " ".join(f"{k}:{v:.2e}" for k, v in t.spot.sigma.items()) or "warming"
    win = f" win={t.window.n}/{t.window.avg_so_far:.6g}" if t.window.n else ""
    return (f"{time.strftime('%H:%M:%S', time.gmtime(t.ts))} {t.market.ticker:<26} tau={t.tau:6.1f}s "
            f"strike={t.market.strike} yes={yb if yb is not None else '-'}/{ya if ya is not None else '-'} "
            f"spot={t.spot.price:.6g} n={t.spot.n_sources} sigma[{sg}]{win} "
            f"book_age={t.ts - t.book.ts:.2f}s spot_age={t.ts - t.spot.ts:.2f}s "
            f"basis={t.basis.bias * 1e4:+.2f}±{t.basis.std * 1e4:.2f}bp(n={t.basis.n}) trades={len(t.trades)}")


def _fmt_settlement(s: Settlement) -> str:
    err = ""
    if s.our_value and s.expiration_value:
        err = f" err={(s.our_value / s.expiration_value - 1) * 1e4:+.2f}bp"
    return (f"{time.strftime('%H:%M:%S', time.gmtime(s.ts))} SETTLED {s.market.ticker} result={s.result} "
            f"strike={s.market.strike} official={s.expiration_value} ours={s.our_value}{err} "
            f"(+{s.ts - s.market.close_ts:.1f}s after close)")


async def _run(args) -> None:
    import tomllib
    from pathlib import Path

    from kalshi_bot.store import Store

    cfg_path = Path(args.config)
    cfg = tomllib.loads(cfg_path.read_text()) if cfg_path.exists() else {}
    bot = cfg.get("bot", {})
    kalshi = cfg.get("kalshi", {"series": ["KXBTC15M", "KXETH15M", "KXSOL15M", "KXXRP15M"]})
    spot = cfg.get("spot", {})
    store = Store(args.db)
    src = LiveSource(store, bot, kalshi, spot)
    print(f"live source -> {args.db}; series={kalshi.get('series')} "
          f"exchanges={[e.name for e in src.spot.exchanges]}", flush=True)
    last_print: dict[str, float] = {}
    counts: dict[str, int] = {}
    t0 = time.time()
    try:
        async with asyncio.timeout(args.seconds if args.seconds > 0 else None):
            async with contextlib.aclosing(src.events()) as events:
                async for ev in events:
                    if isinstance(ev, Settlement):
                        print(_fmt_settlement(ev), flush=True)
                        continue
                    counts[ev.market.ticker] = counts.get(ev.market.ticker, 0) + 1
                    if ev.ts - last_print.get(ev.market.asset, 0.0) >= args.every:
                        last_print[ev.market.asset] = ev.ts
                        print(_fmt_tick(ev), flush=True)
    except TimeoutError:
        pass
    finally:
        dt = time.time() - t0
        print(f"stopped after {dt:.0f}s: {src.ticks_emitted} ticks, {src.settlements_emitted} settlements", flush=True)
        for tk, n in sorted(counts.items()):
            print(f"  {tk}: {n} ticks", flush=True)
        store.close()


def main() -> None:
    from pathlib import Path
    root = Path(__file__).resolve().parents[2]
    ap = argparse.ArgumentParser(description="Run the live data source standalone (shadow only: records, never trades).")
    ap.add_argument("--db", default=str(root / "data" / "smoke.db"))
    ap.add_argument("--seconds", type=float, default=60.0, help="how long to run; 0 = until interrupted")
    ap.add_argument("--every", type=float, default=10.0, help="seconds between summary lines per market")
    ap.add_argument("--config", default=str(root / "config.toml"))
    ap.add_argument("-v", "--verbose", action="store_true")
    args = ap.parse_args()
    logging.basicConfig(level=logging.DEBUG if args.verbose else logging.INFO,
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("httpcore").setLevel(logging.WARNING)
    logging.getLogger("websockets").setLevel(logging.WARNING)
    with contextlib.suppress(KeyboardInterrupt):
        asyncio.run(_run(args))


if __name__ == "__main__":
    main()
