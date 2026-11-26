"""Robustness of Q4 with a faster, finer spot source, plus the 'lock-in' curve of the final minute.

Part A: same model as analyze_quotes.py but S = Binance 1-second price at the decision instant (second t-1 kline close),
        basis = trailing median over the last 8 settled windows of ln(official / Binance 60-s mean).  No re-tuning:
        sigma = 0.9 * trailing 60-minute Coinbase realised vol (the config chosen in-sample in analyze_quotes.py).
        Covers only the days for which Binance 1s files were downloaded (last ~30 days).
Part B: inside the final minute, s seconds after the averaging window opened, project the final average as
        (sum of the s seconds seen + (60-s) * current price)/60 and ask how often the sign versus the strike is already right,
        and how often the diffusion probability is already beyond 1%/99%.
Prints markdown.
"""
import math
import pickle

import numpy as np
import pandas as pd

from analyze_tracking import load_binance_1s
from common import ASSET, load_markets, md_table
from kx import CACHE, SERIES

phi = np.vectorize(lambda x: 0.5 * (1 + math.erf(x / math.sqrt(2))))
P = pickle.load(open(CACHE / "panel.pkl", "rb"))
P = P[(P["ask"] > P["bid"])].copy()


def fee(p):
    return 0.07 * p * (1 - p)


def cl_mean(x, cluster):
    x = np.asarray(x, float)
    ok = ~np.isnan(x)
    x, cluster = x[ok], np.asarray(cluster)[ok]
    if len(x) == 0:
        return np.nan, np.nan, 0
    mu = x.mean()
    s = pd.Series(x - mu).groupby(cluster).sum().values
    return mu, math.sqrt((s ** 2).sum()) / len(x), len(x)


def cl_slope(yv, xv, cluster):
    yv, xv, cluster = np.asarray(yv, float), np.asarray(xv, float), np.asarray(cluster)
    xc = xv - xv.mean()
    b = (xc * (yv - yv.mean())).sum() / (xc ** 2).sum()
    e = yv - yv.mean() - b * xc
    s = pd.Series(xc * e).groupby(cluster).sum().values
    return b, math.sqrt((s ** 2).sum()) / (xc ** 2).sum()


def logloss(p, y):
    p = np.clip(p, 0.001, 0.999)
    return -np.mean(y * np.log(p) + (1 - y) * np.log(1 - p))


parts, lock = [], []
for s in SERIES:
    b = load_binance_1s(ASSET[s] + "USDT")
    if b is None:
        continue
    t0, v = int(b.index[0]), b.values
    mk = load_markets(s)
    mk = mk[(mk["close_ts"] > t0 + 1200) & (mk["close_ts"] <= b.index[-1])].copy()
    cs = np.concatenate([[0.0], np.cumsum(v)])
    T = mk["close_ts"].values
    B60 = (cs[T - t0] - cs[T - 60 - t0]) / 60.0          # seconds T-60 .. T-1
    mk["lvl"] = np.log(mk["S_T"].values / B60)
    mk["basis"] = mk["lvl"].shift(1).rolling(8, min_periods=3).median()
    mk = mk.dropna(subset=["basis"])
    # ---- part A
    d = P[(P.series == s)].merge(mk[["close_ts", "basis"]].rename(columns={"basis": "b_basis"}), on="close_ts")
    t = (d["close_ts"] - d["tau"]).values.astype(np.int64)
    Sb = v[t - 1 - t0]
    sig = 0.9 * np.sqrt(d["rv60"].values)
    z = (np.log(Sb) + d["b_basis"].values - np.log(d["K"].values)) / np.maximum(sig * np.sqrt(d["tau"].values - 40.0), 1e-9)
    d["pm_b"] = np.clip(phi(z), 0.001, 0.999)
    zc = np.log(d["S"].values * d["basis_med8"].values / d["K"].values) / np.maximum(sig * np.sqrt(d["tau"].values - 40.0), 1e-9)
    d["pm_c"] = np.clip(phi(zc), 0.001, 0.999)
    parts.append(d)
    # ---- part B
    T = mk["close_ts"].values
    sig1 = pd.Series(np.sqrt(P[(P.series == s) & (P.m == 14)].set_index("close_ts")["rv60"])).reindex(T).values  # per-sqrt-second vol
    for sec in (0, 10, 20, 30, 40, 50, 55, 58):
        seen = cs[T - 60 + sec - t0] - cs[T - 60 - t0]
        now = v[T - 60 + sec - 1 - t0]
        proj = (seen + (60 - sec) * now) / 60.0
        x = np.log(proj) + mk["basis"].values - np.log(mk["K"].values)
        w = (60 - sec) / 60.0
        sd = np.sqrt((w ** 2) * (sig1 ** 2) * (60 - sec) / 3.0 + (1.3e-4) ** 2)   # remaining-average variance + ~1.3 bp tracking error
        p = phi(x / sd)
        ok = ~np.isnan(p)
        y = mk["y"].values
        lock.append(dict(asset=ASSET[s], sec=sec, n=int(ok.sum()), sign_right=((x >= 0) == (y == 1))[ok].mean(),
                         decided=((p < 0.01) | (p > 0.99))[ok].mean(),
                         decided_wrong=(((p < 0.01) & (y == 1)) | ((p > 0.99) & (y == 0)))[ok].sum() / max(((p < 0.01) | (p > 0.99))[ok].sum(), 1),
                         logloss=logloss(p[ok], y[ok])))

D = pd.concat(parts, ignore_index=True)
first, last = pd.to_datetime(D.close_ts.min(), unit="s"), pd.to_datetime(D.close_ts.max(), unit="s")
print(f"## Robustness: Binance 1-second spot as model input ({first} to {last} UTC, {D.close_ts.nunique()} windows x 4 assets; no parameters re-tuned)\n")
rows = []
for lab, k in (("m 1-4 (11-14 min left)", D.m <= 4), ("m 5-9 (6-10 min left)", (D.m >= 5) & (D.m <= 9)), ("m 10-13 (2-5 min left)", (D.m >= 10) & (D.m <= 13)), ("m 14 (1 min left)", D.m == 14), ("all", D.m > 0)):
    g = D[k]
    bb, sb = cl_slope(g["y"] - g["mid"], g["pm_b"] - g["mid"], g["close_ts"])
    bc, sc = cl_slope(g["y"] - g["mid"], g["pm_c"] - g["mid"], g["close_ts"])
    rows.append({"minutes": lab, "n": len(g), "logloss market mid": logloss(g["mid"].values, g["y"].values), "logloss Binance-1s model": logloss(g["pm_b"].values, g["y"].values),
                 "logloss Coinbase-1m model": logloss(g["pm_c"].values, g["y"].values), "b (Binance model)": bb, "se": sb, "b (Coinbase model)": bc, "se ": sc})
print(md_table(pd.DataFrame(rows)))
print("\nb is the weight the data put on the model when it disagrees with the Kalshi mid (0 = market right, 1 = model right).\n")
rows = []
g0 = D[D.m <= 13]
for X in (0.03, 0.06, 0.10, 0.15):
    o = {"X": X}
    for fill in ("optimistic", "delay60s", "pessimistic"):
        by = (g0["pm_b"] - g0["ask"]) > X
        bn = ((g0["bid"] - g0["pm_b"]) > X) & ~by
        if fill == "optimistic":
            py, pn = g0["ask"].values, 1 - g0["bid"].values
        elif fill == "delay60s":
            py, pn = g0["n_ask_c"].values, 1 - g0["n_bid_c"].values
        else:
            py, pn = g0["n_ask_h"].values, 1 - g0["n_bid_l"].values
        pnl = np.full(len(g0), np.nan)
        ky = by.values & (py > 0) & (py < 1)
        kn = bn.values & (pn > 0) & (pn < 1)
        y = g0["y"].values
        pnl[ky] = y[ky] - py[ky] - fee(py[ky])
        pnl[kn] = (1 - y[kn]) - pn[kn] - fee(pn[kn])
        mu, se, n = cl_mean(pnl, g0["close_ts"].values)
        if fill == "optimistic":
            o["signals"] = n
        o[fill] = mu
        o[f"se {fill[:4]}"] = se
    rows.append(o)
print("Simulated P&L per contract net of taker fee, Binance-1s model, decision minutes 1..13:\n")
print(md_table(pd.DataFrame(rows)))

print("\n## Final-minute lock-in curve (Binance 1-second data; s = seconds since the 60-second averaging window opened)\n")
L = pd.DataFrame(lock)
print(md_table(L[L.asset.isin(["BTC", "ETH"])].rename(columns={"sec": "s", "sign_right": "sign of projected avg vs strike is right", "decided": "share of windows with model p<1% or >99%",
                                                                 "decided_wrong": "of those, share wrong", "logloss": "model logloss"})))
m14 = P[(P.m == 14) & (P.close_ts >= D.close_ts.min())]
print(f"\nFor comparison, the Kalshi quote at s=0 (candle close one minute before expiry), same period: mid <= 0.01 or >= 0.99 in {100 * ((m14.mid <= 0.01) | (m14.mid >= 0.99)).mean():.1f}% of windows, "
      f"<= 0.03 or >= 0.97 in {100 * ((m14.mid <= 0.03) | (m14.mid >= 0.97)).mean():.1f}%; market-mid logloss at s=0 = {logloss(m14.mid.values, m14.y.values):.4f}.")
