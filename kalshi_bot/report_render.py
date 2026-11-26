"""Markdown rendering for kalshi_bot.report. Works only from the report dict (no DB access)."""
from __future__ import annotations

import json
from typing import Any

DASH = "-"


# ---- formatting helpers ---------------------------------------------------------------------
def _f(x: Any, nd: int = 2, sign: bool = False) -> str:
    if x is None:
        return DASH
    return f"{x:+,.{nd}f}" if sign else f"{x:,.{nd}f}"


def _usd(x: Any, nd: int = 2) -> str:
    return _f(x, nd, sign=True)


def _pct(x: Any, nd: int = 1, sign: bool = False) -> str:
    if x is None:
        return DASH
    return f"{x * 100:+.{nd}f}%" if sign else f"{x * 100:.{nd}f}%"


def _int(x: Any) -> str:
    if x is None:
        return DASH
    return f"{x:,.0f}" if abs(x - round(x)) < 1e-9 else f"{x:,.2f}"


def _t(iso: str | None) -> str:
    return DASH if not iso else iso[:16].replace("T", " ") + "Z"


def _dur(s: Any) -> str:
    if s is None:
        return DASH
    s = float(s)
    if abs(s) < 120:
        return f"{s:.0f}s"
    if abs(s) < 7200:
        return f"{s / 60:.1f}min"
    if abs(s) < 172800:
        return f"{s / 3600:.1f}h"
    return f"{s / 86400:.1f}d"


def _ci(ci: Any, nd: int = 2, pct: bool = False) -> str:
    if not ci:
        return DASH
    if pct:
        return f"[{ci[0] * 100:+.1f}%, {ci[1] * 100:+.1f}%]"
    return f"[{ci[0]:+,.{nd}f}, {ci[1]:+,.{nd}f}]"


def _bytes(n: Any) -> str:
    if n is None:
        return DASH
    n = float(n)
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024
    return DASH


def _table(headers: list[str], rows: list[list[Any]]) -> list[str]:
    out = ["| " + " | ".join(headers) + " |", "|" + "|".join("---" for _ in headers) + "|"]
    for r in rows:
        out.append("| " + " | ".join(str(c).replace("|", "/") for c in r) + " |")
    return out


def _sv(r: dict) -> str:
    return f"{r['strategy']} v{r['version']}"


# ---- sections -------------------------------------------------------------------------------
def _summary(rep: dict) -> list[str]:
    sb = rep["scoreboard"]
    k = sb.get("versions_compared") or 0
    L = ["## Summary", ""]
    L.append("> **Read before acting.** Every P&L below carries a 95% confidence interval computed over "
             "15-minute windows (the four assets in a window are one correlated bet). "
             "**A CI that includes 0 means the result is indistinguishable from luck** - do not tune parameters to it. "
             + (f"{k} strategy version(s) are being compared, so about {sb.get('expected_false_positives', 0):.2f} "
                f"false 'promising' labels are expected by chance; Bonferroni threshold p < {sb['bonferroni_threshold']:.4f}."
                if k else "No strategy version has settled fills yet."))
    L.append("")
    rows = sb.get("rows") or []
    if rows:
        L.append("**Verdicts** (rules in section 2)")
        L.append("")
        L += _table(["strategy", "VERDICT", "windows", "fills", "net P&L $", "95% CI of total $", "t", "why"],
                    [[_sv(r), f"**{r['verdict']}**", r["windows"], r["fills"], _usd(r["net_pnl"]) if r["fills"] else DASH,
                      _ci(r.get("ci95_total")), _f(r["t_stat"], 2, True), r["verdict_reason"]] for r in rows])
    elif "error" in sb:
        L.append(f"**Scoreboard unavailable:** {sb['error']}")
    else:
        L.append(f"**No orders or fills for run `{rep['meta']['run']}` in this window.**")
    L.append("")
    L.append(f"**Alerts ({len(rep['alerts'])})**" if rep["alerts"] else "**Alerts:** none")
    L += [f"- {a}" for a in rep["alerts"]]
    L.append("")
    if rep["missing"]:
        L.append("**Missing data (stated plainly)**")
        L += [f"- {m}" for m in rep["missing"]]
        L.append("")
    return L


def _health(rep: dict) -> list[str]:
    h = rep["data_health"]
    L = ["## 1. Data health", ""]
    if "error" in h:
        return L + [f"Unavailable: {h['error']}", ""]
    L.append(f"- DB size: {_bytes(h.get('db_bytes'))}; configured tick cadence: {_f(h.get('tick_interval'), 2)}s per market")
    tk = h.get("ticks", {})
    if "error" in tk:
        L.append(f"- Ticks unavailable: {tk['error']}")
    elif not tk.get("n"):
        L.append("- **Ticks: none in the selected window.**")
    else:
        L.append(f"- Ticks: {tk['n']:,} from {_t(tk['first_iso'])} to {_t(tk['last_iso'])} (span {_dur(tk['span_seconds'])}); "
                 f"**last tick age: {_dur(tk['last_tick_age'])}** relative to report time")
        L.append(f"- {tk['expected_note']}")
        mw = tk.get("markets_without_ticks", {})
        L.append(f"- Tickers with ticks: {tk.get('tickers_with_ticks', 0)}; markets inside the tick span with zero ticks: "
                 f"{mw.get('n', 0)}" + (f" (e.g. {', '.join(mw['examples'][:3])})" if mw.get("examples") else "")
                 + f"; tickers with ticks but no `markets` row: {tk.get('tickers_missing_from_markets', 0)}")
        l24 = tk.get("last_24h", {})
        L += ["", "**Tick coverage per asset**", ""]
        L += _table(["asset", "ticks", "expected", "coverage (window)", "coverage (last 24h)", "gap time last 24h"],
                    [[a, f"{v['n']:,}", f"{v['expected']:,.0f}", _pct(v["coverage"]),
                      _pct(l24.get("coverage_by_asset", {}).get(a)), _dur(l24.get("gap_seconds_by_asset", {}).get(a))]
                     for a, v in tk["by_asset"].items()])
        days = tk.get("by_day", [])
        if len(days) > 1:
            assets = list(tk["by_asset"])
            L += ["", f"**Coverage per UTC day** (last {min(len(days), 14)} of {len(days)} days)", ""]
            L += _table(["day"] + assets, [[d["day"]] + [_pct(d["by_asset"].get(a, {}).get("coverage")) for a in assets]
                                           for d in days[-14:]])
        hours = l24.get("hours", [])
        if hours:
            assets = list(hours[0]["by_asset"])
            L += ["", f"**Coverage per hour, last 24h** ({_t(l24['start_iso'])} to {_t(l24['end_iso'])}; partial hours are pro-rated)", ""]
            L += _table(["hour (UTC)"] + assets,
                        [[_t(x["hour_iso"])] + [_pct(x["by_asset"][a]["coverage"], 0) for a in assets] for x in hours])
            gaps = l24.get("gaps", [])
            L += ["", f"**Gaps longer than 60s in the last 24h: {l24.get('n_gaps', len(gaps))}**"]
            if gaps:
                L.append("")
                L += _table(["asset", "from", "to", "length"],
                            [[g["asset"], g["start_iso"][11:19] + "Z " + g["start_iso"][:10],
                              "end of window (still open)" if g["open_ended"] else g["end_iso"][11:19] + "Z",
                              _dur(g["seconds"])] for g in gaps[:40]])
                if len(gaps) > 40:
                    L.append(f"... {l24.get('n_gaps', len(gaps)) - 40} more (see JSON)")
    mk = h.get("markets", {})
    L += ["", "**Markets**", ""]
    if "error" in mk:
        L.append(f"Unavailable: {mk['error']}")
    elif not mk.get("seen"):
        L.append("No markets in the selected window.")
    else:
        L.append(f"Seen {mk['seen']}, settled {mk['settled']}, not yet closed {mk['open']}, **unsettled past close "
                 f"{mk['unsettled_past_close']}** (of which overdue > {mk['overdue_grace_seconds'] / 60:.0f} min: {mk['overdue']}). "
                 f"Closes from {_t(mk['first_close_iso'])} to {_t(mk['last_close_iso'])}. "
                 f"Settlement lag: median {_dur(mk['settle_lag_median'])}, max {_dur(mk['settle_lag_max'])}.")
        L.append("")
        L += _table(["asset", "seen", "expected by span", "seen/expected", "settled", "not yet closed", "unsettled past close", "overdue"],
                    [[a, v["seen"], f"{v['expected_by_span']:.0f}", _pct(v["seen_vs_expected"]), v["settled"], v["open"],
                      v["unsettled_past_close"], v["overdue"]] for a, v in mk["by_asset"].items()])
        if mk.get("overdue_examples"):
            L.append("")
            L.append("Overdue: " + ", ".join(f"{o['ticker']} ({o['minutes_past_close']:.0f} min)" for o in mk["overdue_examples"][:8]))
    hb = h.get("heartbeats", {})
    L += ["", "**Heartbeats** (one row per minute per component)", ""]
    if "error" in hb:
        L.append(f"Unavailable: {hb['error']}")
    elif not hb.get("components"):
        L.append("No heartbeats in the selected window.")
    else:
        L += _table(["component", "rows", "failures", "failure rate", "failures 24h", "missing minutes", "last seen", "age", "last failure"],
                    [[c["component"], c["n"], c["failures"], _pct(c["failure_rate"]), c["failures_24h"], c["missing_minutes"],
                      _t(c["last_iso"]), _dur(c["last_age"]),
                      (f"{_t(c['last_failure_iso'])} {c['last_failure_detail']}".strip() if c["last_failure_iso"] else DASH)]
                     for c in hb["components"]])
    bs = h.get("basis", {})
    L += ["", "**Basis: our 60s average vs the official settlement value** (measurement error of our price feed)", ""]
    if "error" in bs:
        L.append(f"Unavailable: {bs['error']}")
    elif not bs.get("overall", {}).get("n"):
        L.append(f"No settled market has both `our_value` and `expiration_value` "
                 f"({bs.get('settled_markets', 0)} settled, {bs.get('missing_values', 0)} missing values).")
    else:
        rows = list(bs["by_asset"].items()) + [("ALL", bs["overall"])]
        L += _table(["asset", "n", "median bps", "MAD bps", "mean bps", "std bps", "max |bps|", "result disagreements"],
                    [[a, v["n"], _f(v["median_bps"], 2, True), _f(v["mad_bps"]), _f(v["mean_bps"], 2, True), _f(v["std_bps"]),
                      _f(v["max_abs_bps"]), f"{v['result_disagreements']}/{v['n_with_strike']} ({_pct(v['disagreement_rate'])})"]
                     for a, v in rows])
        L.append("")
        L.append(f"{bs['note']} Settled markets missing values: {bs['missing_values']} of {bs['settled_markets']}.")
    L.append("")
    return L


def _scoreboard(rep: dict) -> list[str]:
    sb = rep["scoreboard"]
    L = ["## 2. Strategy scoreboard (settled fills only)", ""]
    if "error" in sb:
        return L + [f"Unavailable: {sb['error']}", ""]
    L.append("**Verdict rules**")
    L += [f"- {r}" for r in sb.get("rules", [])]
    L.append("")
    rows = sb.get("rows") or []
    if not rows:
        return L + [f"No orders or fills for run `{rep['meta']['run']}` in this window.", ""]
    L.append(f"**2a. Is there an edge? P&L per 15-minute window with uncertainty** "
             f"({sb.get('settled_windows_in_report', 0)} settled windows in the report window)")
    L.append("")
    L += _table(["strategy", "VERDICT", "windows (won/lost)", "mean $/window ± SE", "t", "p (2-sided)",
                 "95% CI mean $/window", "95% CI total $", "95% CI ROI", "Bonf."],
                [[_sv(r), f"**{r['verdict']}**", f"{r['windows']} ({r['win_windows']}/{r['loss_windows']})",
                  f"{_usd(r['mean_per_window'], 3)} ± {_f(r['se_per_window'], 3)}", _f(r["t_stat"], 2, True),
                  _f(r["p_value"], 4), _ci(r.get("ci95_mean_per_window"), 3), _ci(r.get("ci95_total")),
                  _ci(r.get("ci95_roi"), pct=True),
                  ("yes" if r["survives_bonferroni"] else "no") if r["p_value"] is not None else DASH] for r in rows])
    L += ["", "**2b. Activity and P&L**", ""]
    L += _table(["strategy", "orders", "fill rate", "missed rate", "open orders", "fills", "contracts", "staked $",
                 "fees $", "gross P&L $", "net P&L $", "ROI on stake"],
                [[_sv(r), r["orders"], _pct(r["fill_rate"]), _pct(r["missed_rate"]), r["orders_open"], r["fills"],
                  _int(r["contracts"]), _f(r["staked"]), _f(r["fees"]), _usd(r["gross_pnl"]) if r["fills"] else DASH,
                  _usd(r["net_pnl"]) if r["fills"] else DASH, _pct(r["roi"], 2, True)] for r in rows])
    L += ["", "**2c. Quality: does the claimed edge materialise?** (edge and P&L in $ per contract, after fees)", ""]
    q = []
    for r in rows:
        e = r.get("edge") or {}
        q.append([_sv(r), _pct(r["win_rate"]), _pct(r["breakeven_win_rate"]), _f(r["avg_price"], 3),
                  _f(e.get("claimed_per_contract"), 4, True), _f(e.get("realized_per_contract"), 4, True),
                  f"{_f(e.get('realized_minus_claimed'), 4, True)} (t={_f(e.get('t'), 2, True)}, n={e.get('fills_with_edge', 0)})",
                  _f(r["max_drawdown"]), _pct(r["participation"]),
                  f"{r.get('positive_days', 0)}/{len(r.get('by_day', []))}"])
    L += _table(["strategy", "win rate", "breakeven win rate", "avg entry price", "claimed edge", "realized P&L",
                 "realized - claimed", "max drawdown $", "participation", "positive days"], q)
    L.append("")
    L.append("A strongly negative 'realized - claimed' t means the model systematically overstates its edge. "
             "Win rate is per fill; breakeven is contract-weighted and includes fees.")
    daily = [r for r in rows if len(r.get("by_day", [])) > 1]
    if daily:
        L += ["", "**Net P&L per UTC day** (is the result one lucky day?)", ""]
        for r in daily:
            L.append(f"- {_sv(r)}: " + " / ".join(f"{d['day'][5:]} {_usd(d['net_pnl'])} ({d['windows']}w)" for d in r["by_day"][-14:]))
    L += ["", "**Unsettled exposure** (not included in any figure above)", ""]
    un = sb.get("unsettled") or []
    if not un:
        L.append("None.")
    else:
        L += _table(["strategy", "fills", "markets", "contracts", "staked $", "fees $", "max loss $", "max gain $",
                     "fills past close", "oldest close"],
                    [[_sv(u), u["fills"], u["markets"], _int(u["contracts"]), _f(u["staked"]), _f(u["fees"]), _f(u["max_loss"]),
                      _f(u["max_gain"]), u["fills_past_close"],
                      f"{_t(u['oldest_close_iso'])}" + (f" ({u['oldest_minutes_past_close']:.0f} min ago)"
                                                         if u["oldest_minutes_past_close"] is not None else "")]
                     for u in un])
    integ = {k: v for k, v in (sb.get("integrity") or {}).items() if v}
    L.append("")
    L.append("**Integrity checks:** " + ("all passed (fills.pnl equals payout - price*qty - fee; fill results match markets)."
                                         if not integ else "; ".join(f"{k.replace('_', ' ')} = {_int(v) if isinstance(v, int) else _f(v, 4)}"
                                                                     for k, v in integ.items())))
    L.append("")
    L.append("Definitions: " + "; ".join(f"*{k}* = {v}" for k, v in (sb.get("definitions") or {}).items()) + ".")
    L.append("")
    return L


def _breakdowns(rep: dict) -> list[str]:
    L = ["## 3. Breakdowns per strategy version", ""]
    bds = rep.get("breakdowns") or []
    if not bds:
        return L + ["No strategy version has settled fills, so there is nothing to break down.", ""]
    L.append("Exploratory only. t is the clustered t-stat of mean P&L per window inside the bucket. Low-n buckets are "
             "listed but not tabulated. Do not promote a bucket to a rule without out-of-sample confirmation.")
    L.append("")
    for b in bds:
        L.append(f"### {_sv(b)}")
        L.append("")
        if not b.get("enough"):
            L += [b["note"], ""]
            continue
        L += [b["note"], ""]
        for dim in b["dims"].values():
            ok = [r for r in dim["rows"] if not r["low_n"]]
            low = [r for r in dim["rows"] if r["low_n"]]
            L.append(f"**By {dim['title']}**")
            L.append("")
            if ok:
                L += _table(["bucket", "fills", "windows", "contracts", "staked $", "net P&L $", "ROI", "win rate",
                             "breakeven", "avg price", "mean $/window ± SE", "t"],
                            [[r["bucket"], r["fills"], r["windows"], _int(r["contracts"]), _f(r["staked"]), _usd(r["net_pnl"]),
                              _pct(r["roi"], 1, True), _pct(r["win_rate"]), _pct(r["breakeven_win_rate"]), _f(r["avg_price"], 3),
                              f"{_usd(r['mean_per_window'], 3)} ± {_f(r['se_per_window'], 3)}", _f(r["t_stat"], 2, True)]
                             for r in ok])
                L.append("")
            if low:
                L.append(("Not enough data to say anything about" if ok else "Not enough data in ANY bucket of this breakdown:")
                         + " " + ", ".join(f"{r['bucket']} ({r['fills']} fills / {r['windows']} windows)" for r in low)
                         + ". Numbers are in the JSON; they are noise.")
                L.append("")
    return L


def _reliability(c: dict, min_n: int) -> list[str]:
    if c["n"] < min_n:
        return [f"Reliability table omitted: only {c['n']} decisions (need >= {min_n}).", ""]
    L = _table(["model p (side wins)", "n", "windows", "mean model p", "realised win freq", "binomial SE",
                "freq - p", "z", "mean market mid (side)"],
               [[b["label"], b["n"], b["windows"], _f(b["mean_p"], 3), _f(b["freq"], 3), _f(b["se_binom"], 3),
                 _f(b["gap"], 3, True), _f(b["gap_z"], 2, True), _f(b["mean_bench"], 3)] for b in c["buckets"]])
    return L + [""]


def _model_cal(rep: dict) -> list[str]:
    mc = rep["model_calibration"]
    L = ["## 4. Model calibration (from orders.meta)", ""]
    if "error" in mc:
        return L + [f"Unavailable: {mc['error']}", ""]
    cnt = mc["counts"]
    L.append(mc["note"])
    L.append("")
    L.append(f"Orders in settled markets: {cnt['orders_in_settled_markets']:,}; with a model probability: "
             f"{cnt['with_model_p']:,}; without: {cnt['without_model_p']:,}; with a market mid: {cnt['with_mid']:,}.")
    L.append("")
    if not cnt["with_model_p"]:
        return L + ["**No decisions with a model probability in settled markets - nothing to calibrate.**", ""]
    groups = [("ALL", mc["overall"])] + [(_sv(g), g) for g in mc["by_strategy"]]
    L.append("**Scores** (lower is better; the market mid is the benchmark to beat; model vs market use the same decisions)")
    L.append("")
    L += _table(["strategy", "decisions", "windows", "win freq", "Brier model (all)", "n with mid", "Brier model",
                 "Brier market", "market - model ± SE", "t", "log loss model", "log loss market", "assessment"],
                [[name, g["n"], g["windows"], _f(g["freq"], 3), _f(g["brier"], 4), g["n_with_mid"],
                  _f(g.get("brier_model_same_decisions"), 4), _f(g.get("brier_market"), 4),
                  f"{_f(g.get('brier_market_minus_model'), 4, True)} ± {_f(g.get('brier_diff_se_clustered'), 4)}",
                  _f(g.get("brier_diff_t"), 2, True), _f(g.get("log_loss_model_same_decisions"), 4),
                  _f(g.get("log_loss_market"), 4), g["assessment"]] for name, g in groups])
    L.append("")
    for name, g in groups:
        L.append(f"**Reliability - {name}** (a calibrated model has 'freq - p' near 0; |z| < 2 is consistent with calibration)")
        L.append("")
        L += _reliability(g, mc.get("min_decisions", 50))
    return L


def _market_cal(rep: dict) -> list[str]:
    mc = rep["market_calibration"]
    L = ["## 5. Market calibration (independent of our strategies)", ""]
    if "error" in mc:
        L += [f"Partly unavailable: {mc['error']}", ""]
    if not mc.get("settled_markets"):
        return L + ["No settled markets in the selected window.", ""]
    L.append("**Base rates and persistence of outcomes**")
    L.append("")
    L += _table(["asset", "settled", "YES fraction ± SE", "z vs 50%", "lag-1 autocorr ± SE", "pairs", "P(YES after YES)", "P(YES after NO)"],
                [[a, v["n"], f"{_f(v['yes_frac'], 3)} ± {_f(v['se'], 3)}", _f(v["z_vs_half"], 2, True),
                  f"{_f(v['lag1_autocorr'], 3, True)} ± {_f(v['lag1_se'], 3)}", v["lag1_pairs"],
                  _f(v["p_yes_after_yes"], 3), _f(v["p_yes_after_no"], 3)] for a, v in mc["base_rates"].items()])
    cross = mc.get("cross_asset") or []
    if cross:
        L.append("")
        L.append("Same-window outcome correlation between assets: "
                 + ", ".join(f"{c['a']}-{c['b']} {_f(c['corr'], 2, True)} (n={c['n']})" for c in cross)
                 + f". Mean {_f(mc.get('cross_asset_mean_corr'), 2, True)}.")
    L.append("")
    taus = [t for t in mc.get("taus", [])]
    if not taus or all(t["n"] == 0 for t in taus):
        return L + ["**No tick data near the sampled times to close - mid-vs-outcome tables are unavailable.**", ""]
    L.append(mc["note"] + (f" {mc['sample_note']}." if mc.get("sample_note") else "")
             + f" Ticks further than {mc.get('tolerance_seconds', 5):g}s from the target time are treated as missing.")
    L.append("")
    L.append("**Book quality at fixed times to close**")
    L.append("")
    L += _table(["time to close", "markets", "sampled", "no tick", "one-sided book", "avg spread", "median spread",
                 "avg YES bid size", "avg YES ask size", "Brier of mid", "log loss of mid"],
                [[f"{t['tau']}s", t["markets"], t["n"], t["missing_tick"], t["no_two_sided_book"], _f(t["avg_spread"], 4),
                  _f(t["median_spread"], 4), _f(t["avg_yes_bid_size"], 1), _f(t["avg_yes_ask_size"], 1),
                  _f(t["brier"], 4), _f(t["log_loss"], 4)] for t in taus])
    L.append("")
    L.append("**Market YES mid vs realised YES frequency** (favourite/longshot check; |z| > 2 AND |gap| > needed is the bar, "
             "and with this many cells a few |z| > 2 are expected by chance)")
    L.append("")
    rows = []
    for t in taus:
        for b in t["buckets"]:
            rows.append([f"{t['tau']}s", b["label"], b["n"], b["windows"], _f(b["mean_mid"], 3), _f(b["yes_freq"], 3),
                         _f(b["se_binom"], 3), _f(b["gap"], 3, True), _f(b["gap_z"], 2, True), _f(b["avg_spread"], 3),
                         _f(b["needed_gap"], 3)])
    L += _table(["time to close", "mid bucket", "n", "windows", "mean mid", "YES freq", "binomial SE", "gap",
                 "z", "avg spread", "needed"], rows)
    L.append("")
    return L


def _versions(rep: dict) -> list[str]:
    v = rep["versions"]
    L = ["## 6. Version history", ""]
    if "error" in v:
        L += [f"Unavailable: {v['error']}", ""]
    rows = v.get("rows") or []
    if not rows:
        return L + ["No strategy_versions rows.", ""]
    L.append(f"Every strategy_versions row (all runs). Orders, fills and P&L columns refer to run `{rep['meta']['run']}` in this report window.")
    L.append("")
    L += _table(["strategy", "version", "kind", "first seen", "orders", "settled fills", "net P&L $", "verdict",
                 "params", "changed vs previous version"],
                [[r["strategy"], r["version"], r["kind"], _t(r["first_iso"]), r["orders_in_run"], r["settled_fills_in_run"],
                  _usd(r["net_pnl_in_run"]), r["verdict_in_run"] or DASH,
                  "`" + json.dumps(r["params"], sort_keys=True, separators=(",", ":")) + "`",
                  _diff(r["diff_vs_previous"])] for r in rows])
    if v.get("unregistered"):
        L.append("")
        L.append("Traded but not registered in strategy_versions: " + ", ".join(f"{s} v{ver}" for s, ver in v["unregistered"]))
    L.append("")
    return L


def _diff(d: dict | None) -> str:
    if d is None:
        return DASH
    parts = [f"{k}: {json.dumps(a)} -> {json.dumps(b)}" for k, (a, b) in d["changed"].items()]
    parts += [f"+{k}={json.dumps(v)}" for k, v in d["added"].items()]
    parts += [f"-{k}" for k in d["removed"]]
    return "; ".join(parts) if parts else "no parameter change"


def render_markdown(report: dict) -> str:
    m = report["meta"]
    window = ("all data" if not m.get("since_iso") and not m.get("until_iso")
              else f"{_t(m.get('since_iso')) if m.get('since_iso') else 'start'} to {_t(m.get('until_iso')) if m.get('until_iso') else 'now'}")
    L = [f"# Kalshi 15-minute crypto shadow-trading report - run `{m['run']}`", "",
         f"- Generated: {_t(m['generated_iso'])}",
         f"- Window: {window}. {m.get('selection', '')}",
         f"- Database: `{m['db_path']}`",
         "- SHADOW ONLY: every order and fill in this report is simulated.", ""]
    for section in (_summary, _health, _scoreboard, _breakdowns, _model_cal, _market_cal, _versions):
        try:
            L += section(report)
        except (KeyError, TypeError, IndexError) as e:     # a partial section must not lose the rest of the report
            L += [f"*(section {section.__name__.strip('_')} could not be rendered: {type(e).__name__}: {e})*", ""]
    L += ["## 7. Caveats (always read)", ""]
    L += [f"- {c}" for c in report.get("caveats", [])]
    L.append("")
    return "\n".join(L)


def render_compare_markdown(cmp_: dict) -> str:
    m = cmp_["meta"]
    a, b = m["run_a"], m["run_b"]
    L = [f"# Scoreboard comparison: `{a}` (A) vs `{b}` (B)", "",
         f"- Generated: {_t(m['generated_iso'])}; database `{m['db_path']}`",
         f"- Common span (market close_ts): {_t(m.get('since_iso')) if m.get('since_iso') else 'start'} to "
         f"{_t(m.get('until_iso')) if m.get('until_iso') else 'now'}"]
    for run, span in (m.get("run_spans") or {}).items():
        L.append(f"- Orders of `{run}`: {_t(span[0])} to {_t(span[1])}")
    L += [f"- Note: {n}" for n in cmp_.get("notes", [])]
    L += [f"- ERROR in `{run}`: {e}" for run, e in (cmp_.get("errors") or {}).items()]
    L.append("")
    rows = cmp_.get("rows") or []
    if not rows:
        return "\n".join(L + ["No orders or fills for either run in this span.", ""])

    def cell(side: dict | None, key: str, fmt) -> str:
        return DASH if side is None else fmt(side.get(key))

    metrics = [("orders", _int), ("fill rate", None), ("fills", _int), ("contracts", _int), ("staked $", _f),
               ("fees $", _f), ("net P&L $", _usd), ("ROI", None), ("win rate", _pct), ("avg price", None),
               ("windows", _int), ("mean $/window", None), ("t", None), ("95% CI total $", _ci),
               ("max drawdown $", _f), ("verdict", None)]
    keys = ["orders", "fill_rate", "fills", "contracts", "staked", "fees", "net_pnl", "roi", "win_rate", "avg_price",
            "windows", "mean_per_window", "t_stat", "ci95_total", "max_drawdown", "verdict"]
    fmts = {"fill rate": _pct, "ROI": lambda x: _pct(x, 2, True), "avg price": lambda x: _f(x, 3),
            "mean $/window": lambda x: _usd(x, 3), "t": lambda x: _f(x, 2, True), "verdict": lambda x: x or DASH}
    L.append("**Side by side** (per-strategy detail below)")
    L.append("")
    L += _table(["strategy", "fills A", "fills B", "net $ A", "net $ B", "A - B", "paired t", "95% CI total $ A",
                 "95% CI total $ B", "verdict A", "verdict B"],
                [[_sv(r), cell(r["a"], "fills", _int), cell(r["b"], "fills", _int), cell(r["a"], "net_pnl", _usd),
                  cell(r["b"], "net_pnl", _usd), _usd(r["paired"]["net_pnl_a_minus_b"]), _f(r["paired"]["t"], 2, True),
                  cell(r["a"], "ci95_total", _ci), cell(r["b"], "ci95_total", _ci),
                  cell(r["a"], "verdict", lambda x: x or DASH), cell(r["b"], "verdict", lambda x: x or DASH)] for r in rows])
    L.append("")
    for r in rows:
        L.append(f"## {_sv(r)}")
        L.append("")
        L += _table(["metric", f"A: {a}", f"B: {b}"],
                    [[name, cell(r["a"], k, fmt or fmts[name]), cell(r["b"], k, fmt or fmts[name])]
                     for (name, fmt), k in zip(metrics, keys)])
        p = r["paired"]
        L.append("")
        L.append(f"Paired by window (A - B, a window missing from one run counts as 0): net {_usd(p['net_pnl_a_minus_b'])} over "
                 f"{p['windows_union']} windows ({p['windows_both']} traded by both); mean {_usd(p['mean_diff_per_window'], 3)} "
                 f"± {_f(p['se'], 3)} per window, t={_f(p['t'], 2, True)}, p={_f(p['p'], 4)}. "
                 + ("Too few windows (or no variation) for a paired test." if p["t"] is None else
                    "|t| < 2 means the two runs are statistically indistinguishable."))
        L.append("")
    L += ["", "Verdict rules:"] + [f"- {x}" for x in cmp_.get("rules", [])] + [""]
    return "\n".join(L)
