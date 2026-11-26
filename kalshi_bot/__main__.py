"""Command line for the shadow bot.

    python -m kalshi_bot run                      live shadow trading (records data, simulates orders)
    python -m kalshi_bot replay --label NAME      re-run strategies over recorded ticks
    python -m kalshi_bot status                   one-screen health check
    python -m kalshi_bot.report ...               evaluation report (see report.py)

SHADOW ONLY: nothing here can send an order to Kalshi.
"""
from __future__ import annotations

import argparse
import asyncio
import contextlib
import json
import logging
import signal
import sqlite3
import sys
import time
import tomllib
from pathlib import Path

from .broker import ShadowBroker
from .core import Settlement
from .engine import Engine
from .store import Store
from .strategies import build_strategies

ROOT = Path(__file__).resolve().parent.parent
log = logging.getLogger("kalshi_bot")


def load_config(path: str | Path) -> dict:
    cfg = tomllib.loads(Path(path).read_text())
    for key in ("bot", "kalshi", "spot", "broker"):
        cfg.setdefault(key, {})
    cfg.setdefault("strategy", [])
    return cfg


def _db_path(cfg: dict, override: str | None) -> Path:
    p = Path(override or cfg["bot"].get("db", "data/kalshi.db"))
    return p if p.is_absolute() else ROOT / p


def _setup_logging(verbose: bool) -> None:
    logging.basicConfig(level=logging.DEBUG if verbose else logging.INFO,
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    for noisy in ("httpx", "httpcore", "websockets"):
        logging.getLogger(noisy).setLevel(logging.WARNING)


# ---- run ------------------------------------------------------------------------------------

async def _run_live(args) -> None:
    from .feeds.live import LiveSource

    cfg = load_config(args.config)
    store = Store(_db_path(cfg, args.db))
    strategies = build_strategies(cfg["strategy"])
    broker = ShadowBroker(store, cfg["broker"], run="live")
    engine = Engine(strategies, broker)
    source = LiveSource(store, cfg["bot"], cfg["kalshi"], cfg["spot"])
    log.info("shadow bot started: db=%s strategies=%s", store.path,
             [f"{s.name}@{s.version}" for s in strategies])

    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        loop.add_signal_handler(sig, stop.set)

    async def pump() -> None:
        last_status = time.time()
        async with contextlib.aclosing(source.events()) as events:
            async for ev in events:
                engine.handle(ev)
                if isinstance(ev, Settlement):
                    log.info("settled %s -> %s (official %s, ours %s)", ev.market.ticker, ev.result,
                             ev.expiration_value, ev.our_value)
                now = time.time()
                if now - last_status >= 300:
                    last_status = now
                    pnl = {k: round(v["realized_pnl"], 2) for k, v in broker.summary().items()}
                    log.info("status: ticks=%d settlements=%d errors=%s realized_pnl=%s", engine.n_ticks,
                             engine.n_settlements, {k: v for k, v in engine.error_counts().items() if v}, pnl)

    task = asyncio.create_task(pump())
    stopper = asyncio.create_task(stop.wait())
    try:
        done, _ = await asyncio.wait({task, stopper}, return_when=asyncio.FIRST_COMPLETED)
        if task in done:
            task.result()   # surface a crash so launchd restarts us
    finally:
        for t in (task, stopper):
            t.cancel()
        with contextlib.suppress(asyncio.CancelledError, Exception):
            await task
        with contextlib.suppress(Exception):
            broker.flush()
        store.commit()
        store.close()
        log.info("shadow bot stopped")


# ---- replay ---------------------------------------------------------------------------------

def _parse_when(s: str | None) -> float | None:
    """Epoch seconds, ISO-8601, or an age like 24h / 90m / 7d (meaning that long ago)."""
    if not s:
        return None
    units = {"m": 60.0, "h": 3600.0, "d": 86400.0}
    if s[-1] in units and s[:-1].replace(".", "", 1).isdigit():
        return time.time() - float(s[:-1]) * units[s[-1]]
    try:
        return float(s)
    except ValueError:
        from datetime import datetime, timezone
        dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
        return (dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)).timestamp()


def _replay(args) -> None:
    """Replay recorded ticks through the strategies in a config file.

    Ticks are read from the live database (read-only). Orders and fills go to a separate
    replay database so a replay can never slow down or corrupt live recording.
    """
    from .feeds.replay import ReplaySource

    cfg = load_config(args.config)
    src_store = Store(_db_path(cfg, args.db), readonly=True)
    out_path = Path(args.out_db) if args.out_db else ROOT / "data" / "replay.db"
    out = Store(out_path)
    run = f"replay:{args.label}"

    blocks = cfg["strategy"]
    if args.only:
        blocks = [b for b in blocks if b["name"] in set(args.only)]
    strategies = build_strategies(blocks)
    broker = ShadowBroker(out, {**cfg["broker"], "commit_interval": 5.0, "commit_every": 5000}, run=run)
    broker.clear_run()
    out.execute("DELETE FROM strategy_versions")   # replay db: versions describe the latest replay configs
    out.commit()
    engine = Engine(strategies, broker)

    # The report needs market rows (close times, results) next to the fills.
    cols = [r[1] for r in src_store.query("PRAGMA table_info(markets)")]
    rows = src_store.query(f"SELECT {','.join(cols)} FROM markets")
    out.executemany(f"INSERT OR REPLACE INTO markets ({','.join(cols)}) VALUES ({','.join('?' * len(cols))})",
                    [tuple(r) for r in rows])
    out.commit()

    t0 = time.time()
    n = 0
    for ev in ReplaySource(src_store, _parse_when(args.since), _parse_when(args.until)).events():
        engine.handle(ev)
        n += 1
    broker.flush()
    out.commit()
    dt = time.time() - t0
    summary = broker.summary()
    print(f"replayed {n} events ({engine.n_ticks} ticks, {engine.n_settlements} settlements) in {dt:.1f}s "
          f"as run '{run}' -> {out_path}")
    for name, s in summary.items():
        print(f"  {name:18s} realized_pnl={s['realized_pnl']:+9.2f} open_cost={s['open_cost']:8.2f} "
              f"rejected={int(s['rejected'])}")
    errs = {k: v for k, v in engine.error_counts().items() if v}
    if errs:
        print(f"  ERRORS: {errs}")
    print(f"report: .venv/bin/python -m kalshi_bot.report --db {out_path} --run '{run}' --stdout")
    src_store.close()
    out.close()


# ---- status ---------------------------------------------------------------------------------

def _status(args) -> None:
    cfg = load_config(args.config)
    path = _db_path(cfg, args.db)
    if not path.exists():
        print(f"no database at {path}: the bot has not run yet")
        sys.exit(1)
    try:
        store = Store(path, readonly=True)
        now = time.time()
        last = store.query("SELECT MAX(ts) AS ts FROM ticks")[0]["ts"]
        out = {
            "db": str(path),
            "db_mb": round(sum(p.stat().st_size for p in path.parent.glob(path.name + "*")) / 1e6, 1),
            "last_tick_age_s": None if last is None else round(now - last, 1),
            "ticks_last_5m": store.query("SELECT COUNT(*) AS n FROM ticks WHERE ts > ?", (now - 300,))[0]["n"],
            "expected_ticks_last_5m": int(300 / float(cfg["bot"].get("tick_interval", 1.0))
                                          * len(cfg["kalshi"].get("series", []))),
            "markets_settled": store.query("SELECT COUNT(*) AS n FROM markets WHERE result IS NOT NULL")[0]["n"],
            "markets_unsettled_past_close": store.query(
                "SELECT COUNT(*) AS n FROM markets WHERE result IS NULL AND close_ts < ?", (now - 120,))[0]["n"],
            "live_fills": store.query("SELECT COUNT(*) AS n FROM fills WHERE run = 'live'")[0]["n"],
            "live_pnl_by_strategy": {
                f"{r['strategy']}@{r['version']}": round(r["pnl"] or 0.0, 2) for r in store.query(
                    "SELECT strategy, version, SUM(pnl) AS pnl FROM fills WHERE run = 'live' "
                    "GROUP BY strategy, version")},
        }
        hb = store.query("SELECT ts, detail FROM heartbeats WHERE component = 'engine' ORDER BY ts DESC LIMIT 1")
    except sqlite3.Error as e:
        print(f"database error: {e}")
        sys.exit(1)
    # The engine writes a heartbeat every minute even when Kalshi has no market open (weekly
    # maintenance, Thursdays about 08:00-10:00 UTC). Then there are no ticks, and that is healthy.
    hb_age = None if not hb else now - hb[0]["ts"]
    open_markets = None
    if hb:
        with contextlib.suppress(ValueError, TypeError):
            open_markets = json.loads(hb[0]["detail"]).get("open")
    out["engine_heartbeat_age_s"] = None if hb_age is None else round(hb_age, 1)
    out["open_markets"] = open_markets
    ticking = out["last_tick_age_s"] is not None and out["last_tick_age_s"] < 30
    idle = hb_age is not None and hb_age < 180 and open_markets == 0
    out["state"] = "recording" if ticking else "idle: bot is up, Kalshi has no open market" if idle else "down or stale"
    healthy = ticking or idle
    out["healthy"] = healthy
    print(json.dumps(out, indent=2))
    sys.exit(0 if healthy else 2)


def main() -> None:
    ap = argparse.ArgumentParser(prog="kalshi_bot", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--config", default=str(ROOT / "config.toml"))
    ap.add_argument("--db", default=None, help="override [bot].db")
    ap.add_argument("-v", "--verbose", action="store_true")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("run", help="live shadow trading")
    rp = sub.add_parser("replay", help="re-run strategies over recorded ticks")
    rp.add_argument("--label", required=True, help="run is stored as replay:<label>")
    rp.add_argument("--since", help="epoch, ISO time, or age like 24h / 7d")
    rp.add_argument("--until")
    rp.add_argument("--only", nargs="*", help="strategy names to include (default: all enabled)")
    rp.add_argument("--out-db", help="where replay orders/fills go (default data/replay.db)")
    sub.add_parser("status", help="health check; exit code 0 healthy, 2 stale, 1 no data")
    args = ap.parse_args()
    _setup_logging(args.verbose)
    if args.cmd == "run":
        asyncio.run(_run_live(args))
    elif args.cmd == "replay":
        _replay(args)
    elif args.cmd == "status":
        _status(args)


if __name__ == "__main__":
    main()
