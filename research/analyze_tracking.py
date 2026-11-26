"""Q6: how well can a bot reproduce Kalshi's official settlement value (60 x 1-second CF Benchmarks RTI average)
from public exchange data?  Sources tested:
  binance1s  : Binance spot <ASSET>USDT 1-second kline closes (bulk files, data.binance.vision), 60-second mean
  cbtrades   : Coinbase <ASSET>-USD last-trade price sampled each second (full trade tape, ~30 h), 60-second mean
  cb1m       : Coinbase 1-minute candle of the final minute, (O+H+L+C)/4  (what you get from 1-minute bars)
For each window j: official A_j, own estimate E_j.  Level error = ln(A_j/E_j); because a constant basis
(USDT/USD, venue premium) is harmless we report the error after removing a trailing-median basis (last 8 settled windows,
no lookahead) and the error of the window RETURN: ln(A_j/A_{j-1}) - ln(E_j/E_{j-1}).  Prints markdown.
"""
import io
import zipfile

import numpy as np
import pandas as pd

from common import ASSET, PRODUCT, load_cb, load_markets, md_table
from kx import CACHE, SERIES


def load_binance_1s(sym):
    frames = []
    for p in sorted((CACHE / "binance").glob(f"{sym}-1s-*.zip")):
        try:
            with zipfile.ZipFile(p) as z:
                raw = z.read(z.namelist()[0])
        except zipfile.BadZipFile:
            continue
        d = pd.read_csv(io.BytesIO(raw), header=None, usecols=[0, 4])
        if isinstance(d.iloc[0, 0], str):  # header row present
            d = d.iloc[1:].astype(float)
        frames.append(d)
    if not frames:
        return None
    d = pd.concat(frames)
    t = d[0].values.astype(np.int64)
    t = np.where(t > 10**14, t // 10**6, t // 10**3)  # microseconds (2025+) or milliseconds
    s = pd.Series(d[4].values.astype(float), index=t)
    s = s[~s.index.duplicated()].sort_index()
    full = np.arange(s.index[0], s.index[-1] + 1)
    return s.reindex(full).ffill()


def load_cbtrades_1s(prod):
    p = CACHE / f"cbtrades_{prod}.csv"
    if not p.exists():
        return None
    d = pd.read_csv(p)
    sec = np.floor(d["ts"].values).astype(np.int64)
    s = pd.Series(d["price"].values, index=sec)
    s = s[~s.index.duplicated(keep="last")].sort_index()  # last trade within each second
    full = np.arange(s.index[0], s.index[-1] + 1)
    return s.reindex(full).ffill()


def avg60(s, T, shift):
    """mean of the 60 one-second values stamped T-60+shift .. T-1+shift (value at second k = last price during second k)."""
    lo = T - 60 + shift
    if lo < s.index[0] or lo + 59 > s.index[-1]:
        return np.nan
    i = lo - s.index[0]
    return s.values[i:i + 60].mean()


def report(name, mk, est):
    d = mk.assign(E=est).dropna(subset=["E"])
    d = d[d["close_ts"].diff() == 900].copy() if False else d
    d["lvl"] = np.log(d["S_T"] / d["E"]) * 1e4
    d["basis"] = d["lvl"].shift(1).rolling(8, min_periods=3).median()  # only already-settled windows
    d["lvl_adj"] = d["lvl"] - d["basis"]
    consec = d["close_ts"].diff() == 900
    d["ret_err"] = np.where(consec, d["lvl"] - d["lvl"].shift(1), np.nan)
    # outcome prediction: YES iff E_j >= E_{j-1} (own-data return), and iff E_j*exp(basis) >= K
    pred_ret = (d["E"] >= d["E"].shift(1)).astype(float).where(consec)
    pred_lvl = (np.log(d["E"]) + d["basis"] / 1e4 >= np.log(d["K"])).astype(float).where(d["basis"].notna())
    a = d["ret_bps"].abs()
    o = {"source": name, "n": int(d["lvl_adj"].notna().sum()),
         "mean level basis bps": d["lvl"].mean(), "sd level bps": d["lvl"].std(),
         "sd level after trailing-median basis": d["lvl_adj"].std(), "median |adj|": d["lvl_adj"].abs().median(), "p90 |adj|": d["lvl_adj"].abs().quantile(0.9),
         "p99 |adj|": d["lvl_adj"].abs().quantile(0.99),
         "sd return err": d["ret_err"].std(), "median |ret err|": d["ret_err"].abs().median(),
         "side agree (basis-adj level)": (pred_lvl == d["y"])[pred_lvl.notna()].mean(),
         "side agree (own return)": (pred_ret == d["y"])[pred_ret.notna()].mean()}
    for lo, hi in ((0, 1), (1, 2), (2, 5), (5, 1e9)):
        k = (a >= lo) & (a < hi) & pred_lvl.notna()
        o[f"agree |ret| {lo}-{hi if hi < 1e8 else 'inf'}bp"] = (pred_lvl == d["y"])[k].mean() if k.sum() > 5 else np.nan
    return o


if __name__ == "__main__":
    rows = []
    shift_rows = []
    for s in SERIES:
        mk = load_markets(s)
        a = ASSET[s]
        b = load_binance_1s(a + "USDT")
        if b is not None:
            m2 = mk[(mk["close_ts"] > b.index[0] + 1000) & (mk["close_ts"] < b.index[-1])]
            best = None
            for shift in (-1, 0, 1, 2):
                est = np.array([avg60(b, T, shift) for T in m2["close_ts"].values])
                r = report(f"{a} binance1s shift{shift:+d}", m2, est)
                shift_rows.append({"asset": a, "shift s": shift, "sd return err bps": r["sd return err"], "sd adj level": r["sd level after trailing-median basis"]})
                if shift == 0:
                    rows.append(r | {"source": f"{a} binance 1s 60s-mean"})
            # what if you only look at the last second instead of averaging? (shows the value of replicating the average)
            est = np.array([avg60(b, T, 0) if False else (b.values[T - 1 - b.index[0]] if b.index[0] <= T - 1 <= b.index[-1] else np.nan) for T in m2["close_ts"].values])
            rows.append(report(f"{a} binance last tick at close (no averaging)", m2, est))
        c = load_cbtrades_1s(PRODUCT[s])
        if c is not None:
            m3 = mk[(mk["close_ts"] > c.index[0] + 1000) & (mk["close_ts"] <= c.index[-1])]
            est = np.array([avg60(c, T, 0) for T in m3["close_ts"].values])
            rows.append(report(f"{a} coinbase trades 1s 60s-mean", m3, est))
            if b is not None:
                m4 = m3[m3["close_ts"] < b.index[-1]]
                if len(m4) > 20:
                    e1 = np.array([avg60(c, T, 0) for T in m4["close_ts"].values])
                    rows.append(report(f"{a} coinbase trades, same windows as binance overlap", m4, e1))
        try:
            cb = load_cb(s)
            typ = (cb["open"] + cb["high"] + cb["low"] + cb["close"]) / 4
            m5 = mk[mk["close_ts"] >= cb.index.min() + 9000]
            est = typ.reindex(m5["close_ts"].values - 60).values
            rows.append(report(f"{a} coinbase 1m candle OHLC/4", m5, est))
            est = cb["close"].reindex(m5["close_ts"].values - 60).values
            rows.append(report(f"{a} coinbase 1m close (last trade before close)", m5, est))
        except FileNotFoundError:
            pass
    df = pd.DataFrame(rows)
    print("## Q6. Tracking error versus the official expiration_value (all numbers in bps unless a fraction)\n")
    print(md_table(df, "{:.3f}"))
    print("\n### Alignment check for the Binance 60-second window (which 60 seconds?)\n")
    print(md_table(pd.DataFrame(shift_rows), "{:.3f}"))
