"""Q2: base rates from settled markets only (no quotes needed). Prints markdown."""
import math

import numpy as np
import pandas as pd

from common import ASSET, load_markets, md_table, se_p
from kx import SERIES

pd.set_option("display.width", 200)
M = {s: load_markets(s) for s in SERIES}

print("## Coverage and sanity\n")
rows = []
for s, df in M.items():
    prev_T = df["S_T"].shift(1)
    consec = df["close_ts"].diff() == 900
    strike_is_prev = (np.abs(df["K"] - prev_T) < 0.005 * np.maximum(1, df["K"] / 1e4))[consec]
    consistent = ((df["S_T"] >= df["K"]).astype(int) == df["y"])
    rows.append(dict(asset=ASSET[s], n=len(df), first=str(df["close"].iloc[0])[:16], last=str(df["close"].iloc[-1])[:16],
                     pct_15min=round(100 * (df["dur"] == 900).mean(), 2),
                     strike_eq_prev_settle_pct=round(100 * strike_is_prev.mean(), 2),
                     result_consistent_pct=round(100 * consistent.mean(), 3),
                     n_inconsistent=int((~consistent).sum()),
                     median_volume=int(df["vol"].median()), median_vol_last30d=int(df["vol"].iloc[-2880:].median())))
print(md_table(pd.DataFrame(rows)))

print("\n## Fraction YES, autocorrelation\n")
rows = []
for s, df in M.items():
    n = len(df)
    p = df["y"].mean()
    y = df["y"].astype(float)
    r = df["ret_bps"]
    out = dict(asset=ASSET[s], n=n, frac_yes=p, se=se_p(p, n), z_vs_half=(p - 0.5) / se_p(0.5, n))
    for lag in (1, 2, 3):
        ok = (df["close_ts"].diff(lag) == 900 * lag).values
        a, b = y.values[ok], y.shift(lag).values[ok]
        out[f"ac{lag}_outcome"] = np.corrcoef(a, b)[0, 1]
        if lag == 1:
            out["n_pairs"] = int(ok.sum())
            out["P(yes|prev yes)"] = a[b == 1].mean()
            out["P(yes|prev no)"] = a[b == 0].mean()
            ra, rb = r.values[ok], r.shift(1).values[ok]
            out["ac1_return"] = np.corrcoef(ra, rb)[0, 1]
            out["ac1_return_spearman"] = pd.Series(ra).rank().corr(pd.Series(rb).rank())
    out["se_ac"] = 1 / math.sqrt(out["n_pairs"])
    rows.append(out)
print(md_table(pd.DataFrame(rows)))

print("\n### Same, split into halves (first half / second half of each asset's history) and last 60 days\n")
rows = []
for s, df in M.items():
    h = len(df) // 2
    for name, d in (("first half", df.iloc[:h]), ("second half", df.iloc[h:]), ("last 60d", df[df["close"] >= df["close"].iloc[-1] - pd.Timedelta(days=60)])):
        ok = (d["close_ts"].diff() == 900).values
        y = d["y"].astype(float)
        a, b = y.values[ok], y.shift(1).values[ok]
        rows.append(dict(asset=ASSET[s], part=name, n=len(d), frac_yes=d["y"].mean(), se=se_p(d["y"].mean(), len(d)),
                         ac1_outcome=np.corrcoef(a, b)[0, 1], se_ac=1 / math.sqrt(ok.sum())))
print(md_table(pd.DataFrame(rows)))

print("\n## Hour of day (UTC), BTC and pooled\n")
rows = []
pooled = pd.concat([d.assign(asset=ASSET[s]) for s, d in M.items()])
for name, d in (("BTC", M["KXBTC15M"]), ("pooled4", pooled)):
    g = d.groupby(d["close"].dt.hour)["y"].agg(["mean", "count"])
    chi2 = (((g["mean"] - d["y"].mean()) ** 2) * g["count"] / (d["y"].mean() * (1 - d["y"].mean()))).sum()
    rows.append(dict(sample=name, n=len(d), min_hour_frac=g["mean"].min(), max_hour_frac=g["mean"].max(),
                     argmin=int(g["mean"].idxmin()), argmax=int(g["mean"].idxmax()), chi2_23df=chi2,
                     typical_se_per_hour=se_p(0.5, g["count"].mean())))
print(md_table(pd.DataFrame(rows)))
print("\n(chi2 with 23 df: 5% critical value 35.2, 1% 41.6. Pooled rows are not independent across assets, so the pooled chi2 is overstated by roughly the cross-asset design effect.)\n")
g = M["KXBTC15M"].groupby(M["KXBTC15M"]["close"].dt.hour)
t = pd.DataFrame({"hour_utc": list(g.groups), "n": g["y"].count().values, "frac_yes": g["y"].mean().values,
                  "median_abs_ret_bps": g["ret_bps"].apply(lambda x: x.abs().median()).values,
                  "median_volume": g["vol"].median().values})
print(md_table(t, "{:.3f}"))
# hour-of-day stability: correlation of hourly frac_yes between halves
b = M["KXBTC15M"]
h = len(b) // 2
f1 = b.iloc[:h].groupby(b.iloc[:h]["close"].dt.hour)["y"].mean()
f2 = b.iloc[h:].groupby(b.iloc[h:]["close"].dt.hour)["y"].mean()
print(f"\nBTC hour-of-day frac_yes: correlation between first-half and second-half hourly values = {np.corrcoef(f1, f2)[0, 1]:.3f} (24 points; ~0 means no stable pattern)")
# minute-of-hour slot
g = pooled.groupby(pooled["close"].dt.minute)["y"].agg(["mean", "count"])
print("\nBy slot within the hour (pooled 4 assets):", {int(k): (round(v["mean"], 4), int(v["count"])) for k, v in g.iterrows()})

print("\n## |settle/strike - 1| in bps\n")
rows = []
for s, df in M.items():
    for name, d in (("all", df), ("last 60d", df[df["close"] >= df["close"].iloc[-1] - pd.Timedelta(days=60)])):
        a = d["ret_bps"].abs()
        o = dict(asset=ASSET[s], sample=name, n=len(d))
        for q in (0.1, 0.25, 0.5, 0.75, 0.9, 0.99):
            o[f"q{int(q * 100)}"] = a.quantile(q)
        for th in (0.25, 0.5, 1, 2, 5):
            o[f"P(<{th}bp)"] = (a < th).mean()
        o["exact_tie"] = int((d["S_T"] == d["K"]).sum())
        rows.append(o)
print(md_table(pd.DataFrame(rows), "{:.3f}"))

print("\n## Cross-asset outcome correlation (same window), all history\n")
Y = pd.DataFrame({ASSET[s]: d["y"] for s, d in M.items()}).dropna()
R = pd.DataFrame({ASSET[s]: d["ret_bps"] for s, d in M.items()}).dropna()
print(f"n common windows = {len(Y)}\n\nOutcome (0/1) correlation:\n")
print(md_table(Y.corr().round(3).reset_index().rename(columns={"index": ""}), "{:.3f}"))
print("\nReturn (bps) Spearman correlation:\n")
print(md_table(R.rank().corr().round(3).reset_index().rename(columns={"index": ""}), "{:.3f}"))
allsame = ((Y.sum(axis=1) == 0) | (Y.sum(axis=1) == 4)).mean()
print(f"\nAll four assets same direction in {100 * allsame:.1f}% of windows (12.5% if independent). "
      f"P(ETH up | BTC up) = {Y.loc[Y.BTC == 1, 'ETH'].mean():.3f}, P(ETH up | BTC down) = {Y.loc[Y.BTC == 0, 'ETH'].mean():.3f}")
