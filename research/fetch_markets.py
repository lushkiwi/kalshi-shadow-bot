"""Pull every settled 15-minute crypto market (live + historical tiers) into cache/markets_<SERIES>.jsonl.

Usage: python fetch_markets.py [max_pages_per_tier]
The newest live page is never cached (it changes); everything else is.
"""
import json
import sys

from kx import CACHE, KALSHI, SERIES, get_json

KEEP = ["ticker", "open_time", "close_time", "floor_strike", "expiration_value", "result",
        "volume_fp", "open_interest_fp", "status", "strike_type", "settlement_ts", "last_price_dollars"]


def pull(series: str, max_pages: int):
    rows = {}
    for tier, base in (("live", f"{KALSHI}/markets?series_ticker={series}&status=settled&limit=1000"),
                       ("hist", f"{KALSHI}/historical/markets?series_ticker={series}&limit=1000")):
        cursor, n = "", 0
        while n < max_pages:
            url = base + (f"&cursor={cursor}" if cursor else "")
            d = get_json(url, "markets", use_cache=bool(cursor) or tier == "hist")
            ms = d.get("markets", [])
            for m in ms:
                rows[m["ticker"]] = {k: m.get(k) for k in KEEP} | {"tier": tier}
            cursor = d.get("cursor") or ""
            n += 1
            print(series, tier, n, len(ms), ms[-1]["close_time"] if ms else None, flush=True)
            if not cursor or not ms:
                break
    out = CACHE / f"markets_{series}.jsonl"
    with open(out, "w") as f:
        for r in sorted(rows.values(), key=lambda r: r["close_time"]):
            f.write(json.dumps(r) + "\n")
    print(series, "total", len(rows))


if __name__ == "__main__":
    mp = int(sys.argv[1]) if len(sys.argv) > 1 else 200
    for s in SERIES:
        pull(s, mp)
