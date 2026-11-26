"""Loaders shared by the analysis scripts."""
import json
import math

import numpy as np
import pandas as pd

from kx import CACHE, SERIES

ASSET = {"KXBTC15M": "BTC", "KXETH15M": "ETH", "KXSOL15M": "SOL", "KXXRP15M": "XRP"}
PRODUCT = {"KXBTC15M": "BTC-USD", "KXETH15M": "ETH-USD", "KXSOL15M": "SOL-USD", "KXXRP15M": "XRP-USD"}


def load_markets(series: str) -> pd.DataFrame:
    rows = [json.loads(l) for l in open(CACHE / f"markets_{series}.jsonl")]
    df = pd.DataFrame(rows)
    df["close"] = pd.to_datetime(df["close_time"], utc=True)
    df["open"] = pd.to_datetime(df["open_time"], utc=True)
    df["K"] = pd.to_numeric(df["floor_strike"], errors="coerce")
    df["S_T"] = pd.to_numeric(df["expiration_value"].replace("", np.nan), errors="coerce")
    df["vol"] = pd.to_numeric(df["volume_fp"], errors="coerce")
    df = df[df["result"].isin(["yes", "no"]) & df["K"].notna() & df["S_T"].notna() & (df["K"] > 0)].copy()
    df = df[(df["S_T"] / df["K"] - 1).abs() < 0.2].copy()  # drops a handful of 2026-04-13 rows whose floor_strike is mis-scaled by 1e4
    df["y"] = (df["result"] == "yes").astype(int)
    df["ret_bps"] = (df["S_T"] / df["K"] - 1) * 1e4
    df["close_ts"] = df["close"].dt.as_unit("s").astype("int64")
    df["dur"] = (df["close"] - df["open"]).dt.total_seconds()
    df = df.sort_values("close").drop_duplicates("close_ts").set_index("close_ts", drop=False)
    df.index.name = None
    return df


def load_candles(series: str) -> dict:
    """ticker -> ndarray [n,16]: end_ts, bid o/h/l/c, ask o/h/l/c, px o/h/l/c/mean, vol, oi"""
    out = {}
    p = CACHE / f"candles_{series}.jsonl"
    if not p.exists():
        return out
    for l in open(p):
        r = json.loads(l)
        if r["c"]:
            out[r["ticker"]] = np.array([[np.nan if v is None else v for v in row] for row in r["c"]], dtype=float)
    return out


def load_cb(series: str) -> pd.DataFrame:
    df = pd.read_csv(CACHE / f"cb_{PRODUCT[series]}_1m.csv").drop_duplicates("ts").set_index("ts").sort_index()
    return df


def taker_fee(p, mult=1.0):
    """Kalshi quadratic taker fee per contract in dollars, before rounding: 0.07 * p * (1-p)."""
    return 0.07 * mult * p * (1 - p)


def se_p(p, n):
    return math.sqrt(max(p * (1 - p), 1e-12) / max(n, 1))


def md_table(df: pd.DataFrame, floatfmt="{:.4f}") -> str:
    cols = list(df.columns)
    lines = ["| " + " | ".join(str(c) for c in cols) + " |", "|" + "|".join("---" for _ in cols) + "|"]
    for _, r in df.iterrows():
        cells = []
        for c in cols:
            v = r[c]
            if isinstance(v, (float, np.floating)):
                cells.append("" if np.isnan(v) else floatfmt.format(v))
            else:
                cells.append(str(v))
        lines.append("| " + " | ".join(cells) + " |")
    return "\n".join(lines)
