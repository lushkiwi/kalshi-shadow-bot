"""How quickly do Kalshi trade prices follow spot?  Uses the trade-print sample (cache/trades) and Binance 1-second closes.

For each sampled window: K(t) = last Kalshi YES print price in second t (forward-filled), B(t) = Binance 1s close.
Only seconds where 0.15 < K < 0.85 (price is sensitive to spot) and more than 60 s before close.
Regress dK(t) on r_B(t-k), k = -5..15 jointly (distributed-lag OLS); the cumulative sum of coefficients over k shows how much of
the eventual response has happened k seconds after the spot move.  Negative k = Kalshi moving BEFORE Binance.
Prints markdown.
"""
import json
import math

import numpy as np
import pandas as pd

from analyze_tracking import load_binance_1s
from common import md_table
from kx import CACHE

LAGS = list(range(-5, 16))
for asset, sym, series in (("BTC", "BTCUSDT", "KXBTC15M"), ("ETH", "ETHUSDT", "KXETH15M")):
    b = load_binance_1s(sym)
    t0, v = int(b.index[0]), np.log(b.values)
    mk = {}
    for l in open(CACHE / f"markets_{series}.jsonl"):
        m = json.loads(l)
        mk[m["ticker"]] = m
    X, Y, nwin, gaps = [], [], 0, []
    for p in sorted((CACHE / "trades").glob(f"{series}-*.csv")):
        m = mk.get(p.stem)
        if m is None:
            continue
        close = int(pd.Timestamp(m["close_time"]).timestamp())
        o = close - 900
        if o - 30 < t0 or close + 30 > b.index[-1]:
            continue
        d = pd.read_csv(p)
        if len(d) < 500:
            continue
        sec = np.floor(d["ts"].values).astype(np.int64)
        s = pd.Series(d["yes_price"].values, index=sec)
        s = s[~s.index.duplicated(keep="last")]
        gaps.append(np.median(np.diff(np.unique(sec))) if len(np.unique(sec)) > 2 else np.nan)
        k = s.reindex(np.arange(o, close)).ffill().values
        dk = np.diff(k, prepend=np.nan)
        r = np.diff(v[o - 40 - t0: close + 40 - t0], prepend=np.nan)  # r[i] is the return of second o-40+i
        base = 40
        use = np.arange(30, 900 - 60)
        ok = (k[use] > 0.15) & (k[use] < 0.85) & ~np.isnan(dk[use])
        use = use[ok]
        if len(use) < 100:
            continue
        X.append(np.column_stack([r[base + use - lag] for lag in LAGS]))
        Y.append(dk[use])
        nwin += 1
    if not X:
        continue
    X, Y = np.vstack(X), np.concatenate(Y)
    A = np.column_stack([np.ones(len(X)), X])
    beta, *_ = np.linalg.lstsq(A, Y, rcond=None)
    res = Y - A @ beta
    cov = np.linalg.inv(A.T @ A) * res.var()
    se = np.sqrt(np.diag(cov))[1:]
    beta = beta[1:]
    total = beta[LAGS.index(0):].sum()
    cum = np.cumsum(beta)
    print(f"## Lead-lag: Kalshi {asset} print price vs Binance 1-second returns ({nwin} windows, {len(Y):,} seconds with price in 0.15-0.85; "
          f"median gap between seconds with a print: {np.nanmedian(gaps):.0f} s)\n")
    rows = []
    for i, lag in enumerate(LAGS):
        rows.append({"lag k (s after spot move)": lag, "coef: $ of YES price per 1.0 log-return": beta[i], "t": beta[i] / se[i],
                     "cents per 1 bp spot move": beta[i] * 1e-4 * 100, "cumulative share of response from k>=0": (beta[LAGS.index(0):i + 1].sum() / total) if lag >= 0 else np.nan})
    print(md_table(pd.DataFrame(rows), "{:.3f}"))
    print(f"\nTotal response over k=0..15: {total * 1e-4 * 100:.2f} cents of YES price per 1 bp of spot. Sum of coefficients at k<0 (Kalshi leading Binance): {beta[:LAGS.index(0)].sum() * 1e-4 * 100:.2f} cents per bp.\n")
