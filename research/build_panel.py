"""Join settled markets + Kalshi 1-minute candles + Coinbase 1-minute spot into one panel (cache/panel.pkl).

One row per (series, window, decision minute m), m = 1..14 minutes after open, tau = 900 - 60 m seconds to close.
Everything known at the decision instant t = open + 60 m:
  bid, ask           close of Kalshi candle m (the quote at t)
  S                  close of the Coinbase candle [t-60, t)   (no lookahead)
  rv{L}              trailing realised variance per second from the last L one-minute log returns ending at t
  basis_cur/med8     K / Coinbase-proxy of the strike minute; current window only, or median of last 8 windows
Things only known later (used for fills / outcomes):
  n_* fields         Kalshi candle m+1 (the FOLLOWING minute): ask open/high/low/close, bid open/high/low/close
  y, S_T
"""
import pickle

import numpy as np
import pandas as pd

from common import ASSET, load_candles, load_cb, load_markets
from kx import CACHE, SERIES

LOOKBACKS = (30, 60, 120, 240)


def build(series):
    mk = load_markets(series)
    cd = load_candles(series)
    cb = load_cb(series)
    grid = np.arange(cb.index.min(), cb.index.max() + 60, 60)
    n_missing = len(grid) - len(cb)
    cb = cb.reindex(grid)
    cb["close"] = cb["close"].ffill()
    for c in ("open", "high", "low"):
        cb[c] = cb[c].fillna(cb["close"])
    lc = np.log(cb["close"].values)
    r2 = np.concatenate([[0.0], np.diff(lc) ** 2])
    cs = np.cumsum(r2)
    t0 = int(grid[0])
    typ = ((cb["open"] + cb["high"] + cb["low"] + cb["close"]) / 4).values
    close = cb["close"].values

    def idx(ts):  # index of the candle that STARTS at ts
        return (ts - t0) // 60

    rows = []
    mk = mk[mk["ticker"].isin(cd.keys())]
    # basis per window: K / typical price of the Coinbase minute [open-60, open)
    oi = idx(mk["close_ts"].values - 900 - 60)
    ok = (oi >= 0) & (oi < len(typ))
    basis = np.full(len(mk), np.nan)
    basis[ok] = mk["K"].values[ok] / typ[oi[ok]]
    mk = mk.assign(basis_cur=basis)
    mk["basis_med8"] = mk["basis_cur"].rolling(8, min_periods=3).median()
    for row in mk.itertuples():
        c = cd[row.ticker]
        o = row.close_ts - 900
        q = np.full((17, 16), np.nan)
        mi = ((c[:, 0] - o) // 60).astype(int)
        good = (mi >= 1) & (mi <= 15)
        q[mi[good]] = c[good]
        for m in range(1, 15):
            t = o + 60 * m
            i = idx(t - 60)  # candle [t-60, t)
            if i - max(LOOKBACKS) < 0 or i >= len(close) or np.isnan(q[m, 4]) or np.isnan(q[m, 8]):
                continue
            rec = dict(series=series, asset=ASSET[series], close_ts=row.close_ts, m=m, tau=900 - 60 * m,
                       bid=q[m, 4], ask=q[m, 8], px=q[m, 12], vol=q[m, 14],
                       n_ask_o=q[m + 1, 5], n_ask_h=q[m + 1, 6], n_ask_l=q[m + 1, 7], n_ask_c=q[m + 1, 8],
                       n_bid_o=q[m + 1, 1], n_bid_h=q[m + 1, 2], n_bid_l=q[m + 1, 3], n_bid_c=q[m + 1, 4],
                       p_bid=q[m - 1, 4] if m > 1 else np.nan, p_ask=q[m - 1, 8] if m > 1 else np.nan,
                       y=row.y, K=row.K, S_T=row.S_T, S=close[i], S_open=close[idx(o - 60)],
                       basis_cur=row.basis_cur, basis_med8=row.basis_med8)
            for L in LOOKBACKS:
                rec[f"rv{L}"] = (cs[i] - cs[i - L]) / (L * 60.0)
            rows.append(rec)
    df = pd.DataFrame(rows)
    print(series, "markets with candles", len(mk), "rows", len(df), "coinbase minutes missing (ffilled)", n_missing, flush=True)
    return df


if __name__ == "__main__":
    panel = pd.concat([build(s) for s in SERIES], ignore_index=True)
    panel["mid"] = (panel["bid"] + panel["ask"]) / 2
    panel["spread"] = panel["ask"] - panel["bid"]
    with open(CACHE / "panel.pkl", "wb") as f:
        pickle.dump(panel, f)
    print(panel.groupby("asset")["close_ts"].nunique())
    print(pd.to_datetime(panel["close_ts"].min(), unit="s"), pd.to_datetime(panel["close_ts"].max(), unit="s"))
