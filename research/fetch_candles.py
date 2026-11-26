"""Pull 1-minute Kalshi candlesticks (yes bid/ask OHLC, trade price OHLC, volume) for settled markets.

Uses the batch endpoint GET /markets/candlesticks (limit: n_tickers * minutes_in_range <= 10,000), so we
request all four assets for 12 consecutive windows per call (48 tickers * 180 min = 8,640).

Usage: python fetch_candles.py START_ISO END_ISO     (window close_time range, e.g. 2026-09-26 2026-11-27)
Writes cache/candles_<SERIES>.jsonl (appends/merges): one line per market:
  {"ticker":..., "c":[[end_ts, bid_o,bid_h,bid_l,bid_c, ask_o,ask_h,ask_l,ask_c, px_o,px_h,px_l,px_c,px_mean, vol, oi], ...]}
"""
import json
import sys
from collections import defaultdict

from kx import CACHE, KALSHI, SERIES, get_json, iso_to_ts

W = 12  # windows per call


def f(x):
    return None if x is None else float(x)


def compact(c):
    b, a, p = c.get("yes_bid", {}), c.get("yes_ask", {}), c.get("price", {})
    g = lambda d, k: f(d.get(k + "_dollars", d.get(k)))
    return [c["end_period_ts"],
            g(b, "open"), g(b, "high"), g(b, "low"), g(b, "close"),
            g(a, "open"), g(a, "high"), g(a, "low"), g(a, "close"),
            g(p, "open"), g(p, "high"), g(p, "low"), g(p, "close"), g(p, "mean"),
            f(c.get("volume_fp", c.get("volume"))), f(c.get("open_interest_fp", c.get("open_interest")))]


def main(start, end):
    by_close = defaultdict(list)
    for s in SERIES:
        for line in open(CACHE / f"markets_{s}.jsonl"):
            m = json.loads(line)
            if start <= m["close_time"] < end and m.get("result") in ("yes", "no"):
                by_close[m["close_time"]].append(m)
    closes = sorted(by_close)
    out = {s: {} for s in SERIES}
    for s in SERIES:  # merge with what is already there
        p = CACHE / f"candles_{s}.jsonl"
        if p.exists():
            for line in open(p):
                r = json.loads(line)
                out[s][r["ticker"]] = r
    # chunk on a fixed grid so cache keys are stable across reruns
    chunks = defaultdict(list)
    for c in closes:
        chunks[iso_to_ts(c) // (900 * W)].append(c)
    n = 0
    for key in sorted(chunks, reverse=True):
        cs = chunks[key]
        ms = [m for c in cs for m in by_close[c]]
        lo = min(iso_to_ts(m["open_time"]) for m in ms)
        hi = max(iso_to_ts(m["close_time"]) for m in ms)
        if (hi - lo) // 60 * len(ms) > 10000:  # irregular open times; split per window
            groups = [[m for m in by_close[c]] for c in cs]
        else:
            groups = [ms]
        for g in groups:
            lo = min(iso_to_ts(m["open_time"]) for m in g)
            hi = max(iso_to_ts(m["close_time"]) for m in g)
            url = (f"{KALSHI}/markets/candlesticks?market_tickers={','.join(sorted(m['ticker'] for m in g))}"
                   f"&start_ts={lo}&end_ts={hi}&period_interval=1")
            try:
                d = get_json(url, "candles", min_interval=0.27)
            except RuntimeError as e:
                print("ERR", e, flush=True)
                continue
            for mk in d.get("markets", []):
                t = mk.get("market_ticker") or mk.get("ticker")
                s = t.split("-")[0]
                out[s][t] = {"ticker": t, "c": [compact(c) for c in mk.get("candlesticks", [])]}
        n += 1
        if n % 25 == 0:
            print(n, len(chunks), cs[0], flush=True)
    for s in SERIES:
        with open(CACHE / f"candles_{s}.jsonl", "w") as fh:
            for t in sorted(out[s]):
                fh.write(json.dumps(out[s][t]) + "\n")
        print(s, len(out[s]))


if __name__ == "__main__":
    main(sys.argv[1], sys.argv[2])
