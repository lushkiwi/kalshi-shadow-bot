"""Public spot data.

  python fetch_spot.py coinbase START_DATE END_DATE   -> cache/cb_<PRODUCT>_1m.csv  (ts,open,high,low,close,vol; ts = minute START, UTC)
  python fetch_spot.py binance  START_DATE END_DATE   -> cache/binance/<SYM>-1s-<date>.zip (bulk 1-second klines from data.binance.vision)
  python fetch_spot.py cbtrades HOURS                 -> cache/cbtrades_<PRODUCT>.csv (every Coinbase trade for the last HOURS hours: ts,price,size)

Dates are YYYY-MM-DD (UTC, end exclusive).
"""
import calendar
import csv
import sys
import time
from concurrent.futures import ThreadPoolExecutor

import httpx

from kx import CACHE, UA, get_json

CB = "https://api.exchange.coinbase.com"
PRODUCTS = ["BTC-USD", "ETH-USD", "SOL-USD", "XRP-USD"]
BSYMS = ["BTCUSDT", "ETHUSDT", "SOLUSDT", "XRPUSDT"]


def d2ts(d):
    return calendar.timegm(time.strptime(d, "%Y-%m-%d"))


def coinbase(start, end):
    for prod in PRODUCTS:
        rows = {}
        t = d2ts(start)
        e = min(d2ts(end), int(time.time() - 120) // 60 * 60)
        step = 300 * 60
        while t < e:
            t1 = min(t + step, e)
            # Coinbase includes both endpoints; ask for [t, t1-60]
            url = f"{CB}/products/{prod}/candles?granularity=60&start={t}&end={t1 - 60}"
            fresh = t1 > time.time() - 3600
            d = get_json(url, "coinbase", min_interval=0.12, use_cache=not fresh, cache_ok=lambda d: not fresh)
            for ts, lo, hi, op, cl, vol in d:
                rows[ts] = (ts, op, hi, lo, cl, vol)
            t = t1
        with open(CACHE / f"cb_{prod}_1m.csv", "w", newline="") as f:
            w = csv.writer(f)
            w.writerow(["ts", "open", "high", "low", "close", "vol"])
            for ts in sorted(rows):
                w.writerow(rows[ts])
        print(prod, len(rows), flush=True)


def binance(start, end):
    out = CACHE / "binance"
    out.mkdir(exist_ok=True)
    jobs = []
    t = d2ts(start)
    while t < d2ts(end):
        day = time.strftime("%Y-%m-%d", time.gmtime(t))
        for s in BSYMS:
            jobs.append((s, day))
        t += 86400

    def one(job):
        s, day = job
        p = out / f"{s}-1s-{day}.zip"
        if p.exists():
            return
        url = f"https://data.binance.vision/data/spot/daily/klines/{s}/1s/{s}-1s-{day}.zip"
        for _ in range(4):
            try:
                r = httpx.get(url, headers=UA, timeout=60)
                if r.status_code == 200:
                    p.write_bytes(r.content)
                    return
                if r.status_code == 404:
                    print("404", s, day, flush=True)
                    return
            except httpx.HTTPError:
                pass
            time.sleep(2)

    with ThreadPoolExecutor(4) as ex:
        list(ex.map(one, jobs))
    print("binance done", len(jobs))


def _dump(path, rows):
    tmp = path.with_suffix(".tmp")
    with open(tmp, "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["trade_id", "ts", "price", "size"])
        w.writerows(sorted(rows))
    tmp.replace(path)


def cbtrades(hours, prods=("BTC-USD",)):
    for prod in prods:
        stop = time.time() - hours * 3600
        path = CACHE / f"cbtrades_{prod}.csv"
        rows = []
        after = None
        with httpx.Client(headers=UA, timeout=30) as c:
            while True:
                url = f"{CB}/products/{prod}/trades?limit=1000" + (f"&after={after}" if after else "")
                for attempt in range(6):
                    try:
                        r = c.get(url)
                        if r.status_code == 200:
                            break
                    except httpx.HTTPError:
                        pass
                    time.sleep(1.5 * (attempt + 1))
                else:
                    raise RuntimeError("coinbase trades failed")
                d = r.json()
                if not d:
                    break
                for x in d:
                    ts = calendar.timegm(time.strptime(x["time"][:19], "%Y-%m-%dT%H:%M:%S")) + float("0." + x["time"][20:].rstrip("Z") if "." in x["time"] else 0)
                    rows.append((x["trade_id"], ts, x["price"], x["size"]))
                after = d[-1]["trade_id"]
                if rows[-1][1] < stop:
                    break
                if len(rows) % 50000 == 0:
                    print(prod, len(rows), time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime(rows[-1][1])), flush=True)
                    _dump(path, rows)  # partial dump so an interrupted run still leaves usable data
                time.sleep(0.11)
        _dump(path, rows)
        print(prod, "trades", len(rows), flush=True)


if __name__ == "__main__":
    if sys.argv[1] == "coinbase":
        coinbase(sys.argv[2], sys.argv[3])
    elif sys.argv[1] == "binance":
        binance(sys.argv[2], sys.argv[3])
    elif sys.argv[1] == "cbtrades":
        cbtrades(float(sys.argv[2]), tuple(sys.argv[3:]) or ("BTC-USD",))
