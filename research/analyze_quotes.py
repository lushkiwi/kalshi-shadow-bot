"""Q3 (calibration, spreads), Q4 (model vs market), Q5 (structural ideas) from cache/panel.pkl. Prints markdown.

Usage: python analyze_quotes.py [START_ISO_DATE]   (restrict to windows closing on/after the date)
"""
import math
import pickle
import sys

import numpy as np
import pandas as pd

from common import md_table
from kx import CACHE

P = pickle.load(open(CACHE / "panel.pkl", "rb"))
if len(sys.argv) > 1:
    P = P[P["close_ts"] >= pd.Timestamp(sys.argv[1], tz="UTC").timestamp()].copy()
P = P[(P["ask"] > P["bid"]) & (P["ask"] <= 1.0) & (P["bid"] >= 0.0)].copy()
ASSETS = ["BTC", "ETH", "SOL", "XRP"]
phi = np.vectorize(lambda x: 0.5 * (1 + math.erf(x / math.sqrt(2))))


def fee(p):
    return 0.07 * p * (1 - p)


def cl_mean(x, cluster):
    """mean and cluster-robust SE of the mean (clusters = 15-minute windows, shared across assets)."""
    x = np.asarray(x, float)
    ok = ~np.isnan(x)
    x, cluster = x[ok], np.asarray(cluster)[ok]
    n = len(x)
    if n == 0:
        return np.nan, np.nan, 0
    mu = x.mean()
    s = pd.Series(x - mu).groupby(cluster).sum().values
    g = len(s)
    se = math.sqrt((s ** 2).sum()) / n * (math.sqrt(g / (g - 1)) if g > 1 else np.nan)
    return mu, se, n


def cl_slope(yv, xv, cluster):
    """OLS slope of y on x (with intercept), cluster-robust SE."""
    yv, xv = np.asarray(yv, float), np.asarray(xv, float)
    ok = ~(np.isnan(yv) | np.isnan(xv))
    yv, xv, cluster = yv[ok], xv[ok], np.asarray(cluster)[ok]
    xc = xv - xv.mean()
    b = (xc * (yv - yv.mean())).sum() / (xc ** 2).sum()
    a = yv.mean() - b * xv.mean()
    e = yv - a - b * xv
    s = pd.Series(xc * e).groupby(cluster).sum().values
    se = math.sqrt((s ** 2).sum()) / (xc ** 2).sum()
    return b, se, len(yv), a


first, last = pd.to_datetime(P.close_ts.min(), unit="s"), pd.to_datetime(P.close_ts.max(), unit="s")
print(f"Panel: {first} to {last} UTC; windows per asset: "
      + ", ".join(f"{a} {P[P.asset == a].close_ts.nunique()}" for a in ASSETS) + "\n")

# ---------------------------------------------------------------- Q3 calibration
BINS = [0, 0.03, 0.07, 0.15, 0.25, 0.35, 0.45, 0.55, 0.65, 0.75, 0.85, 0.93, 0.97, 1.0001]


def calib(d, title):
    print(f"\n### {title}\n")
    rows = []
    d = d.assign(b=pd.cut(d["mid"], BINS, right=False))
    for b, g in d.groupby("b", observed=True):
        f_, se, n = cl_mean(g["y"], g["close_ts"])
        ev_y, se_y, _ = cl_mean(g["y"] - g["ask"] - fee(g["ask"]), g["close_ts"])
        no_px = 1 - g["bid"]
        ev_n, se_n, _ = cl_mean((1 - g["y"]) - no_px - fee(no_px), g["close_ts"])
        rows.append({"mid bucket": f"{b.left:.2f}-{min(b.right, 1):.2f}", "n": n, "mean mid": g["mid"].mean(), "realised YES": f_, "se": se,
                     "z(real-mid)": (f_ - g["mid"].mean()) / se if se and se > 0 else np.nan,
                     "median spread": g["spread"].median(), "EV buy YES@ask net fee": ev_y, "se ": se_y,
                     "EV buy NO@(1-bid) net fee": ev_n, "se  ": se_n})
    print(md_table(pd.DataFrame(rows)))


print("## Q3. Calibration of the Kalshi quote (mid of candle-close bid/ask) vs realised outcome\n")
print("EV columns are dollars per contract for a taker who buys at the quoted ask (YES) or at 1-bid (NO) at that instant and pays 0.07*p*(1-p). SEs clustered by window.")
for tau in (600, 300, 120, 60):
    calib(P[(P.tau == tau) & (P.asset == "BTC")], f"BTC, {tau // 60} min before close")
for tau in (600, 300, 120, 60):
    calib(P[(P.tau == tau)], f"All four assets pooled, {tau // 60} min before close")

print("\n### Favourite side summary: buy whichever side is priced >= 0.5 at its ask, net of taker fee (pooled 4 assets)\n")
rows = []
for tau in (780, 600, 300, 180, 120, 60):
    d = P[P.tau == tau]
    fav_yes = d["mid"] >= 0.5
    price = np.where(fav_yes, d["ask"], 1 - d["bid"])
    win = np.where(fav_yes, d["y"], 1 - d["y"])
    for lo, hi in ((0.5, 0.7), (0.7, 0.85), (0.85, 0.93), (0.93, 0.97), (0.97, 0.99), (0.99, 1.0001)):
        k = (price >= lo) & (price < hi)
        if k.sum() < 30:
            continue
        ev, se, n = cl_mean((win - price - fee(price))[k], d["close_ts"].values[k])
        gross, seg, _ = cl_mean((win - price)[k], d["close_ts"].values[k])
        rows.append({"min before close": tau // 60, "fav ask": f"{lo:.2f}-{min(hi, 1):.2f}", "n": n, "win rate": win[k].mean(), "mean price": price[k].mean(),
                     "gross EV": gross, "net EV": ev, "se": se, "t": ev / se})
print(md_table(pd.DataFrame(rows)))

print("\n### Spread (ask - bid, dollars) at candle close by minutes-to-close and price level\n")
rows = []
for a in ASSETS:
    for tau in (840, 600, 300, 120, 60):
        d = P[(P.tau == tau) & (P.asset == a)]
        o = {"asset": a, "min before close": tau // 60, "n": len(d), "median": d["spread"].median(), "mean": d["spread"].mean(), "p90": d["spread"].quantile(0.9)}
        for lo, hi, nm in ((0.1, 0.9, "mean, mid 0.10-0.90"), (0.0, 0.1, "mean, mid <0.10"), (0.9, 1.01, "mean, mid >0.90")):
            k = (d["mid"] >= lo) & (d["mid"] < hi)
            o[nm] = d.loc[k, "spread"].mean() if k.sum() > 20 else np.nan
        rows.append(o)
print(md_table(pd.DataFrame(rows)))

# ---------------------------------------------------------------- Q4 model vs market
print("\n## Q4. Simple diffusion model vs market\n")
half = P["close_ts"].quantile(0.5)
P["oos"] = P["close_ts"] > half


def model_p(d, L, scale, basis):
    b = 1.0 if basis == "none" else d[f"basis_{basis}"].values
    S = d["S"].values * b
    sig = np.sqrt(d[f"rv{L}"].values) * scale
    tau_eff = (d["tau"].values - 60) + 20.0
    z = np.log(S / d["K"].values) / np.maximum(sig * np.sqrt(tau_eff), 1e-9)
    return np.clip(phi(z), 0.001, 0.999)


def logloss(p, y):
    return -np.mean(y * np.log(p) + (1 - y) * np.log(1 - p))


ins = P[~P.oos]
grid = []
for basis in ("none", "cur", "med8"):
    for L in (30, 60, 120, 240):
        for sc in (0.8, 0.9, 1.0, 1.1, 1.25, 1.5):
            d = ins.dropna(subset=[f"rv{L}", "basis_cur", "basis_med8"])
            d = d[d[f"rv{L}"] > 0]
            grid.append((logloss(model_p(d, L, sc, basis), d["y"].values), basis, L, sc))
grid.sort()
print("Model: P(up) = Phi( ln(S*basis/K) / (scale * sigma_L * sqrt((tau-60)+20)) ), S = last Coinbase 1-minute close at or before the decision time, "
      "sigma_L = trailing L-minute realised vol. Tuned on the in-sample half only (3 basis choices x 4 lookbacks x 6 vol scales = 72 configs) by log loss:\n")
print(md_table(pd.DataFrame([dict(rank=i + 1, logloss=g[0], basis=g[1], L=g[2], scale=g[3]) for i, g in enumerate(grid[:5])] +
                            [dict(rank="worst", logloss=grid[-1][0], basis=grid[-1][1], L=grid[-1][2], scale=grid[-1][3])]), "{:.5f}"))
_, BASIS, L, SC = grid[0]
P = P.dropna(subset=[f"rv{L}", "basis_cur", "basis_med8"])
P = P[P[f"rv{L}"] > 0].copy()
P["pm"] = model_p(P, L, SC, BASIS)
rows = []
for name, d in (("in-sample", P[~P.oos]), ("out-of-sample", P[P.oos])):
    for a in ASSETS + ["all"]:
        g = d if a == "all" else d[d.asset == a]
        mid = np.clip(g["mid"].values, 0.001, 0.999)
        rows.append(dict(half=name, asset=a, n=len(g), windows=g.close_ts.nunique(), logloss_model=logloss(g["pm"].values, g["y"].values), logloss_market_mid=logloss(mid, g["y"].values),
                         brier_model=np.mean((g["pm"] - g["y"]) ** 2), brier_market=np.mean((g["mid"] - g["y"]) ** 2)))
print(f"\nChosen config: basis={BASIS}, L={L} min, vol scale={SC}. Forecast quality (lower is better), all decision minutes 1..14:\n")
print(md_table(pd.DataFrame(rows), "{:.5f}"))

print("\n### Who is right when they disagree? Regression (y - mid) = a + b*(p_model - mid); b=0: market fully right, b=1: model fully right. Cluster-robust SE.\n")
rows = []
for name, d in (("in-sample", P[~P.oos]), ("out-of-sample", P[P.oos])):
    for lab, k in (("m 1-4 (11-14 min left)", d.m <= 4), ("m 5-9 (6-10 min left)", (d.m >= 5) & (d.m <= 9)), ("m 10-13 (2-5 min left)", (d.m >= 10) & (d.m <= 13)), ("m 14 (1 min left)", d.m == 14), ("all", d.m > 0)):
        g = d[k]
        b, se, n, a = cl_slope(g["y"] - g["mid"], g["pm"] - g["mid"], g["close_ts"])
        rows.append(dict(half=name, minutes=lab, n=n, b=b, se=se, t=b / se, mean_abs_disagree=np.abs(g["pm"] - g["mid"]).mean()))
print(md_table(pd.DataFrame(rows)))

print("\n### Disagreement buckets, out-of-sample half: realised YES frequency vs model vs market\n")
rows = []
oos = P[P.oos]
dis = oos["pm"] - oos["mid"]
for lo, hi in ((-1, -0.12), (-0.12, -0.08), (-0.08, -0.05), (-0.05, -0.03), (-0.03, 0.03), (0.03, 0.05), (0.05, 0.08), (0.08, 0.12), (0.12, 1)):
    g = oos[(dis >= lo) & (dis < hi)]
    f_, se, n = cl_mean(g["y"], g["close_ts"])
    rows.append({"model - mid": f"{lo:+.2f}..{hi:+.2f}", "n": n, "mean model": g["pm"].mean(), "mean mid": g["mid"].mean(), "realised YES": f_, "se": se,
                 "closer to": "model" if abs(f_ - g["pm"].mean()) < abs(f_ - g["mid"].mean()) else "market"})
print(md_table(pd.DataFrame(rows)))


def sim(d, X, fill):
    """Trade when the model disagrees with the quote at the decision instant by more than X. Returns pnl array (nan = no trade / no fill) per row."""
    buy_yes = (d["pm"] - d["ask"]) > X
    buy_no = (d["bid"] - d["pm"]) > X
    y = d["y"].values
    if fill == "optimistic":      # the quote at the decision instant
        py, pn = d["ask"].values, 1 - d["bid"].values
        fy = fn = np.ones(len(d), bool)
    elif fill == "limit+1c":      # limit 1c through the quote, resting for the following minute; filled only if the market trades there; pay the limit
        py, pn = np.minimum(d["ask"].values + 0.01, 0.999), np.minimum(1 - d["bid"].values + 0.01, 0.999)
        fy = d["n_ask_l"].values <= py
        fn = (1 - d["n_bid_h"].values) <= pn
    elif fill == "delay60s":      # quote one minute later
        py, pn = d["n_ask_c"].values, 1 - d["n_bid_c"].values
        fy = fn = ~np.isnan(py)
    elif fill == "pessimistic":   # worst quote of the following minute
        py, pn = d["n_ask_h"].values, 1 - d["n_bid_l"].values
        fy = fn = ~np.isnan(py)
    pnl = np.full(len(d), np.nan)
    ky = buy_yes.values & fy & (py < 1.0) & (py > 0)
    kn = buy_no.values & fn & (pn < 1.0) & (pn > 0) & ~buy_yes.values
    pnl[ky] = y[ky] - py[ky] - fee(py[ky])
    pnl[kn] = (1 - y[kn]) - pn[kn] - fee(pn[kn])
    return pnl, (buy_yes | buy_no).values


print("\n### Simulated P&L per contract (dollars, net of 0.07*p*(1-p) taker fee), decision minutes 1..13 (the final-minute candle is excluded as a fill venue)\n")
print("Fill assumptions: optimistic = quote at the decision instant (zero latency); limit+1c = limit order 1c through that quote, filled only if the following minute's candle reaches it, pay the limit; "
      "delay60s = quote at the end of the following minute; pessimistic = worst quote of the following minute. t = mean / window-clustered SE.\n")
rows = []
for name, d in (("in-sample", P[(~P.oos) & (P.m <= 13)]), ("out-of-sample", P[(P.oos) & (P.m <= 13)])):
    for X in (0.02, 0.04, 0.06, 0.08, 0.12, 0.18):
        o = {"half": name, "X": X}
        for fill in ("optimistic", "limit+1c", "delay60s", "pessimistic"):
            pnl, sig = sim(d, X, fill)
            mu, se, n = cl_mean(pnl, d["close_ts"].values)
            if fill == "optimistic":
                o["signals"] = int(sig.sum())
                o["windows"] = int(d.loc[sig, "close_ts"].nunique())
            if fill == "limit+1c":
                o["fill rate"] = n / max(sig.sum(), 1)
            o[f"{fill}"] = mu
            o[f"t {fill[:4]}"] = mu / se if se and se > 0 else np.nan
        rows.append(o)
print(md_table(pd.DataFrame(rows)))

print("\n### Same, out-of-sample only, by asset and by minutes-to-close (X = 0.06)\n")
rows = []
d0 = P[(P.oos) & (P.m <= 13)]
for lab, d in [(a, d0[d0.asset == a]) for a in ASSETS] + [("m 1-4", d0[d0.m <= 4]), ("m 5-9", d0[(d0.m >= 5) & (d0.m <= 9)]), ("m 10-13", d0[d0.m >= 10]),
                                                          ("mid 0.15-0.85", d0[(d0.mid > 0.15) & (d0.mid < 0.85)]), ("mid outside 0.15-0.85", d0[(d0.mid <= 0.15) | (d0.mid >= 0.85)])]:
    o = {"slice": lab}
    for fill in ("optimistic", "limit+1c", "delay60s", "pessimistic"):
        pnl, sig = sim(d, 0.06, fill)
        mu, se, n = cl_mean(pnl, d["close_ts"].values)
        if fill == "optimistic":
            o["signals"] = int(sig.sum())
        o[fill] = mu
        o[f"se {fill[:4]}"] = se
    rows.append(o)
print(md_table(pd.DataFrame(rows)))

# decision at m=14 (1 minute left): only the optimistic fill is meaningful with 1-minute bars
rows = []
for name, d in (("in-sample", P[(~P.oos) & (P.m == 14)]), ("out-of-sample", P[(P.oos) & (P.m == 14)])):
    for X in (0.04, 0.08, 0.12):
        pnl, sig = sim(d, X, "optimistic")
        mu, se, n = cl_mean(pnl, d["close_ts"].values)
        rows.append(dict(half=name, X=X, signals=n, optimistic=mu, se=se, t=mu / se if se else np.nan))
print("\n### Decision with 1 minute left (m=14), zero-latency fill only -- NOT achievable by a slow bot; shown to size the latency-race prize\n")
print(md_table(pd.DataFrame(rows)))

# ---------------------------------------------------------------- Q5 structural ideas
print("\n## Q5. Structural ideas (each is one pre-specified test; counted in the write-up)\n")
rows = []


def add(name, x, cluster, note=""):
    mu, se, n = cl_mean(x, cluster)
    rows.append({"test": name, "n": n, "mean": mu, "se": se, "t": mu / se if se and se > 0 else np.nan, "note": note})


for nm, d in (("in-sample", P[~P.oos]), ("out-of-sample", P[P.oos])):
    # 1 lag-1 reversal at the first quote: needs previous window's outcome
    g = d[d.m == 1].sort_values(["asset", "close_ts"])
    prev = g.groupby("asset")["y"].shift(1)
    consec = g.groupby("asset")["close_ts"].diff() == 900
    k = consec & prev.notna()
    gg, pv = g[k], prev[k]
    # bet against previous outcome at minute 1
    price = np.where(pv == 1, 1 - gg["bid"], gg["ask"])
    win = np.where(pv == 1, 1 - gg["y"], gg["y"])
    add(f"[1] fade previous window's outcome at minute 1, taker, net fee ({nm})", win - price - fee(price), gg["close_ts"].values, "base-rate reversal is ~1.7 pts")
    add(f"[1b] same, gross of fee and at mid ({nm})", win - np.where(pv == 1, 1 - gg["mid"], gg["mid"]), gg["close_ts"].values, "is the reversal already in the opening mid?")
    # 2 momentum of Kalshi mid: does the last minute's change in mid predict (y - mid)?
    g = d[(d.m >= 2) & (d.m <= 13)]
    dm = g["mid"] - (g["p_bid"] + g["p_ask"]) / 2
    b, se, n, _ = cl_slope(g["y"] - g["mid"], dm, g["close_ts"])
    rows.append({"test": f"[2] slope of (y - mid) on last-minute change in mid ({nm})", "n": n, "mean": b, "se": se, "t": b / se, "note": ">0 under-reaction, <0 over-reaction"})
    # 3 spot momentum within window: sign of spot move since open, conditional on market mid
    g = d[(d.m == 5)]
    mom = np.sign(np.log(g["S"] / g["S_open"]))
    b, se, n, _ = cl_slope(g["y"] - g["mid"], mom, g["close_ts"])
    rows.append({"test": f"[3] slope of (y - mid) on sign(spot move over first 5 min), at 10 min left ({nm})", "n": n, "mean": b, "se": se, "t": b / se, "note": ">0 momentum not priced"})
    # 4 BTC leads alts: does BTC's mid add information to alt outcomes beyond the alt's own mid?
    g = d[(d.m >= 3) & (d.m <= 12)]
    btc = g[g.asset == "BTC"].set_index(["close_ts", "m"])["mid"]
    alt = g[g.asset != "BTC"].join(btc.rename("btc_mid"), on=["close_ts", "m"])
    b, se, n, _ = cl_slope(alt["y"] - alt["mid"], alt["btc_mid"] - alt["mid"], alt["close_ts"])
    rows.append({"test": f"[4] alts: slope of (y - mid) on (BTC mid - own mid) ({nm})", "n": n, "mean": b, "se": se, "t": b / se, "note": ">0 alt quotes lag BTC quotes"})
    # 5 late favourites: buy favourite at ask with 2 and 1 min left when ask in [0.90, 0.99)
    for tau in (120, 60):
        g = d[d.tau == tau]
        fav_yes = g["mid"] >= 0.5
        price = np.where(fav_yes, g["ask"], 1 - g["bid"])
        win = np.where(fav_yes, g["y"], 1 - g["y"])
        k = (price >= 0.90) & (price < 0.99)
        add(f"[5] buy favourite priced 0.90-0.99 at ask, {tau // 60} min left, net fee ({nm})", (win - price - fee(price))[k], g["close_ts"].values[k], f"win rate {win[k].mean():.4f} vs price {price[k].mean():.4f}")
    # 6 long shots: buy the underdog at its ask when priced <= 0.10 with 5 min left
    g = d[d.tau == 300]
    dog_yes = g["mid"] < 0.5
    price = np.where(dog_yes, g["ask"], 1 - g["bid"])
    win = np.where(dog_yes, g["y"], 1 - g["y"])
    k = price <= 0.10
    add(f"[6] buy underdog priced <=0.10 at ask, 5 min left, net fee ({nm})", (win - price - fee(price))[k], g["close_ts"].values[k], f"win rate {win[k].mean():.4f} vs price {price[k].mean():.4f}")
    # 7 opening-quote bias: mid at minute 1 vs outcome
    g = d[d.m == 1]
    add(f"[7] y - mid at minute 1 ({nm})", g["y"] - g["mid"], g["close_ts"].values, f"mean mid {g['mid'].mean():.4f}, frac YES {g['y'].mean():.4f}")
    # 8 US-hours vs off-hours calibration slope at 5 min left
    g = d[d.tau == 300]
    hr = pd.to_datetime(g["close_ts"], unit="s").dt.hour
    for lab, k in (("13-21 UTC", (hr >= 13) & (hr < 21)), ("other hours", ~((hr >= 13) & (hr < 21)))):
        b, se, n, _ = cl_slope(g["y"][k], g["mid"][k], g["close_ts"][k])
        rows.append({"test": f"[8] calibration slope of y on mid, 5 min left, {lab} ({nm})", "n": n, "mean": b, "se": se, "t": (b - 1) / se, "note": "t is vs slope=1; >1 favourites under-priced"})
    # 9 POST-HOC (suggested by the favourite table computed on the full sample): extreme favourites 0.97-0.99 with 3-10 minutes left
    g = d[(d.tau >= 180) & (d.tau <= 600)]
    fav_yes = g["mid"] >= 0.5
    price = np.where(fav_yes, g["ask"], 1 - g["bid"])
    win = np.where(fav_yes, g["y"], 1 - g["y"])
    k = (price >= 0.97) & (price < 0.99)
    add(f"[9] POST-HOC buy favourite priced 0.97-0.99 at ask, 3-10 min left, net fee ({nm})", (win - price - fee(price))[k], g["close_ts"].values[k],
        f"win rate {win[k].mean():.4f} vs price {price[k].mean():.4f}; {len(np.unique(g['close_ts'].values[k]))} windows")
    for a in ASSETS:
        ka = k & (g["asset"].values == a)
        add(f"[9] ... {a} only ({nm})", (win - price - fee(price))[ka], g["close_ts"].values[ka], f"win rate {win[ka].mean():.4f} vs price {price[ka].mean():.4f}")
    # 10 POST-HOC (follow-up to [4]): when an alt's quote diverges from BTC's by > 0.25, back the alt's own direction
    g = d[(d.m >= 3) & (d.m <= 12)]
    btc = g[g.asset == "BTC"].set_index(["close_ts", "m"])["mid"]
    alt = g[g.asset != "BTC"].join(btc.rename("btc_mid"), on=["close_ts", "m"]).dropna(subset=["btc_mid"])
    div = alt["btc_mid"] - alt["mid"]
    k = div.abs() > 0.25
    price = np.where(div > 0, 1 - alt["bid"], alt["ask"])
    win = np.where(div > 0, 1 - alt["y"], alt["y"])
    add(f"[10] POST-HOC alt diverges from BTC by >0.25: buy the alt's own direction at the quote, net fee ({nm})", (win - price - fee(price))[k.values], alt["close_ts"].values[k.values],
        f"win rate {win[k.values].mean():.4f} vs price {price[k.values].mean():.4f}")
print(md_table(pd.DataFrame(rows)))
