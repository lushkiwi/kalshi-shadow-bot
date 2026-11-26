"""Trade-print sample (cache/trades/*.csv): who makes money, taker or maker, by time-to-close and price?
Also print density (how many prints per second late in the window) as a proxy for how contested the close is.

Taker P&L per contract: taker_side yes at yes_price p -> y - p ; taker_side no -> p - y   (gross), minus 0.07 p (1-p) (net).
Maker P&L per contract = -(taker gross) (no maker fee on these series).
SEs are clustered by window; with a few dozen windows they are wide -- read this table as descriptive.
"""
import json
import math

import numpy as np
import pandas as pd

from common import md_table
from kx import CACHE

mk = {}
for s in ("KXBTC15M", "KXETH15M", "KXSOL15M", "KXXRP15M"):
    for l in open(CACHE / f"markets_{s}.jsonl"):
        m = json.loads(l)
        mk[m["ticker"]] = m

frames = []
for p in sorted((CACHE / "trades").glob("*.csv")):
    t = p.stem
    d = pd.read_csv(p)
    if d.empty or t not in mk:
        continue
    close = pd.Timestamp(mk[t]["close_time"]).timestamp()
    d["tau"] = close - d["ts"]
    d["y"] = 1 if mk[t]["result"] == "yes" else 0
    d["ticker"] = t
    d["asset"] = t[2:5]
    frames.append(d)
T = pd.concat(frames, ignore_index=True)
T["sgn"] = np.where(T["taker_side"] == "yes", 1.0, -1.0)
T["gross"] = T["sgn"] * (T["y"] - T["yes_price"])
T["fee"] = 0.07 * T["yes_price"] * (1 - T["yes_price"])
T["net"] = T["gross"] - T["fee"]
T["taker_px"] = np.where(T["taker_side"] == "yes", T["yes_price"], 1 - T["yes_price"])


def wmean_cl(d, col):
    """contract-weighted mean with window-clustered SE (ratio estimator)."""
    w = d["count"].values
    x = d[col].values
    mu = (w * x).sum() / w.sum()
    g = pd.DataFrame({"a": w * (x - mu), "k": d["ticker"].values}).groupby("k")["a"].sum().values
    se = math.sqrt((g ** 2).sum()) / w.sum()
    return mu, se


print("## Trade-print sample\n")
for a in ("BTC", "ETH", "SOL"):
    d = T[T.asset == a]
    if d.empty:
        continue
    per = d.groupby("ticker").agg(prints=("count", "size"), contracts=("count", "sum"))
    last = d[d.tau <= 60].groupby("ticker").agg(prints=("count", "size"), contracts=("count", "sum"))
    print(f"**{a}**: {d.ticker.nunique()} windows, {len(d):,} prints, {d['count'].sum():,.0f} contracts. Median prints per window {per.prints.median():,.0f}, "
          f"median contracts {per.contracts.median():,.0f}, median print size {d['count'].median():.1f} contracts. "
          f"Final 60 s: median {last.prints.median():,.0f} prints ({last.prints.median() / 60:.0f}/s) and {100 * last.contracts.sum() / per.contracts.sum():.0f}% of all contracts. "
          f"Taker side YES on {100 * (d.taker_side == 'yes').mean():.0f}% of prints.\n")

    rows = []
    for lab, k in (("all", d.tau > -1e9), ("tau > 600 s", d.tau > 600), ("300-600 s", (d.tau > 300) & (d.tau <= 600)), ("120-300 s", (d.tau > 120) & (d.tau <= 300)),
                   ("60-120 s", (d.tau > 60) & (d.tau <= 120)), ("20-60 s", (d.tau > 20) & (d.tau <= 60)), ("0-20 s", d.tau <= 20),
                   ("combined 60-300 s", (d.tau > 60) & (d.tau <= 300)), ("combined final 60 s", d.tau <= 60)):
        g = d[k]
        if len(g) < 50:
            continue
        gm, gse = wmean_cl(g, "gross")
        nm, nse = wmean_cl(g, "net")
        rows.append({"time to close": lab, "prints": len(g), "contracts": g["count"].sum(), "taker gross $/contract": gm, "se": gse, "taker net of fee": nm, "se ": nse,
                     "maker (= -taker gross)": -gm, "mean fee": (g["fee"] * g["count"]).sum() / g["count"].sum()})
    print(md_table(pd.DataFrame(rows)))
    print()
    rows = []
    for lo, hi in ((0, 0.1), (0.1, 0.3), (0.3, 0.7), (0.7, 0.9), (0.9, 0.97), (0.97, 1.001)):
        g = d[(d.taker_px >= lo) & (d.taker_px < hi)]
        if len(g) < 50:
            continue
        gm, gse = wmean_cl(g, "gross")
        nm, nse = wmean_cl(g, "net")
        rows.append({"price the taker paid": f"{lo:.2f}-{min(hi, 1):.2f}", "prints": len(g), "contracts": g["count"].sum(), "taker gross $/contract": gm, "se": gse, "taker net of fee": nm, "se ": nse})
    print(md_table(pd.DataFrame(rows)))
    print()
