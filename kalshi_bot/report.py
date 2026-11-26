"""Evaluation report for the Kalshi 15-minute crypto shadow bot.

    python -m kalshi_bot.report [--db data/kalshi.db] [--run live] [--since ISO-or-hours]
                                [--until ISO-or-hours] [--out reports/] [--stdout]
    python -m kalshi_bot.report --compare RUN_A RUN_B [--since ...] [--until ...]

Reads the SQLite DB strictly read-only and writes reports/latest.{md,json} plus timestamped
copies. `build_report(store, run, since, until)` returns the report as a JSON-serialisable
dict; `render_markdown(report)` turns it into the markdown the review job reads.

Design rules
- Statistical unit = one 15-minute window (all assets closing at the same close_ts are one
  cluster, because their outcomes are strongly correlated). Fills are never treated as
  independent.
- Trading statistics select markets by close_ts in [since, until); tick statistics select
  ticks by ts in the same interval.
- `ticks` is only ever touched through its indexes: aggregate counts use the covering
  (ts, ticker) index, point lookups use the (ticker, ts) primary key.
"""
from __future__ import annotations

import argparse
import bisect
import json
import math
import os
import re
import sqlite3
import sys
import time
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .report_render import render_compare_markdown, render_markdown  # re-exported
from .report_stats import (bootstrap_mean_ci, clustered_mean, mad, max_drawdown, mean, median,
                           one_sample, pearson, stdev)
from .store import DEFAULT_DB, Store

__all__ = ["build_report", "render_markdown", "build_compare", "render_compare_markdown", "write_report",
           "verdict", "parse_time", "main"]

REPORT_VERSION = 1
PROJECT_ROOT = Path(__file__).resolve().parent.parent

WINDOW_SECONDS = 900.0        # one cluster = one 15-minute window (keyed by market close_ts)
TAKER_FEE_RATE = 0.07

# ---- verdict rules (printed in the report; change them here only) --------------------------
MIN_WINDOWS = 100             # fewer traded windows than this -> "insufficient data"
MIN_FILLS = 100               # fewer settled fills than this -> "insufficient data"
MIN_TAIL_WINDOWS = 5          # need at least this many winning AND losing windows
T_THRESHOLD = 2.0             # |clustered t| needed, in addition to the bootstrap CI excluding 0
BOOT_RESAMPLES = 2000
BOOT_SEED = 20261126
ALPHA = 0.05

V_NO_FILLS = "no settled fills"
V_INSUFFICIENT = "insufficient data"
V_NO_EVIDENCE = "no evidence of edge"
V_NEGATIVE = "likely negative"
V_PROMISING = "promising (CI excludes 0)"

VERDICT_RULES = [
    f"Unit of analysis: net P&L per 15-minute window (all assets with the same close_ts summed "
    f"into one number). Only windows in which the strategy has at least one settled fill count.",
    f"'{V_NO_FILLS}': zero settled fills.",
    f"'{V_INSUFFICIENT}': fewer than {MIN_WINDOWS} windows, or fewer than {MIN_FILLS} settled fills, "
    f"or fewer than {MIN_TAIL_WINDOWS} winning windows, or fewer than {MIN_TAIL_WINDOWS} losing windows "
    f"(if one tail has barely been observed the variance is underestimated, e.g. favourites that "
    f"have not lost yet), or zero variance.",
    f"'{V_PROMISING}': otherwise, if the bootstrap 95% CI of mean P&L per window is entirely above 0 "
    f"AND clustered t >= {T_THRESHOLD:g}.",
    f"'{V_NEGATIVE}': otherwise, if the CI is entirely below 0 AND t <= -{T_THRESHOLD:g}.",
    f"'{V_NO_EVIDENCE}': everything else (the CI includes 0: indistinguishable from luck).",
    f"Bootstrap: percentile method, {BOOT_RESAMPLES} resamples of whole windows, fixed seed {BOOT_SEED}.",
    f"'Bonf.' = two-sided p < {ALPHA:g}/K where K = number of strategy versions with settled fills in "
    f"this report. A 'promising' row that fails Bonferroni is a candidate, not a finding.",
]

# ---- breakdown / calibration thresholds ----------------------------------------------------
MIN_BREAKDOWN_FILLS = 100     # strategy version needs this many settled fills before any breakdown is shown
MIN_BUCKET_FILLS = 30         # a breakdown bucket below this (or below MIN_BUCKET_WINDOWS) is flagged low-n
MIN_BUCKET_WINDOWS = 20
MIN_CALIB_DECISIONS = 50      # reliability table needs this many decisions
PROB_EPS = 1e-4               # clip for log loss

TAUS = (600, 300, 120, 60, 30, 10)
TAU_EDGES = [0, 10, 30, 60, 120, 300, 600, 900]
DECILE_EDGES = [i / 10 for i in range(11)]
MID_EDGES = [0.0, 0.05] + [i / 10 for i in range(1, 10)] + [0.95, 1.0]

GAP_SECONDS = 60.0            # tick gaps longer than this are listed
SETTLE_GRACE = 600.0          # a market unsettled this long after close is "overdue"
COVERAGE_ALERT = 0.95
MAX_CALIB_MARKETS = 20000     # market calibration samples at most this many (most recent) markets

CAVEATS_FIXED = [
    "Shadow fills are simulated, not real. Taker fills assume the displayed book was really there "
    "after the configured latency; maker fills depend on a queue-position model and are OPTIMISTIC "
    "(no adverse-selection penalty beyond the model, no hidden queue). Treat maker P&L as an upper bound.",
    "The four assets are strongly correlated: one 15-minute window is roughly ONE independent bet, "
    "not four. All uncertainty figures here are per window for that reason; never recompute them per fill.",
    "A short sample of binary bets can look excellent by luck alone, especially when buying favourites "
    "(many small wins, rare large losses). Windows, not dollars, are the measure of how much is known.",
    "Model-calibration tables only cover moments at which a strategy chose to trade (selection effect).",
    "Basis statistics measure our composite against Kalshi's official settlement value; a market "
    "whose strike is within that error of spot is not predictable from our feed.",
]


# =============================================================================================
# small helpers
# =============================================================================================
def _num(v: Any) -> float | None:
    """A finite float, or None."""
    if v is None or isinstance(v, bool):
        return None
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return f if math.isfinite(f) else None


def _meta(s: Any) -> dict:
    if not s:
        return {}
    try:
        d = json.loads(s)
    except (ValueError, TypeError):
        return {}
    return d if isinstance(d, dict) else {}


def _div(a: float | None, b: float | None) -> float | None:
    if a is None or b is None or b == 0:
        return None
    return a / b


def _iso(ts: float | None) -> str | None:
    if ts is None:
        return None
    try:
        return datetime.fromtimestamp(ts, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    except (OverflowError, OSError, ValueError):
        return None


def _in_range(ts: float | None, since: float | None, until: float | None) -> bool:
    if ts is None:
        return False
    return (since is None or ts >= since) and (until is None or ts < until)


def _where(col: str, since: float | None, until: float | None, extra: str = "") -> tuple[str, list]:
    conds, params = ([extra] if extra else []), []
    if since is not None:
        conds.append(f"{col} >= ?")
        params.append(since)
    if until is not None:
        conds.append(f"{col} < ?")
        params.append(until)
    return (" WHERE " + " AND ".join(conds)) if conds else "", params


def _scalar(store: Store, sql: str, params=()) -> Any:
    row = store.execute(sql, tuple(params)).fetchone()
    return None if row is None else row[0]


def _tables(store: Store) -> set[str]:
    return {r[0] for r in store.query("SELECT name FROM sqlite_master WHERE type = 'table'")}


def _ticks_from(store: Store) -> str:
    """FROM clause that pins aggregate tick queries to the covering (ts, ticker) index."""
    has = store.query("SELECT 1 FROM sqlite_master WHERE type = 'index' AND name = 'ticks_ts'")
    return "ticks INDEXED BY ticks_ts" if has else "ticks"


_TICKER_ASSET = re.compile(r"^KX([A-Z0-9]+?)15M")


def _asset_from_ticker(ticker: str) -> str:
    m = _TICKER_ASSET.match(ticker or "")
    return m.group(1) if m else "?"


def _bucket(edges: list[float], x: float) -> int:
    """Index of the half-open bucket [edges[i], edges[i+1]) holding x; the last bucket is closed."""
    i = bisect.bisect_right(edges, x) - 1
    return min(max(i, 0), len(edges) - 2)


def _bucket_label(edges: list[float], i: int, nd: int = 2) -> str:
    return f"{edges[i]:.{nd}f}-{edges[i + 1]:.{nd}f}"


def _window_key(close_ts: float | None, fallback_ts: float) -> float:
    if close_ts is not None:
        return float(round(close_ts))
    return math.ceil(fallback_ts / WINDOW_SECONDS) * WINDOW_SECONDS


def load_tick_interval(config_path: str | Path | None = None) -> float:
    """[bot].tick_interval from config.toml (default 1.0 if the file or key is missing)."""
    path = Path(config_path) if config_path else PROJECT_ROOT / "config.toml"
    try:
        import tomllib
        with open(path, "rb") as fh:
            v = _num(tomllib.load(fh).get("bot", {}).get("tick_interval"))
        return v if v and v > 0 else 1.0
    except (OSError, ValueError):
        return 1.0


def parse_time(s: str | None, now: float) -> float | None:
    """'24' / '24h' / '90m' / '7d' = that long before now; a number > 1e8 = epoch seconds;
    otherwise ISO-8601 (naive values are UTC)."""
    if s is None:
        return None
    s = s.strip()
    m = re.fullmatch(r"(\d+(?:\.\d*)?)\s*([smhdw]?)", s.lower())
    if m:
        v, unit = float(m.group(1)), m.group(2)
        if not unit and v > 1e8:
            return v
        return now - v * {"": 3600.0, "s": 1.0, "m": 60.0, "h": 3600.0, "d": 86400.0, "w": 604800.0}[unit]
    dt = datetime.fromisoformat(s.replace("Z", "+00:00").replace("z", "+00:00"))
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.timestamp()


def _clean(o: Any) -> Any:
    """Make a structure strictly JSON-serialisable (NaN/inf -> null, tuples -> lists, str keys)."""
    if isinstance(o, float):
        return o if math.isfinite(o) else None
    if isinstance(o, dict):
        return {str(k): _clean(v) for k, v in o.items()}
    if isinstance(o, (list, tuple, set)):
        return [_clean(v) for v in o]
    return o


# =============================================================================================
# 1. data health
# =============================================================================================
def _load_markets(store: Store, since: float | None, until: float | None) -> dict[str, dict]:
    """Markets closing in the window, padded by an hour each side so ticks map to an asset."""
    where, params = _where("close_ts", None if since is None else since - 3600.0,
                           None if until is None else until + 3600.0)
    out = {}
    for r in store.execute("SELECT ticker, asset, open_ts, close_ts, strike, result, expiration_value, "
                           "our_value, settled_ts FROM markets" + where, tuple(params)):
        d = dict(r)
        d["in_range"] = _in_range(d["close_ts"], since, until)
        out[d["ticker"]] = d
    return out


def _tick_health(store: Store, markets: dict[str, dict], since, until, now, interval: float,
                 alerts: list[str], missing: list[str]) -> dict:
    tf = _ticks_from(store)
    where, params = _where("ts", since, until)
    first = _scalar(store, f"SELECT ts FROM {tf}{where} ORDER BY ts ASC LIMIT 1", params)
    last = _scalar(store, f"SELECT ts FROM {tf}{where} ORDER BY ts DESC LIMIT 1", params)
    out: dict[str, Any] = {"first_ts": first, "last_ts": last, "first_iso": _iso(first), "last_iso": _iso(last),
                           "n": 0, "span_seconds": None, "last_tick_age": None, "by_asset": {}, "by_day": [],
                           "expected_note": f"expected = seconds / tick_interval ({interval:g}s) per asset, i.e. "
                                            "assumes exactly one open market per asset at all times"}
    if first is None:
        missing.append("ticks: no rows in the selected window - no market data was recorded, so coverage and "
                       "market calibration are unavailable")
        return out
    first_ever = first if since is None else _scalar(store, f"SELECT ts FROM {tf} ORDER BY ts ASC LIMIT 1")
    span = last - first
    out["span_seconds"] = span
    out["last_tick_age"] = now - last
    if until is None and now - last > max(120.0, 10 * interval):
        alerts.append(f"last tick is {(now - last) / 60:.1f} min old - the recorder may be down")

    def asset_of(ticker: str) -> str:
        m = markets.get(ticker)
        return m["asset"] if m else _asset_from_ticker(ticker)

    # ---- overall + per-day counts: one pass over the covering index -------------------------
    n_by_asset: dict[str, int] = defaultdict(int)
    n_by_day: dict[int, dict[str, int]] = defaultdict(lambda: defaultdict(int))
    n_by_ticker: dict[str, int] = defaultdict(int)
    for d, ticker, n in store.execute(
            f"SELECT CAST(ts / 86400 AS INTEGER) AS d, ticker, count(*) FROM {tf}{where} GROUP BY d, ticker",
            tuple(params)):
        a = asset_of(ticker)
        n_by_asset[a] += n
        n_by_day[d][a] += n
        n_by_ticker[ticker] += n
    assets = sorted(set(n_by_asset) | {m["asset"] for m in markets.values() if m["in_range"]})
    out["n"] = sum(n_by_asset.values())
    expected = span / interval + 1.0
    for a in assets:
        cov = n_by_asset.get(a, 0) / expected
        out["by_asset"][a] = {"n": n_by_asset.get(a, 0), "expected": expected, "coverage": cov}
        if cov < COVERAGE_ALERT:
            alerts.append(f"tick coverage for {a} is {cov * 100:.1f}% over the report window")
    for d in sorted(n_by_day):
        lo, hi = max(d * 86400.0, first), min((d + 1) * 86400.0, last)
        exp_d = max((hi - lo) / interval, 1.0)
        out["by_day"].append({"day": _iso(d * 86400.0)[:10], "expected": exp_d,
                              "by_asset": {a: {"n": n_by_day[d].get(a, 0),
                                               "coverage": n_by_day[d].get(a, 0) / exp_d} for a in assets}})
    unknown = [t for t in n_by_ticker if t not in markets]
    out["tickers_with_ticks"] = len(n_by_ticker)
    out["tickers_missing_from_markets"] = len(unknown)
    if unknown:
        alerts.append(f"{len(unknown)} ticker(s) have ticks but no row in `markets` (e.g. {unknown[0]})")
    no_ticks = sorted(t for t, m in markets.items()
                      if m["open_ts"] >= first and m["close_ts"] <= last and t not in n_by_ticker)
    out["markets_without_ticks"] = {"n": len(no_ticks), "examples": no_ticks[:10]}

    # ---- last 24h: per-minute buckets -> hourly coverage and exact gaps > GAP_SECONDS -------
    end = now if until is None else min(until, now)
    start = max(end - 86400.0, first_ever if first_ever is not None else first,
                since if since is not None else -math.inf)
    last24: dict[str, Any] = {"start_ts": start, "end_ts": end, "start_iso": _iso(start), "end_iso": _iso(end),
                              "hours": [], "gaps": [], "gap_seconds_by_asset": {}, "coverage_by_asset": {}}
    out["last_24h"] = last24
    if end <= start:
        return out
    per_min: dict[str, dict[int, list]] = defaultdict(dict)   # asset -> minute -> [n, lo, hi]
    for mnt, ticker, n, lo, hi in store.execute(
            f"SELECT CAST(ts / 60 AS INTEGER) AS m, ticker, count(*), min(ts), max(ts) FROM {tf} "
            "WHERE ts >= ? AND ts < ? GROUP BY m, ticker", (start, end)):
        cell = per_min[asset_of(ticker)].setdefault(mnt, [0, lo, hi])
        cell[0] += n
        cell[1] = min(cell[1], lo)
        cell[2] = max(cell[2], hi)
    assets24 = sorted(set(assets) | set(per_min))
    h0, h1 = int(start // 3600), int(math.ceil(end / 3600.0)) - 1
    hour_n: dict[str, dict[int, int]] = {a: defaultdict(int) for a in assets24}
    for a, mins in per_min.items():
        for mnt, (n, _, _) in mins.items():
            hour_n[a][mnt // 60] += n
    for h in range(h0, h1 + 1):
        secs = min((h + 1) * 3600.0, end) - max(h * 3600.0, start)
        exp_h = secs / interval
        last24["hours"].append({
            "hour_ts": h * 3600.0, "hour_iso": _iso(h * 3600.0), "seconds": secs, "expected": exp_h,
            "by_asset": {a: {"n": hour_n[a].get(h, 0),
                             "coverage": (hour_n[a].get(h, 0) / exp_h) if exp_h >= 1 else None}
                         for a in assets24}})
    total_exp = (end - start) / interval
    for a in assets24:
        mins = per_min.get(a, {})
        prev, gap_total = start, 0.0
        for mnt in sorted(mins):
            _, lo, hi = mins[mnt]
            if lo - prev > GAP_SECONDS:
                last24["gaps"].append({"asset": a, "start_ts": prev, "end_ts": lo, "seconds": lo - prev,
                                       "start_iso": _iso(prev), "end_iso": _iso(lo), "open_ended": False})
                gap_total += lo - prev
            prev = hi
        if end - prev > GAP_SECONDS:
            last24["gaps"].append({"asset": a, "start_ts": prev, "end_ts": end, "seconds": end - prev,
                                   "start_iso": _iso(prev), "end_iso": _iso(end), "open_ended": True})
            gap_total += end - prev
        last24["gap_seconds_by_asset"][a] = gap_total
        last24["coverage_by_asset"][a] = (sum(c[0] for c in mins.values()) / total_exp) if total_exp >= 1 else None
    last24["gaps"].sort(key=lambda g: (g["start_ts"], g["asset"]))
    last24["n_gaps"] = len(last24["gaps"])
    if last24["gaps"]:
        alerts.append(f"{len(last24['gaps'])} tick gap(s) longer than {GAP_SECONDS:g}s in the last 24h "
                      f"(total {sum(last24['gap_seconds_by_asset'].values()) / 60:.1f} asset-minutes)")
    del last24["gaps"][500:]
    return out


def _market_health(markets: dict[str, dict], now: float, alerts: list[str], missing: list[str]) -> dict:
    rows = [m for m in markets.values() if m["in_range"]]
    out: dict[str, Any] = {"seen": len(rows), "settled": 0, "open": 0, "unsettled_past_close": 0, "overdue": 0,
                           "overdue_examples": [], "by_asset": {}, "first_close_iso": None, "last_close_iso": None,
                           "settle_lag_median": None, "settle_lag_max": None, "overdue_grace_seconds": SETTLE_GRACE}
    if not rows:
        missing.append("markets: no rows in the selected window")
        return out
    lags, overdue = [], []
    by_asset: dict[str, dict] = defaultdict(lambda: {"seen": 0, "settled": 0, "open": 0, "unsettled_past_close": 0,
                                                     "overdue": 0, "first_close": None, "last_close": None})
    for m in rows:
        a = by_asset[m["asset"]]
        a["seen"] += 1
        a["first_close"] = m["close_ts"] if a["first_close"] is None else min(a["first_close"], m["close_ts"])
        a["last_close"] = m["close_ts"] if a["last_close"] is None else max(a["last_close"], m["close_ts"])
        if m["result"] is not None:
            a["settled"] += 1
            if m["settled_ts"] is not None:
                lags.append(m["settled_ts"] - m["close_ts"])
        elif m["close_ts"] > now:
            a["open"] += 1
        else:
            a["unsettled_past_close"] += 1
            if now - m["close_ts"] > SETTLE_GRACE:
                a["overdue"] += 1
                overdue.append(m)
    for name, a in sorted(by_asset.items()):
        a["expected_by_span"] = (a["last_close"] - a["first_close"]) / WINDOW_SECONDS + 1.0
        a["seen_vs_expected"] = a["seen"] / a["expected_by_span"]
        out["by_asset"][name] = a
        for k in ("settled", "open", "unsettled_past_close", "overdue"):
            out[k] += a[k]
    out["first_close_iso"] = _iso(min(m["close_ts"] for m in rows))
    out["last_close_iso"] = _iso(max(m["close_ts"] for m in rows))
    out["settle_lag_median"] = median(lags) if lags else None
    out["settle_lag_max"] = max(lags) if lags else None
    overdue.sort(key=lambda m: m["close_ts"])
    out["overdue_examples"] = [{"ticker": m["ticker"], "close_iso": _iso(m["close_ts"]),
                                "minutes_past_close": (now - m["close_ts"]) / 60.0} for m in overdue[:20]]
    if overdue:
        alerts.append(f"{len(overdue)} market(s) still unsettled more than {SETTLE_GRACE / 60:.0f} min after close "
                      f"(oldest {overdue[0]['ticker']})")
    if out["settled"] == 0:
        missing.append("markets: none settled in the selected window - no P&L, calibration or basis can be computed")
    return out


def _basis(markets: dict[str, dict], alerts: list[str]) -> dict:
    """Our 60s average vs the official expiration value, in basis points, per asset."""
    vals: dict[str, list[float]] = defaultdict(list)
    flips: dict[str, list[int]] = defaultdict(lambda: [0, 0])     # asset -> [would-flip, n with strike]
    settled = no_ours = 0
    for m in markets.values():
        if not m["in_range"] or m["result"] is None:
            continue
        settled += 1
        ours, off = _num(m["our_value"]), _num(m["expiration_value"])
        if ours is None or off is None or off <= 0:
            no_ours += 1
            continue
        vals[m["asset"]].append((ours / off - 1.0) * 1e4)
        strike = _num(m["strike"])
        if strike is not None:
            flips[m["asset"]][1] += 1
            if (ours >= strike) != (m["result"] == "yes"):
                flips[m["asset"]][0] += 1

    def summarise(xs: list[float], fl: list[int]) -> dict:
        return {"n": len(xs), "median_bps": median(xs), "mad_bps": mad(xs), "mean_bps": mean(xs),
                "std_bps": stdev(xs), "max_abs_bps": max((abs(x) for x in xs), default=None),
                "result_disagreements": fl[0], "n_with_strike": fl[1], "disagreement_rate": _div(fl[0], fl[1])}

    out = {"settled_markets": settled, "missing_values": no_ours, "by_asset": {},
           "note": "bps = (our_value / expiration_value - 1) * 1e4. 'result disagreements' = settled markets where "
                   "our own 60s average falls on the other side of the strike from the official result."}
    for a in sorted(vals):
        out["by_asset"][a] = summarise(vals[a], flips[a])
    allv = [x for xs in vals.values() for x in xs]
    out["overall"] = summarise(allv, [sum(f[0] for f in flips.values()), sum(f[1] for f in flips.values())])
    if settled and no_ours:
        alerts.append(f"{no_ours} of {settled} settled markets lack our_value/expiration_value - basis is untracked for them")
    return out


def _heartbeats(store: Store, since, until, now, alerts: list[str], missing: list[str]) -> dict:
    where, params = _where("ts", since, until)
    end = now if until is None else min(until, now)
    rows = store.query("SELECT component, count(*) AS n, sum(CASE WHEN ok = 0 THEN 1 ELSE 0 END) AS fails, "
                       "min(ts) AS lo, max(ts) AS hi FROM heartbeats" + where + " GROUP BY component", tuple(params))
    out: dict[str, Any] = {"components": []}
    if not rows:
        missing.append("heartbeats: no rows in the selected window - feed uptime cannot be assessed")
        return out
    fails24 = {r[0]: r[1] for r in store.query(
        "SELECT component, sum(CASE WHEN ok = 0 THEN 1 ELSE 0 END) FROM heartbeats WHERE ts >= ? AND ts < ? "
        "GROUP BY component", (end - 86400.0, end))}
    for r in rows:
        exp = math.floor((r["hi"] - r["lo"]) / 60.0) + 1
        c = {"component": r["component"], "n": r["n"], "failures": r["fails"] or 0,
             "failure_rate": (r["fails"] or 0) / r["n"], "failures_24h": fails24.get(r["component"]) or 0,
             "expected_minutes": exp, "missing_minutes": max(0, exp - r["n"]),
             "first_iso": _iso(r["lo"]), "last_iso": _iso(r["hi"]), "last_age": now - r["hi"],
             "last_failure_iso": None, "last_failure_detail": None}
        if c["failures"]:
            w2, p2 = _where("ts", since, until, "component = ? AND ok = 0")
            lf = store.execute("SELECT ts, detail FROM heartbeats" + w2 + " ORDER BY ts DESC LIMIT 1",
                               (r["component"], *p2)).fetchone()
            if lf:
                c["last_failure_iso"], c["last_failure_detail"] = _iso(lf[0]), (lf[1] or "")[:200]
            alerts.append(f"heartbeat failures for {c['component']}: {c['failures']} of {c['n']} "
                          f"({c['failures_24h']} in the last 24h)")
        out["components"].append(c)
    return out


def _data_health(store: Store, tables: set[str], markets: dict[str, dict], since, until, now, interval,
                 alerts: list[str], missing: list[str]) -> dict:
    out: dict[str, Any] = {"tick_interval": interval}
    size = 0
    for suffix in ("", "-wal"):
        try:
            size += os.path.getsize(str(store.path) + suffix)
        except OSError:
            pass
    out["db_bytes"] = size
    for name, fn in (("ticks", lambda: _tick_health(store, markets, since, until, now, interval, alerts, missing)),
                     ("markets", lambda: _market_health(markets, now, alerts, missing)),
                     ("basis", lambda: _basis(markets, alerts)),
                     ("heartbeats", lambda: _heartbeats(store, since, until, now, alerts, missing))):
        table = "markets" if name == "basis" else name
        if table not in tables:
            out[name] = {"error": f"table `{table}` does not exist"}
            continue
        try:
            out[name] = fn()
        except sqlite3.Error as e:   # schema drift: say so instead of dying
            out[name] = {"error": f"{type(e).__name__}: {e}"}
            alerts.append(f"data health / {name} failed: {e}")
    return out


# =============================================================================================
# 2-3. scoreboard and breakdowns
# =============================================================================================
def _load_fills(store: Store, run: str, since, until, integrity: dict) -> list[dict]:
    out = []
    sql = ("SELECT f.id, f.ts, f.strategy, f.version, f.ticker, f.side, f.kind, f.price, f.qty, f.fee, "
           "f.result, f.payout, f.pnl, m.asset AS asset, m.close_ts AS close_ts, m.result AS m_result, "
           "o.ts AS o_ts, o.meta AS meta, o.id AS o_id "
           "FROM fills f LEFT JOIN markets m ON m.ticker = f.ticker LEFT JOIN orders o ON o.id = f.order_id "
           "WHERE f.run = ?")
    for r in store.execute(sql, (run,)):
        close = _window_key(r["close_ts"], r["ts"])
        if not _in_range(close, since, until):
            continue
        if r["close_ts"] is None:
            integrity["fills_without_market"] += 1
        if r["o_id"] is None:
            integrity["fills_without_order"] += 1
        price, qty, fee = float(r["price"]), float(r["qty"]), float(r["fee"] or 0.0)
        meta = _meta(r["meta"])
        tau = _num(meta.get("tau"))
        if tau is None:
            tau = close - (r["o_ts"] if r["o_ts"] is not None else r["ts"])
        f = {"strategy": r["strategy"], "version": r["version"], "ticker": r["ticker"],
             "asset": r["asset"] or _asset_from_ticker(r["ticker"]), "side": r["side"], "kind": r["kind"],
             "price": price, "qty": qty, "fee": fee, "ts": r["ts"], "close_ts": close, "tau": tau,
             "edge": _num(meta.get("edge")), "settled": r["result"] in ("yes", "no")}
        if f["settled"]:
            win = r["side"] == r["result"]
            payout_calc = qty if win else 0.0
            pnl_calc = payout_calc - price * qty - fee
            pnl = _num(r["pnl"])
            if pnl is None:
                integrity["settled_fills_missing_pnl"] += 1
                pnl = pnl_calc
            elif abs(pnl - pnl_calc) > 1e-6:
                integrity["pnl_mismatch"] += 1
                integrity["pnl_mismatch_abs_dollars"] += abs(pnl - pnl_calc)
            if r["m_result"] is not None and r["m_result"] != r["result"]:
                integrity["fill_result_differs_from_market"] += 1
            payout = _num(r["payout"])
            f.update(win=win, pnl=pnl, payout=payout if payout is not None else payout_calc)
        elif r["m_result"] is not None:
            integrity["unsettled_fills_in_settled_markets"] += 1
        out.append(f)
    return out


def _perf(fs: list[dict], boot: bool) -> dict:
    """Performance of a set of SETTLED fills, with uncertainty clustered by 15-minute window."""
    n = len(fs)
    contracts = sum(f["qty"] for f in fs)
    staked = sum(f["price"] * f["qty"] for f in fs)
    fees = sum(f["fee"] for f in fs)
    payout = sum(f["payout"] for f in fs)
    net = sum(f["pnl"] for f in fs)
    wins = sum(1 for f in fs if f["win"])
    won_qty = sum(f["qty"] for f in fs if f["win"])
    by_w: dict[float, float] = defaultdict(float)
    for f in fs:
        by_w[f["close_ts"]] += f["pnl"]
    keys = sorted(by_w)
    xs = [by_w[k] for k in keys]
    st = one_sample(xs)
    out = {
        "fills": n, "contracts": contracts, "staked": staked, "fees": fees, "payout": payout,
        "gross_pnl": payout - staked, "net_pnl": net, "roi": _div(net, staked),
        "win_rate": _div(wins, n), "win_rate_contracts": _div(won_qty, contracts),
        "breakeven_win_rate": _div(staked + fees, contracts), "avg_price": _div(staked, contracts),
        "pnl_per_contract": _div(net, contracts),
        "windows": st["n"], "win_windows": sum(1 for x in xs if x > 0), "loss_windows": sum(1 for x in xs if x < 0),
        "mean_per_window": st["mean"], "sd_per_window": st["sd"], "se_per_window": st["se"],
        "t_stat": st["t"], "p_value": st["p"], "max_drawdown": max_drawdown(xs),
        "first_close_iso": _iso(keys[0]) if keys else None, "last_close_iso": _iso(keys[-1]) if keys else None,
    }
    if boot:
        lo, hi, b = bootstrap_mean_ci(xs, BOOT_RESAMPLES, BOOT_SEED, ALPHA)
        nw = st["n"]
        out["ci95_mean_per_window"] = None if lo is None else [lo, hi]
        out["ci95_total"] = None if lo is None else [lo * nw, hi * nw]
        out["ci95_roi"] = None if lo is None or not staked else [lo * nw / staked, hi * nw / staked]
        out["bootstrap_resamples"] = b
        # does the model's claimed edge materialise? (fills that carry an edge in orders.meta)
        ef = [f for f in fs if f["edge"] is not None]
        eq = sum(f["qty"] for f in ef)
        gap_w: dict[float, list[float]] = defaultdict(lambda: [0.0, 0.0])
        for f in ef:
            g = gap_w[f["close_ts"]]
            g[0] += f["pnl"] - f["edge"] * f["qty"]
            g[1] += f["qty"]
        cm = clustered_mean(gap_w.values())
        out["edge"] = {"fills_with_edge": len(ef),
                       "claimed_per_contract": _div(sum(f["edge"] * f["qty"] for f in ef), eq),
                       "realized_per_contract": _div(sum(f["pnl"] for f in ef), eq),
                       "realized_minus_claimed": cm["mean"], "se_clustered": cm["se"], "t": cm["t"]}
        days: dict[int, list[float]] = defaultdict(lambda: [0.0, 0])
        for k, x in zip(keys, xs):
            d = days[int(k // 86400)]
            d[0] += x
            d[1] += 1
        out["by_day"] = [{"day": _iso(d * 86400.0)[:10], "net_pnl": v[0], "windows": v[1]} for d, v in sorted(days.items())]
        out["positive_days"] = sum(1 for v in days.values() if v[0] > 0)
    return out


def verdict(row: dict) -> tuple[str, str]:
    """Apply VERDICT_RULES to a scoreboard row. Returns (label, reason)."""
    if not row.get("fills"):
        return V_NO_FILLS, "nothing has settled yet"
    why = []
    if row["windows"] < MIN_WINDOWS:
        why.append(f"{row['windows']} windows < {MIN_WINDOWS}")
    if row["fills"] < MIN_FILLS:
        why.append(f"{row['fills']} fills < {MIN_FILLS}")
    if min(row["win_windows"], row["loss_windows"]) < MIN_TAIL_WINDOWS:
        why.append(f"only {row['win_windows']} winning / {row['loss_windows']} losing windows "
                   f"(need {MIN_TAIL_WINDOWS} of each)")
    ci, t = row.get("ci95_mean_per_window"), row.get("t_stat")
    if (ci is None or t is None) and not why:
        why.append("zero variance")
    if why:
        return V_INSUFFICIENT, "; ".join(why)
    if ci[0] > 0 and t >= T_THRESHOLD:
        return V_PROMISING, f"CI [{ci[0]:+.3f}, {ci[1]:+.3f}] per window is above 0, t={t:.2f}"
    if ci[1] < 0 and t <= -T_THRESHOLD:
        return V_NEGATIVE, f"CI [{ci[0]:+.3f}, {ci[1]:+.3f}] per window is below 0, t={t:.2f}"
    return V_NO_EVIDENCE, f"CI [{ci[0]:+.3f}, {ci[1]:+.3f}] per window includes 0, t={t:.2f}"


def _tau_label(tau: float | None) -> tuple[float, str]:
    if tau is None:
        return 1e9, "unknown"
    if tau >= TAU_EDGES[-1]:
        return float(TAU_EDGES[-1]), f">={TAU_EDGES[-1]}s"
    i = _bucket(TAU_EDGES + [math.inf], max(tau, 0.0))
    return float(TAU_EDGES[i]), f"{TAU_EDGES[i]}-{TAU_EDGES[i + 1]}s"


def _price_label(p: float) -> tuple[float, str]:
    i = _bucket(DECILE_EDGES, p)
    return float(i), _bucket_label(DECILE_EDGES, i)


BREAKDOWN_DIMS = [
    ("asset", "asset", lambda f: (0, f["asset"])),
    ("side", "side", lambda f: (0, f["side"])),
    ("tau", "time to close at decision", lambda f: _tau_label(f["tau"])),
    ("price", "entry price", lambda f: _price_label(f["price"])),
    ("hour_utc", "hour of day (UTC, fill time)", lambda f: ((h := int(f["ts"] // 3600) % 24), f"{h:02d}")),
    ("kind", "taker vs maker", lambda f: (0, f["kind"])),
]


def _breakdowns(settled: list[dict]) -> dict:
    n = len(settled)
    if n < MIN_BREAKDOWN_FILLS:
        return {"enough": False, "fills": n,
                "note": f"only {n} settled fills (need >= {MIN_BREAKDOWN_FILLS}); breakdowns would be noise and are omitted"}
    dims, n_buckets = {}, 0
    for key, title, fn in BREAKDOWN_DIMS:
        groups: dict[tuple, list[dict]] = defaultdict(list)
        for f in settled:
            groups[fn(f)].append(f)
        rows = []
        for sk in sorted(groups, key=lambda k: (k[0], str(k[1]))):
            p = _perf(groups[sk], boot=False)
            rows.append({"bucket": sk[1],
                         **{k: p[k] for k in ("fills", "contracts", "staked", "net_pnl", "roi", "win_rate",
                                              "breakeven_win_rate", "avg_price", "windows", "mean_per_window",
                                              "se_per_window", "t_stat")},
                         "low_n": p["fills"] < MIN_BUCKET_FILLS or p["windows"] < MIN_BUCKET_WINDOWS})
        n_buckets += len(rows)
        dims[key] = {"title": title, "rows": rows}
    return {"enough": True, "fills": n, "dims": dims, "n_buckets": n_buckets,
            "note": f"{n_buckets} buckets examined for this strategy version: by chance alone about "
                    f"{n_buckets * 0.05:.1f} of them will show |t| > 2. Buckets with fewer than {MIN_BUCKET_FILLS} fills "
                    f"or {MIN_BUCKET_WINDOWS} windows are low-n and are not tabulated."}


class _Calib:
    """Accumulates (forecast p, outcome y) pairs, optionally with a benchmark forecast `bench`."""

    def __init__(self, edges: list[float]):
        self.edges = edges
        nb = len(edges) - 1
        self.n = 0
        self.sp = self.sy = self.brier = self.ll = 0.0
        self.b_n = [0] * nb
        self.b_sp = [0.0] * nb
        self.b_sy = [0.0] * nb
        self.b_var = [0.0] * nb                                # sum p(1-p): outcome variance if p were exactly right
        self.b_sbench = [0.0] * nb
        self.b_nbench = [0] * nb
        self.b_w: list[dict] = [dict() for _ in range(nb)]     # window -> [sum(y - p), n]
        self.nm = 0
        self.m_brier_model = self.m_brier_bench = self.m_ll_model = self.m_ll_bench = 0.0
        self.diff_w: dict[float, list[float]] = {}             # window -> [sum(bench_sq - model_sq), n]
        self.windows: set[float] = set()
        self.markets: set[str] = set()

    @staticmethod
    def _ll(p: float, y: int) -> float:
        p = min(max(p, PROB_EPS), 1.0 - PROB_EPS)
        return -math.log(p if y else 1.0 - p)

    def add(self, p: float, y: int, window: float, ticker: str, bench: float | None = None) -> int:
        self.n += 1
        self.sp += p
        self.sy += y
        sq = (p - y) ** 2
        ll = self._ll(p, y)
        self.brier += sq
        self.ll += ll
        i = _bucket(self.edges, p)
        self.b_n[i] += 1
        self.b_sp[i] += p
        self.b_sy[i] += y
        self.b_var[i] += p * (1.0 - p)
        cell = self.b_w[i].setdefault(window, [0.0, 0])
        cell[0] += y - p
        cell[1] += 1
        self.windows.add(window)
        self.markets.add(ticker)
        if bench is not None:
            self.nm += 1
            bsq = (bench - y) ** 2
            self.m_brier_model += sq
            self.m_brier_bench += bsq
            self.m_ll_model += ll
            self.m_ll_bench += self._ll(bench, y)
            self.b_sbench[i] += bench
            self.b_nbench[i] += 1
            d = self.diff_w.setdefault(window, [0.0, 0])
            d[0] += bsq - sq
            d[1] += 1
        return i

    def buckets(self) -> list[dict]:
        rows = []
        for i, n in enumerate(self.b_n):
            if not n:
                continue
            mp, fr = self.b_sp[i] / n, self.b_sy[i] / n
            cm = clustered_mean(self.b_w[i].values())
            # The empirical SE collapses when a bucket has seen only one outcome (e.g. 40 favourites, all
            # won), which would turn a small gap into a huge z. Never go below the SE the forecast implies.
            se_null = math.sqrt(self.b_var[i]) / n
            se = max(cm["se"] or 0.0, se_null)
            rows.append({"index": i, "label": _bucket_label(self.edges, i), "n": n, "windows": len(self.b_w[i]),
                         "mean_p": mp, "freq": fr, "se_binom": math.sqrt(max(fr * (1 - fr), 0.0) / n),
                         "gap": fr - mp, "gap_se_clustered": cm["se"], "gap_se_if_calibrated": se_null,
                         "gap_se": se, "gap_z": ((fr - mp) / se) if se > 0 else None,
                         "mean_bench": _div(self.b_sbench[i], self.b_nbench[i])})
        return rows

    def result(self) -> dict:
        n, nm = self.n, self.nm
        out = {"n": n, "windows": len(self.windows), "markets": len(self.markets),
               "mean_p": _div(self.sp, n), "freq": _div(self.sy, n),
               "brier": _div(self.brier, n), "log_loss": _div(self.ll, n), "buckets": self.buckets(),
               "n_with_mid": nm}
        if nm:
            cm = clustered_mean(self.diff_w.values())
            bm, bk = self.m_brier_model / nm, self.m_brier_bench / nm
            out.update({"brier_model_same_decisions": bm, "brier_market": bk,
                        "log_loss_model_same_decisions": self.m_ll_model / nm, "log_loss_market": self.m_ll_bench / nm,
                        "brier_market_minus_model": cm["mean"], "brier_diff_se_clustered": cm["se"],
                        "brier_diff_t": cm["t"], "brier_skill_vs_market": (1.0 - bm / bk) if bk > 0 else None,
                        "windows_with_mid": cm["clusters"]})
            t = cm["t"]
            if nm < MIN_CALIB_DECISIONS or cm["clusters"] < MIN_WINDOWS or t is None:
                out["assessment"] = (f"insufficient data ({nm} decisions over {cm['clusters']} windows; "
                                     f"need {MIN_CALIB_DECISIONS} and {MIN_WINDOWS})")
            elif t >= T_THRESHOLD:
                out["assessment"] = f"model beats the market mid (clustered t={t:.2f})"
            elif t <= -T_THRESHOLD:
                out["assessment"] = f"model is WORSE than the market mid (clustered t={t:.2f})"
            else:
                out["assessment"] = f"no evidence the model beats the market mid (clustered t={t:.2f})"
        else:
            out["assessment"] = "no decisions carry a market mid - cannot compare with the market"
        return out


def _trading(store: Store, tables: set[str], markets: dict[str, dict], run: str, since, until, now,
             alerts: list[str], missing: list[str]) -> tuple[dict, list[dict], dict, dict]:
    """Scoreboard, breakdowns and model calibration share one pass over orders and one over fills.

    Returns (scoreboard, breakdowns, model_calibration, internals) where internals holds the
    per-window P&L series used by --compare.
    """
    need = {"orders", "fills", "markets"} - tables
    if need:
        err = {"error": "missing table(s): " + ", ".join(sorted(need))}
        return err, [], err, {}

    integrity = {k: 0 for k in ("fills_without_market", "fills_without_order", "settled_fills_missing_pnl",
                                "pnl_mismatch", "fill_result_differs_from_market",
                                "unsettled_fills_in_settled_markets", "orders_without_market")}
    integrity["pnl_mismatch_abs_dollars"] = 0.0

    # ---- orders: status counts + model calibration ------------------------------------------
    statuses = ("pending", "resting", "filled", "partial", "missed", "cancelled")
    ostats: dict[tuple, dict] = defaultdict(lambda: {"orders": 0, "qty": 0.0, "filled_qty": 0.0, "other": 0,
                                                     "first_ts": None, "last_ts": None, **{s: 0 for s in statuses}})
    calib_all = _Calib(DECILE_EDGES)
    calib_by: dict[tuple, _Calib] = {}
    cal_counts = {"orders_in_settled_markets": 0, "with_model_p": 0, "without_model_p": 0, "with_mid": 0}
    n_orders = 0
    sql = ("SELECT o.ts, o.strategy, o.version, o.ticker, o.side, o.qty, o.status, o.filled_qty, o.meta, "
           "m.close_ts AS close_ts, m.result AS m_result "
           "FROM orders o LEFT JOIN markets m ON m.ticker = o.ticker WHERE o.run = ?")
    for r in store.execute(sql, (run,)):
        close = _window_key(r["close_ts"], r["ts"])
        if not _in_range(close, since, until):
            continue
        n_orders += 1
        if r["close_ts"] is None:
            integrity["orders_without_market"] += 1
        key = (r["strategy"], r["version"])
        s = ostats[key]
        s["orders"] += 1
        s["qty"] += r["qty"] or 0.0
        s["filled_qty"] += r["filled_qty"] or 0.0
        s[r["status"] if r["status"] in statuses else "other"] += 1
        s["first_ts"] = r["ts"] if s["first_ts"] is None else min(s["first_ts"], r["ts"])
        s["last_ts"] = r["ts"] if s["last_ts"] is None else max(s["last_ts"], r["ts"])
        if r["m_result"] not in ("yes", "no"):
            continue
        cal_counts["orders_in_settled_markets"] += 1
        meta = _meta(r["meta"])
        p_side = _num(meta.get("p_side"))
        if p_side is None:
            p_yes = _num(meta.get("p"))
            if p_yes is not None:
                p_side = p_yes if r["side"] == "yes" else 1.0 - p_yes
        if p_side is None or not 0.0 <= p_side <= 1.0:
            cal_counts["without_model_p"] += 1
            continue
        cal_counts["with_model_p"] += 1
        mid = _num(meta.get("mid"))
        bench = None
        if mid is not None and 0.0 <= mid <= 1.0:
            bench = mid if r["side"] == "yes" else 1.0 - mid
            cal_counts["with_mid"] += 1
        y = 1 if r["side"] == r["m_result"] else 0
        calib_all.add(p_side, y, close, r["ticker"], bench)
        if key not in calib_by:
            calib_by[key] = _Calib(DECILE_EDGES)
        calib_by[key].add(p_side, y, close, r["ticker"], bench)

    # ---- fills ---------------------------------------------------------------------------------
    fills = _load_fills(store, run, since, until, integrity)
    by_group: dict[tuple, list[dict]] = defaultdict(list)
    for f in fills:
        by_group[(f["strategy"], f["version"])].append(f)

    if n_orders == 0 and not fills:
        runs = [f"{r[0]} ({r[1]} orders)" for r in store.query("SELECT run, count(*) FROM orders GROUP BY run")]
        missing.append(f"orders/fills: nothing for run '{run}' in the selected window"
                       + (f"; runs present in the DB: {', '.join(runs)}" if runs else "; the orders table is empty"))
    elif not any(f["settled"] for f in fills):
        missing.append(f"fills: run '{run}' has {len(fills)} fill(s) but none has settled yet - no P&L to report")

    settled_windows = {round(m["close_ts"]) for m in markets.values() if m["in_range"] and m["result"] is not None}
    rows, unsettled, breakdowns, internals = [], [], [], {}
    for key in sorted(set(ostats) | set(by_group)):
        fs = by_group.get(key, [])
        settled = [f for f in fs if f["settled"]]
        open_f = [f for f in fs if not f["settled"]]
        o = ostats.get(key) or ostats.default_factory()
        terminal = o["filled"] + o["partial"] + o["missed"] + o["cancelled"]
        row = {"strategy": key[0], "version": key[1],
               "orders": o["orders"], "orders_by_status": {s: o[s] for s in statuses} | {"other": o["other"]},
               "orders_open": o["pending"] + o["resting"], "orders_terminal": terminal,
               "fill_rate": _div(o["filled"] + o["partial"], terminal), "missed_rate": _div(o["missed"], terminal),
               "cancelled_rate": _div(o["cancelled"], terminal), "qty_fill_ratio": _div(o["filled_qty"], o["qty"]),
               "first_order_iso": _iso(o["first_ts"]), "last_order_iso": _iso(o["last_ts"])}
        row.update(_perf(settled, boot=True))
        row["settled_windows_in_report"] = len(settled_windows)
        row["participation"] = _div(row["windows"], len(settled_windows))
        row["unsettled_fills"] = len(open_f)
        row["verdict"], row["verdict_reason"] = verdict(row)
        rows.append(row)
        by_w: dict[float, float] = defaultdict(float)
        for f in settled:
            by_w[f["close_ts"]] += f["pnl"]
        internals[key] = dict(by_w)
        if open_f:
            staked = sum(f["price"] * f["qty"] for f in open_f)
            fees = sum(f["fee"] for f in open_f)
            contracts = sum(f["qty"] for f in open_f)
            past = [f for f in open_f if f["close_ts"] <= now]
            unsettled.append({"strategy": key[0], "version": key[1], "fills": len(open_f),
                              "markets": len({f["ticker"] for f in open_f}), "contracts": contracts,
                              "staked": staked, "fees": fees, "max_loss": staked + fees,
                              "max_gain": contracts - staked - fees,
                              "fills_past_close": len(past),
                              "oldest_close_iso": _iso(min(f["close_ts"] for f in open_f)),
                              "oldest_minutes_past_close": max(((now - f["close_ts"]) / 60.0 for f in past), default=None)})
        if settled:
            breakdowns.append({"strategy": key[0], "version": key[1], **_breakdowns(settled)})

    k = sum(1 for r in rows if r["fills"] > 0)
    for r in rows:
        r["bonferroni_threshold"] = (ALPHA / k) if k else None
        r["survives_bonferroni"] = bool(k and r["p_value"] is not None and r["verdict"] in (V_PROMISING, V_NEGATIVE)
                                        and r["p_value"] < ALPHA / k)
    for name, n in integrity.items():
        if n and name != "pnl_mismatch_abs_dollars":
            alerts.append(f"integrity: {name.replace('_', ' ')} = {n}")
    overdue = sum(u["fills_past_close"] for u in unsettled
                  if u["oldest_minutes_past_close"] is not None and u["oldest_minutes_past_close"] * 60 > SETTLE_GRACE)
    if overdue:
        alerts.append(f"{overdue} fill(s) are still unsettled although their market closed (see unsettled exposure)")

    scoreboard = {"rules": VERDICT_RULES, "rows": rows, "unsettled": unsettled, "integrity": integrity,
                  "versions_compared": k, "expected_false_positives": k * ALPHA / 2,
                  "bonferroni_threshold": (ALPHA / k) if k else None,
                  "settled_windows_in_report": len(settled_windows),
                  "definitions": {
                      "fill_rate": "(filled + partial) / orders in a terminal state (filled, partial, missed, cancelled)",
                      "missed_rate": "missed / orders in a terminal state",
                      "staked": "sum(price * qty) of settled fills, excluding fees",
                      "gross_pnl": "payout - staked", "net_pnl": "gross - fees (sum of fills.pnl)",
                      "roi": "net_pnl / staked",
                      "win_rate": "fraction of settled fills on the winning side",
                      "breakeven_win_rate": "(staked + fees) / contracts: contract-weighted win rate needed for net P&L = 0",
                      "edge": "claimed = qty-weighted orders.meta.edge of settled fills; realized = net P&L per contract "
                              "on the same fills; t tests realized - claimed = 0, clustered by window",
                      "max_drawdown": "largest peak-to-trough fall of cumulative net P&L, stepping one window at a time",
                      "participation": "windows with a settled fill / settled windows in the report window"}}

    model_cal = {"counts": cal_counts, "log_loss_clip": PROB_EPS, "min_decisions": MIN_CALIB_DECISIONS,
                 "note": "One row per order (decision), filled or not, in settled markets. p = model probability that "
                         "the order's side wins; the benchmark is the YES mid at the same decision, flipped for NO "
                         "orders. SELECTION EFFECT: these are only the moments a strategy chose to trade, i.e. where "
                         "model and market disagreed, so neither is being scored on a random sample. Positive "
                         "'market - model' Brier difference means the model is better; its t-stat is clustered by window. "
                         "Reliability z = (freq - p) / SE with SE the larger of the window-clustered empirical SE and "
                         "the binomial SE implied by the forecasts.",
                 "overall": calib_all.result(),
                 "by_strategy": [{"strategy": s, "version": v, **c.result()} for (s, v), c in sorted(calib_by.items())]}
    if cal_counts["orders_in_settled_markets"] and not cal_counts["with_model_p"]:
        missing.append("model calibration: no order in a settled market carries `p_side` or `p` in orders.meta")
    return scoreboard, breakdowns, model_cal, internals


# =============================================================================================
# 5. market calibration (independent of our strategies)
# =============================================================================================
_NEAR_SQL = ("SELECT ts, yes_bids, no_bids FROM (SELECT ts, yes_bids, no_bids FROM ticks NOT INDEXED "
             "WHERE ticker = ? AND ts <= ? ORDER BY ts DESC LIMIT 1) UNION ALL "
             "SELECT ts, yes_bids, no_bids FROM (SELECT ts, yes_bids, no_bids FROM ticks NOT INDEXED "
             "WHERE ticker = ? AND ts > ? ORDER BY ts ASC LIMIT 1)")


def _best_level(levels_json: str) -> tuple[float, float] | None:
    try:
        levels = json.loads(levels_json)
    except (ValueError, TypeError):
        return None
    best = None
    for lv in levels or ():
        try:
            p, s = float(lv[0]), float(lv[1])
        except (TypeError, ValueError, IndexError):
            continue
        if s > 0 and (best is None or p > best[0]):
            best = (p, s)
    return best


def _market_calibration(store: Store, tables: set[str], markets: dict[str, dict], interval: float,
                        missing: list[str]) -> dict:
    settled = sorted((m for m in markets.values() if m["in_range"] and m["result"] in ("yes", "no")),
                     key=lambda m: m["close_ts"])
    out: dict[str, Any] = {"settled_markets": len(settled), "taus": [], "base_rates": {}, "sampled_markets": 0,
                           "note": "For each settled market, the tick nearest to close_ts - tau (primary-key lookup). "
                                   "gap = YES frequency - mean mid; z = gap / SE, where SE is the larger of the window-clustered "
                                   "empirical SE and the binomial SE implied by the mids themselves (so a bucket that has "
                                   "seen only one outcome does not get a spuriously huge z). "
                                   "'needed' = half the average spread + taker fee at that price: a bias smaller than "
                                   "this cannot be harvested by a taker."}
    if not settled:
        return out

    # ---- base rates, lag-1 autocorrelation, cross-asset correlation ---------------------------
    by_asset: dict[str, list[tuple[float, int]]] = defaultdict(list)
    for m in settled:
        by_asset[m["asset"]].append((round(m["close_ts"]), 1 if m["result"] == "yes" else 0))
    for a, seq in sorted(by_asset.items()):
        ys = [y for _, y in seq]
        n = len(ys)
        fr = sum(ys) / n
        pairs = [(seq[i][1], seq[i + 1][1]) for i in range(n - 1) if 0 < seq[i + 1][0] - seq[i][0] <= WINDOW_SECONDS + 1]
        prev_yes = [b for a_, b in pairs if a_ == 1]
        prev_no = [b for a_, b in pairs if a_ == 0]
        out["base_rates"][a] = {
            "n": n, "yes_frac": fr, "se": math.sqrt(fr * (1 - fr) / n), "z_vs_half": (fr - 0.5) / math.sqrt(0.25 / n),
            "lag1_autocorr": pearson([p[0] for p in pairs], [p[1] for p in pairs]), "lag1_pairs": len(pairs),
            "lag1_se": (1.0 / math.sqrt(len(pairs))) if pairs else None,
            "p_yes_after_yes": _div(sum(prev_yes), len(prev_yes)), "p_yes_after_no": _div(sum(prev_no), len(prev_no))}
    names = sorted(by_asset)
    cross = []
    for i, a in enumerate(names):
        da = dict(by_asset[a])
        for b in names[i + 1:]:
            db = dict(by_asset[b])
            common = sorted(set(da) & set(db))
            cross.append({"a": a, "b": b, "n": len(common),
                          "corr": pearson([da[k] for k in common], [db[k] for k in common])})
    out["cross_asset"] = cross
    cs = [c["corr"] for c in cross if c["corr"] is not None]
    out["cross_asset_mean_corr"] = mean(cs)

    # ---- mid vs outcome at fixed times to close ------------------------------------------------
    if "ticks" not in tables:
        out["error"] = "table `ticks` does not exist"
        return out
    if _scalar(store, "SELECT 1 FROM ticks LIMIT 1") is None:
        return out          # already reported as missing by data health
    sample = settled[-MAX_CALIB_MARKETS:]
    out["sampled_markets"] = len(sample)
    if len(sample) < len(settled):
        out["sample_note"] = f"limited to the most recent {MAX_CALIB_MARKETS} of {len(settled)} settled markets"
    tol = max(5.0, 3.0 * interval)
    out["tolerance_seconds"] = tol
    nb = len(MID_EDGES) - 1
    for tau in TAUS:
        cal = _Calib(MID_EDGES)
        b_spread, b_n = [0.0] * nb, [0] * nb
        spreads, bid_sz, ask_sz, dts = [], [], [], []
        no_tick = no_mid = 0
        for m in sample:
            target = m["close_ts"] - tau
            best = None
            for row in store.execute(_NEAR_SQL, (m["ticker"], target, m["ticker"], target)):
                if row[0] <= m["close_ts"] and (best is None or abs(row[0] - target) < abs(best[0] - target)):
                    best = row
            if best is None or abs(best[0] - target) > tol:
                no_tick += 1
                continue
            yb, nbid = _best_level(best[1]), _best_level(best[2])
            if yb is None or nbid is None:
                no_mid += 1
                continue
            ask = 1.0 - nbid[0]
            mid = (yb[0] + ask) / 2.0
            if not 0.0 <= mid <= 1.0:
                no_mid += 1
                continue
            y = 1 if m["result"] == "yes" else 0
            i = cal.add(mid, y, round(m["close_ts"]), m["ticker"])
            b_spread[i] += ask - yb[0]
            b_n[i] += 1
            spreads.append(ask - yb[0])
            bid_sz.append(yb[1])
            ask_sz.append(nbid[1])
            dts.append(abs(best[0] - target))
        res = cal.result()
        buckets = []
        for b in res["buckets"]:
            i = b["index"]
            sp = b_spread[i] / b_n[i]
            mp = b["mean_p"]
            buckets.append({"label": b["label"], "n": b["n"], "windows": b["windows"], "mean_mid": mp,
                            "yes_freq": b["freq"], "se_binom": b["se_binom"], "gap": b["gap"],
                            "gap_se": b["gap_se"], "gap_z": b["gap_z"], "avg_spread": sp,
                            "needed_gap": sp / 2.0 + TAKER_FEE_RATE * mp * (1.0 - mp)})
        out["taus"].append({"tau": tau, "markets": len(sample), "n": res["n"], "missing_tick": no_tick,
                            "no_two_sided_book": no_mid, "windows": res["windows"],
                            "avg_abs_dt": mean(dts), "avg_spread": mean(spreads), "median_spread": median(spreads),
                            "avg_yes_bid_size": mean(bid_sz), "avg_yes_ask_size": mean(ask_sz),
                            "brier": res["brier"], "log_loss": res["log_loss"], "buckets": buckets})
    if all(t["n"] == 0 for t in out["taus"]):
        missing.append("market calibration: no settled market has a tick with a two-sided book near the sampled times to close")
    return out


# =============================================================================================
# 6. version history
# =============================================================================================
def _param_diff(old: Any, new: Any) -> dict | None:
    if not isinstance(old, dict) or not isinstance(new, dict):
        return None
    return {"changed": {k: [old[k], new[k]] for k in sorted(old.keys() & new.keys()) if old[k] != new[k]},
            "added": {k: new[k] for k in sorted(new.keys() - old.keys())},
            "removed": {k: old[k] for k in sorted(old.keys() - new.keys())}}


def _versions(store: Store, tables: set[str], scoreboard: dict, alerts: list[str], missing: list[str]) -> dict:
    if "strategy_versions" not in tables:
        return {"error": "table `strategy_versions` does not exist", "rows": []}
    by_key = {(r["strategy"], r["version"]): r for r in scoreboard.get("rows", [])}
    rows, prev = [], {}
    for r in store.query("SELECT strategy, version, kind, params, first_ts FROM strategy_versions "
                         "ORDER BY strategy, first_ts, version"):
        try:
            params = json.loads(r["params"])
        except (ValueError, TypeError):
            params = r["params"]
        sb = by_key.get((r["strategy"], r["version"]), {})
        rows.append({"strategy": r["strategy"], "version": r["version"], "kind": r["kind"], "params": params,
                     "first_ts": r["first_ts"], "first_iso": _iso(r["first_ts"]),
                     "diff_vs_previous": _param_diff(prev.get(r["strategy"]), params) if r["strategy"] in prev else None,
                     "orders_in_run": sb.get("orders", 0), "settled_fills_in_run": sb.get("fills", 0),
                     "net_pnl_in_run": sb.get("net_pnl") if sb.get("fills") else None,
                     "verdict_in_run": sb.get("verdict")})
        prev[r["strategy"]] = params
    known = {(r["strategy"], r["version"]) for r in rows}
    unregistered = sorted(k for k in by_key if k not in known)
    if unregistered:
        alerts.append("strategy version(s) with orders but no strategy_versions row: "
                      + ", ".join(f"{s} v{v}" for s, v in unregistered))
    if not rows:
        missing.append("strategy_versions: empty - parameters behind the results are not recorded")
    return {"rows": rows, "unregistered": [list(k) for k in unregistered]}


# =============================================================================================
# report assembly
# =============================================================================================
def _caveats(scoreboard: dict, market_cal: dict) -> list[str]:
    k = scoreboard.get("versions_compared", 0) or 0
    nb = sum(b.get("n_buckets", 0) for b in scoreboard.get("_breakdowns", []))
    if k:
        mc = (f"MULTIPLE COMPARISONS: {k} strategy version(s) are compared here. If none had any edge, about "
              f"{k * ALPHA / 2:.2f} would still be labelled 'promising' by chance (2.5% each), and the best of {k} "
              f"always looks better than it is. Require two-sided p < {ALPHA / k:.4f} (Bonferroni) before believing "
              f"one, and prefer confirmation on windows collected AFTER the idea was formed. ")
    else:
        mc = "MULTIPLE COMPARISONS: no strategy version has settled fills yet, so nothing is being compared. "
    mc += (f"The breakdown tables add {nb} more sub-group comparisons; picking the best bucket and re-tuning "
           f"to it is the textbook way to overfit. Every new version or parameter tried raises the bar further.")
    out = list(CAVEATS_FIXED)
    cc = market_cal.get("cross_asset_mean_corr") if isinstance(market_cal, dict) else None
    if cc is not None:
        out[1] += f" Measured mean pairwise correlation of same-window outcomes in this report: {cc:+.2f}."
    out.insert(2, mc)
    return out


def build_report(store: Store, run: str = "live", since: float | None = None, until: float | None = None, *,
                 now: float | None = None, tick_interval: float | None = None) -> dict:
    """Build the full report as a JSON-serialisable dict.

    since/until are epoch seconds (None = unbounded). `now` and `tick_interval` exist for tests
    and replays; they default to the wall clock and config.toml.
    """
    now = time.time() if now is None else float(now)
    interval = tick_interval if tick_interval and tick_interval > 0 else load_tick_interval()
    alerts: list[str] = []
    missing: list[str] = []
    tables = _tables(store)
    expected = {"markets", "ticks", "orders", "fills", "strategy_versions", "heartbeats"}
    if expected - tables:
        missing.append("database is missing table(s): " + ", ".join(sorted(expected - tables))
                       + " - was it created by kalshi_bot.store.Store?")
    try:
        markets = _load_markets(store, since, until) if "markets" in tables else {}
    except sqlite3.Error as e:
        markets = {}
        alerts.append(f"could not read markets: {e}")

    health = _data_health(store, tables, markets, since, until, now, interval, alerts, missing)
    try:
        scoreboard, breakdowns, model_cal, _ = _trading(store, tables, markets, run, since, until, now, alerts, missing)
    except sqlite3.Error as e:
        scoreboard = {"error": f"{type(e).__name__}: {e}", "rows": [], "unsettled": []}
        breakdowns, model_cal = [], {"error": str(e)}
        alerts.append(f"scoreboard failed: {e}")
    try:
        market_cal = _market_calibration(store, tables, markets, interval, missing)
    except sqlite3.Error as e:
        market_cal = {"error": f"{type(e).__name__}: {e}", "taus": [], "base_rates": {}}
        alerts.append(f"market calibration failed: {e}")
    try:
        versions = _versions(store, tables, scoreboard, alerts, missing)
    except sqlite3.Error as e:
        versions = {"error": f"{type(e).__name__}: {e}", "rows": []}

    report = {
        "meta": {"report_version": REPORT_VERSION, "generated_ts": now, "generated_iso": _iso(now), "run": run,
                 "since": since, "until": until, "since_iso": _iso(since), "until_iso": _iso(until),
                 "db_path": str(store.path), "tick_interval": interval, "window_seconds": WINDOW_SECONDS,
                 "selection": "trading statistics: markets with close_ts in [since, until); "
                              "tick statistics: ticks with ts in [since, until)"},
        "alerts": alerts, "missing": missing,
        "data_health": health, "scoreboard": scoreboard, "breakdowns": breakdowns,
        "model_calibration": model_cal, "market_calibration": market_cal, "versions": versions,
        "caveats": _caveats({**scoreboard, "_breakdowns": breakdowns}, market_cal),
    }
    return _clean(report)


def missing_db_report(db_path: str | Path, run: str, since, until, now: float, problem: str) -> dict:
    """A report that says the database could not be read (so the review job is not left with a stale file)."""
    msg = f"database {db_path}: {problem}"
    return _clean({
        "meta": {"report_version": REPORT_VERSION, "generated_ts": now, "generated_iso": _iso(now), "run": run,
                 "since": since, "until": until, "since_iso": _iso(since), "until_iso": _iso(until),
                 "db_path": str(db_path), "tick_interval": None, "window_seconds": WINDOW_SECONDS, "selection": ""},
        "alerts": [msg], "missing": [msg + " - nothing could be evaluated"],
        "data_health": {"error": msg}, "scoreboard": {"error": msg, "rows": [], "unsettled": []}, "breakdowns": [],
        "model_calibration": {"error": msg}, "market_calibration": {"error": msg, "taus": [], "base_rates": {}},
        "versions": {"error": msg, "rows": []}, "caveats": _caveats({}, {})})


# =============================================================================================
# --compare
# =============================================================================================
_COMPARE_KEYS = ("orders", "fill_rate", "fills", "contracts", "staked", "fees", "net_pnl", "roi", "win_rate",
                 "avg_price", "windows", "mean_per_window", "se_per_window", "t_stat", "ci95_total",
                 "max_drawdown", "verdict")


def build_compare(store: Store, run_a: str, run_b: str, since: float | None = None, until: float | None = None, *,
                  now: float | None = None) -> dict:
    """Scoreboards of two runs over the same time span, plus a paired per-window difference.

    Without since/until the span is the overlap of the two runs' order timestamps.
    """
    now = time.time() if now is None else float(now)
    tables = _tables(store)
    notes: list[str] = []
    spans = {}
    if "orders" in tables:
        for run in (run_a, run_b):
            lo = _scalar(store, "SELECT min(ts) FROM orders WHERE run = ?", (run,))
            hi = _scalar(store, "SELECT max(ts) FROM orders WHERE run = ?", (run,))
            spans[run] = [lo, hi]
            if lo is None:
                notes.append(f"run '{run}' has no orders")
    if since is None and until is None and len(spans) == 2 and all(v[0] is not None for v in spans.values()):
        since = max(v[0] for v in spans.values())
        until = min(v[1] for v in spans.values()) + WINDOW_SECONDS + 1.0
        if until <= since:
            notes.append("the two runs do not overlap in time - nothing comparable")
        else:
            notes.append("span = overlap of the two runs' order timestamps (pass --since/--until to override)")
    markets = _load_markets(store, since, until) if "markets" in tables else {}
    boards, series = {}, {}
    for run in (run_a, run_b):
        sb, _, _, internals = _trading(store, tables, markets, run, since, until, now, [], [])
        boards[run], series[run] = sb, internals
    rows = []
    idx = {run: {(r["strategy"], r["version"]): r for r in boards[run].get("rows", [])} for run in (run_a, run_b)}
    for key in sorted(set(idx[run_a]) | set(idx[run_b])):
        a, b = idx[run_a].get(key), idx[run_b].get(key)
        wa, wb = series[run_a].get(key, {}), series[run_b].get(key, {})
        common = sorted(set(wa) | set(wb))
        diffs = [wa.get(k, 0.0) - wb.get(k, 0.0) for k in common]
        st = one_sample(diffs)
        rows.append({"strategy": key[0], "version": key[1],
                     "a": {k: a.get(k) for k in _COMPARE_KEYS} if a else None,
                     "b": {k: b.get(k) for k in _COMPARE_KEYS} if b else None,
                     "paired": {"windows_union": len(common), "windows_both": len(set(wa) & set(wb)),
                                "net_pnl_a_minus_b": sum(diffs), "mean_diff_per_window": st["mean"],
                                "se": st["se"], "t": st["t"], "p": st["p"]}})
    return _clean({"meta": {"generated_ts": now, "generated_iso": _iso(now), "run_a": run_a, "run_b": run_b,
                            "since": since, "until": until, "since_iso": _iso(since), "until_iso": _iso(until),
                            "db_path": str(store.path), "run_spans": {r: [_iso(x) for x in v] for r, v in spans.items()}},
                   "notes": notes, "rows": rows, "rules": VERDICT_RULES,
                   "errors": {run: boards[run]["error"] for run in boards if "error" in boards[run]}})


# =============================================================================================
# CLI
# =============================================================================================

def write_report(report: dict, out_dir: str | Path) -> list[Path]:
    """Write latest.{md,json} and report-YYYYMMDD-HHMM.{md,json} atomically. Returns the paths."""
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    stamp = datetime.fromtimestamp(report["meta"]["generated_ts"], tz=timezone.utc).strftime("%Y%m%d-%H%M")
    md = render_markdown(report)
    js = json.dumps(report, indent=1, allow_nan=False)
    paths = []
    for name, text in ((f"report-{stamp}.md", md), (f"report-{stamp}.json", js), ("latest.md", md), ("latest.json", js)):
        path = out / name
        tmp = out / (name + ".tmp")
        tmp.write_text(text, encoding="utf-8")
        os.replace(tmp, path)
        paths.append(path)
    return paths


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m kalshi_bot.report", description=__doc__.split("\n\n")[0])
    ap.add_argument("--db", default=str(DEFAULT_DB), help="SQLite database (opened read-only)")
    ap.add_argument("--run", default="live", help="run tag: 'live' or 'replay:<label>'")
    ap.add_argument("--since", help="ISO-8601 time, epoch seconds, or an age such as 24 (hours), 90m, 7d")
    ap.add_argument("--until", help="same formats as --since (default: now)")
    ap.add_argument("--out", default=None, help="output directory (default: <project>/reports)")
    ap.add_argument("--stdout", action="store_true",
                    help="print the markdown; files are then written only if --out is also given")
    ap.add_argument("--compare", nargs=2, metavar=("RUN_A", "RUN_B"),
                    help="print the scoreboards of two runs side by side over the same time span")
    ap.add_argument("--json", action="store_true", help="with --stdout or --compare: print JSON instead of markdown")
    ap.add_argument("--config", default=None, help="config.toml to read tick_interval from")
    ap.add_argument("--tick-interval", type=float, default=None, help="override the expected tick cadence (seconds)")
    args = ap.parse_args(argv)

    now = time.time()
    try:
        since, until = parse_time(args.since, now), parse_time(args.until, now)
    except ValueError as e:
        ap.error(f"cannot parse time: {e}")
    interval = args.tick_interval or load_tick_interval(args.config)
    run = args.compare[0] if args.compare else args.run

    store, problem = None, None
    if not Path(args.db).exists():
        problem = "file does not exist (has the bot run yet?)"
    else:
        try:
            store = Store(args.db, readonly=True)
            _tables(store)
        except sqlite3.Error as e:
            store, problem = None, f"cannot be opened read-only ({e})"

    if args.compare:
        if store is None:
            print(f"database {args.db}: {problem}", file=sys.stderr)
            return 1
        cmp_ = build_compare(store, args.compare[0], args.compare[1], since, until, now=now)
        store.close()
        print(json.dumps(cmp_, indent=1, allow_nan=False) if args.json else render_compare_markdown(cmp_))
        return 0

    if store is None:
        report = missing_db_report(args.db, run, since, until, now, problem)
    else:
        report = build_report(store, run, since, until, now=now, tick_interval=interval)
        store.close()
    if args.stdout:
        print(json.dumps(report, indent=1, allow_nan=False) if args.json else render_markdown(report))
    if not args.stdout or args.out:
        paths = write_report(report, args.out or PROJECT_ROOT / "reports")
        print("wrote " + ", ".join(str(p) for p in paths), file=sys.stderr)
    return 1 if problem else 0


if __name__ == "__main__":
    sys.exit(main())
