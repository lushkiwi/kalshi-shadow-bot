"""Robustness of the one positive-looking cell: extreme favourites (ask 0.97-0.99) with 3-10 minutes left.
POST-HOC: the band was picked after looking at the favourite table on the full sample, so treat as a hypothesis.
Checks: fill assumptions (instant / 60 s late / worst quote of following minute), one entry per market instead of stacking minutes,
neighbouring bands (is it a smooth effect or one lucky cell?), halves, and loss clustering.  Prints markdown.
"""
import math
import pickle

import numpy as np
import pandas as pd

from common import md_table
from kx import CACHE

P = pickle.load(open(CACHE / "panel.pkl", "rb"))
P = P[(P["ask"] > P["bid"])].copy()
half = P["close_ts"].quantile(0.5)


def fee(p):
    return 0.07 * p * (1 - p)


def cl(x, c):
    x = np.asarray(x, float)
    ok = ~np.isnan(x)
    x, c = x[ok], np.asarray(c)[ok]
    if len(x) < 5:
        return np.nan, np.nan, len(x)
    mu = x.mean()
    s = pd.Series(x - mu).groupby(c).sum().values
    return mu, math.sqrt((s ** 2).sum()) / len(x), len(x)


fav_yes = P["mid"] >= 0.5
P["f_px"] = np.where(fav_yes, P["ask"], 1 - P["bid"])                      # favourite's ask now
P["f_px_late"] = np.where(fav_yes, P["n_ask_c"], 1 - P["n_bid_c"])          # 60 s later
P["f_px_worst"] = np.where(fav_yes, P["n_ask_h"], 1 - P["n_bid_l"])         # worst in the following minute
P["f_win"] = np.where(fav_yes, P["y"], 1 - P["y"])

print("## Extreme favourites: robustness (POST-HOC hypothesis)\n")
rows = []
for lo, hi in ((0.90, 0.93), (0.93, 0.95), (0.95, 0.97), (0.97, 0.98), (0.98, 0.99), (0.99, 0.995), (0.995, 1.0)):
    for lab, tk in (("3-10 min left", (P.tau >= 180) & (P.tau <= 600)), ("1-2 min left", P.tau <= 120)):
        g = P[tk & (P.f_px >= lo) & (P.f_px < hi)]
        o = {"favourite ask": f"{lo:.3f}-{hi:.3f}", "when": lab, "n": len(g), "windows": g.close_ts.nunique(), "win rate": g.f_win.mean(), "mean ask": g.f_px.mean()}
        for nm, col in (("instant", "f_px"), ("60s late", "f_px_late"), ("worst next min", "f_px_worst")):
            px = g[col].values
            ok = (px > 0) & (px < 1)
            mu, se, n = cl(np.where(ok, g.f_win.values - px - fee(px), np.nan), g.close_ts.values)
            o[f"net EV {nm}"] = mu
            o[f"t {nm}"] = mu / se if se and se > 0 else np.nan
        rows.append(o)
print(md_table(pd.DataFrame(rows)))

print("\n### One entry per market: first minute (3-10 min left) at which the favourite's ask is in 0.97-0.99\n")
rows = []
g = P[(P.tau >= 180) & (P.tau <= 600) & (P.f_px >= 0.97) & (P.f_px < 0.99)].sort_values("m").drop_duplicates(["series", "close_ts"])
for lab, d in (("all", g), ("first half", g[g.close_ts <= half]), ("second half", g[g.close_ts > half])) + tuple((a, g[g.asset == a]) for a in ("BTC", "ETH", "SOL", "XRP")):
    o = {"sample": lab, "markets": len(d), "windows": d.close_ts.nunique(), "win rate": d.f_win.mean(), "mean ask": d.f_px.mean(), "losses": int((1 - d.f_win).sum()),
         "windows with a loss": int(d[d.f_win == 0].close_ts.nunique())}
    for nm, col in (("instant", "f_px"), ("60s late", "f_px_late"), ("worst next min", "f_px_worst")):
        px = d[col].values
        mu, se, n = cl(d.f_win.values - px - fee(px), d.close_ts.values)
        o[f"net EV {nm}"] = mu
        o[f"se {nm}"] = se
    rows.append(o)
print(md_table(pd.DataFrame(rows)))
d = g
pnl = d.f_win.values - d.f_px.values - fee(d.f_px.values)
per_w = pd.Series(pnl).groupby(d.close_ts.values).sum()
print(f"\nPer-window P&L (1 contract per qualifying market): mean {per_w.mean():.4f}, sd {per_w.std():.4f}, worst {per_w.min():.2f}, "
      f"windows with net loss {int((per_w < 0).sum())} of {len(per_w)}. Break-even win rate at 0.98 ask incl. fee = {0.98 + fee(0.98):.4f}.")
daily = pd.Series(pnl).groupby(pd.to_datetime(d.close_ts.values, unit="s").date).sum()
print(f"Daily P&L (1 contract per signal): mean {daily.mean():.3f}, sd {daily.std():.3f}, t = {daily.mean() / (daily.std() / math.sqrt(len(daily))):.2f} over {len(daily)} days, "
      f"losing days {int((daily < 0).sum())}.")
