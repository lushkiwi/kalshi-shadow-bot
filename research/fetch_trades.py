"""Pull every public trade print for a random sample of windows (seeded) -> cache/trades/<ticker>.csv

Usage: python fetch_trades.py N_WINDOWS DAYS_BACK SERIES[,SERIES...] [seed]
Columns: ts (epoch seconds, float), yes_price, count, taker_side
A BTC window has 20-60 thousand prints (1000 per page), so keep N small.
"""
import csv
import json
import random
import sys
import time

from kx import CACHE, KALSHI, get_json, iso_to_ts


def ts_of(s):
    frac = s[19:].rstrip("Z")
    return iso_to_ts(s) + (float("0" + frac) if frac.startswith(".") else 0.0)


def main(n, days, series, seed=7):
    out = CACHE / "trades"
    out.mkdir(exist_ok=True)
    ref = [json.loads(l) for l in open(CACHE / f"markets_{series[0]}.jsonl")]
    last = iso_to_ts(ref[-1]["close_time"])
    closes = sorted({m["close_time"] for m in ref if iso_to_ts(m["close_time"]) > last - days * 86400 and m["result"] in ("yes", "no")})
    random.Random(seed).shuffle(closes)
    pick = set(closes[:n])
    for s in series:
        for m in (json.loads(l) for l in open(CACHE / f"markets_{s}.jsonl")):
            if m["close_time"] not in pick:
                continue
            p = out / f"{m['ticker']}.csv"
            if p.exists():
                continue
            rows, cursor, pages = [], "", 0
            while True:
                url = f"{KALSHI}/markets/trades?ticker={m['ticker']}&limit=1000" + (f"&cursor={cursor}" if cursor else "")
                d = get_json(url, "trades_raw", min_interval=0.3, use_cache=False, cache_ok=lambda d: False)
                for t in d.get("trades", []):
                    rows.append((round(ts_of(t["created_time"]), 3), t["yes_price_dollars"], t["count_fp"], t["taker_side"]))
                cursor = d.get("cursor") or ""
                pages += 1
                if not cursor or not d.get("trades"):
                    break
            rows.sort()
            with open(p, "w", newline="") as f:
                w = csv.writer(f)
                w.writerow(["ts", "yes_price", "count", "taker_side"])
                w.writerows(rows)
            print(m["ticker"], len(rows), pages, flush=True)


if __name__ == "__main__":
    main(int(sys.argv[1]), float(sys.argv[2]), sys.argv[3].split(","), int(sys.argv[4]) if len(sys.argv) > 4 else 7)
