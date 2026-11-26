"""Tests for kalshi_bot.report: every number checked here was computed by hand (see comments)."""
from __future__ import annotations

import json
import math
import random
import sqlite3

import pytest

from kalshi_bot import report as R
from kalshi_bot import report_stats as S
from kalshi_bot.core import taker_fee
from kalshi_bot.store import Store

T0 = 1_800_000_000.0          # 2027-01-15 08:00:00Z, on an hour (and 15-minute) boundary
W = 900.0


# ---------------------------------------------------------------------------------------------
# synthetic-data helpers
# ---------------------------------------------------------------------------------------------
def new_store(tmp_path, name="t.db") -> Store:
    return Store(tmp_path / name)


def reopen(st: Store) -> Store:
    st.commit()
    st.close()
    return Store(st.path, readonly=True)


def add_market(st, ticker, asset, close_ts, result=None, strike=100.0, exp=None, ours=None, settled_ts=None):
    st.execute("INSERT INTO markets (ticker, series, asset, open_ts, close_ts, strike, result, expiration_value, "
               "our_value, settled_ts) VALUES (?,?,?,?,?,?,?,?,?,?)",
               (ticker, f"KX{asset}15M", asset, close_ts - W, close_ts, strike, result, exp, ours,
                settled_ts if settled_ts is not None else (close_ts + 30 if result else None)))


def tick_row(ticker, ts, yes_bid=0.49, no_bid=0.49, yes_size=100, no_size=50):
    yb = "[]" if yes_bid is None else json.dumps([[yes_bid, yes_size], [round(yes_bid - 0.01, 2), 500]])
    nb = "[]" if no_bid is None else json.dumps([[no_bid, no_size], [round(no_bid - 0.01, 2), 500]])
    return (ts, ticker, ts, yb, nb, ts, 100.0, 3, "{}", "{}", "{}", 0.0, None, 0, 0.0, 0.0003, 0, "[]")


def add_ticks(st, rows):
    st.executemany("INSERT INTO ticks VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)", rows)


def add_order(st, ts, strategy, ticker, side, price, qty, status, filled_qty=0.0, meta=None, kind="taker",
              version="1", run="live"):
    meta_s = meta if isinstance(meta, str) else json.dumps(meta or {})
    cur = st.execute("INSERT INTO orders (run, ts, strategy, version, ticker, side, kind, price, qty, status, "
                     "filled_qty, meta) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                     (run, ts, strategy, version, ticker, side, kind, price, qty, status, filled_qty, meta_s))
    return cur.lastrowid


def add_fill(st, order_id, ts, strategy, ticker, side, price, qty, fee, result=None, kind="taker", version="1",
             run="live", pnl="auto"):
    payout = None if result is None else (qty if side == result else 0.0)
    if pnl == "auto":
        pnl = None if result is None else payout - price * qty - fee
    st.execute("INSERT INTO fills (run, order_id, ts, strategy, version, ticker, side, kind, price, qty, fee, "
               "result, payout, pnl) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
               (run, order_id, ts, strategy, version, ticker, side, kind, price, qty, fee, result, payout, pnl))


def row_for(report, strategy, version="1"):
    return next(r for r in report["scoreboard"]["rows"] if r["strategy"] == strategy and r["version"] == version)


def scoreboard_db(tmp_path) -> tuple[Store, float]:
    """Four windows; s1 trades in all of them, `idle` never fills. Returns (store, now)."""
    st = new_store(tmp_path)
    c1, c2, c3, c4 = (T0 + W * k for k in (1, 2, 3, 4))
    add_market(st, "KXBTC15M-1", "BTC", c1, "yes", exp=100.0, ours=100.01)
    add_market(st, "KXETH15M-1", "ETH", c1, "yes", exp=200.0, ours=200.06)
    add_market(st, "KXBTC15M-2", "BTC", c2, "no", exp=100.0, ours=99.98)
    add_market(st, "KXBTC15M-3", "BTC", c3, "yes")                       # settled, no our_value
    add_market(st, "KXBTC15M-4", "BTC", c4, None)                        # closes at `now`: unsettled
    st.execute("INSERT INTO strategy_versions VALUES ('s1','1','fv_taker',?,?)", (json.dumps({"min_edge": 0.03}), T0))
    st.execute("INSERT INTO strategy_versions VALUES ('s1','2','fv_taker',?,?)",
               (json.dumps({"min_edge": 0.05, "late": True}), T0 + 5000))

    # window 1: +5.83 (BTC yes @0.40 x10, wins) and -5.18 (ETH no @0.50 x10, loses)  => +0.65
    o = add_order(st, c1 - 100, "s1", "KXBTC15M-1", "yes", 0.40, 10, "filled", 10,
                  {"p": 0.7, "p_side": 0.7, "edge": 0.05, "mid": 0.38, "tau": 100})
    add_fill(st, o, c1 - 99, "s1", "KXBTC15M-1", "yes", 0.40, 10, taker_fee(0.40, 10), "yes")
    o = add_order(st, c1 - 400, "s1", "KXETH15M-1", "no", 0.50, 10, "filled", 10,
                  {"p": 0.4, "p_side": 0.6, "edge": 0.02, "mid": 0.52, "tau": 400})
    add_fill(st, o, c1 - 399, "s1", "KXETH15M-1", "no", 0.50, 10, taker_fee(0.50, 10), "yes")
    # window 2: -3.09 (BTC yes @0.60 x5 loses); one missed order; null mid and p_side derived from p
    o = add_order(st, c2 - 20, "s1", "KXBTC15M-2", "yes", 0.60, 5, "filled", 5,
                  {"p": 0.65, "edge": 0.04, "mid": None, "tau": 20})
    add_fill(st, o, c2 - 19, "s1", "KXBTC15M-2", "yes", 0.60, 5, taker_fee(0.60, 5), "no")
    add_order(st, c2 - 50, "s1", "KXBTC15M-2", "yes", 0.55, 5, "missed", 0,
              {"p": 0.55, "p_side": 0.55, "edge": 0.03, "mid": 0.50, "tau": 50})
    # window 3: +7.00 (maker BTC yes @0.30, 10 of 20 filled, no fee, no edge in meta)
    o = add_order(st, c3 - 700, "s1", "KXBTC15M-3", "yes", 0.30, 20, "partial", 10,
                  {"p_side": 0.35, "mid": 0.33, "tau": 700}, kind="maker")
    add_fill(st, o, c3 - 650, "s1", "KXBTC15M-3", "yes", 0.30, 10, 0.0, "yes", kind="maker")
    # window 4: unsettled fill + a resting order
    o = add_order(st, c4 - 60, "s1", "KXBTC15M-4", "yes", 0.50, 4, "filled", 4, {"p_side": 0.6, "mid": 0.5})
    add_fill(st, o, c4 - 59, "s1", "KXBTC15M-4", "yes", 0.50, 4, taker_fee(0.50, 4), None)
    add_order(st, c4 - 30, "s1", "KXBTC15M-4", "no", 0.45, 4, "resting", 0, {"p_side": 0.5}, kind="maker")
    # a strategy that never fills, with unusable meta
    add_order(st, c1 - 10, "idle", "KXBTC15M-1", "yes", 0.10, 5, "missed", 0, "not json at all")
    add_order(st, c2 - 10, "idle", "KXBTC15M-2", "yes", 0.10, 5, "missed", 0, {"p_side": float("nan")})
    return st, c4


# ---------------------------------------------------------------------------------------------
# statistics helpers
# ---------------------------------------------------------------------------------------------
def test_one_sample_matches_hand_computation():
    st = S.one_sample([0.65, -3.09, 7.0])
    assert st["n"] == 3
    assert st["mean"] == pytest.approx(1.52)
    assert st["sd"] == pytest.approx(math.sqrt(52.0394 / 2))        # squared deviations sum to 52.0394
    assert st["se"] == pytest.approx(2.945035, abs=1e-5)
    assert st["t"] == pytest.approx(0.516123, abs=1e-5)
    assert 0.6 < st["p"] < 0.7                                      # t=0.516, df=2 -> p ~ 0.657


def test_t_distribution_p_values():
    assert S.t_two_sided_p(2.0, 10) == pytest.approx(0.07339, abs=1e-4)
    assert S.t_two_sided_p(-2.0, 10) == pytest.approx(0.07339, abs=1e-4)
    assert S.t_two_sided_p(12.706, 1) == pytest.approx(0.05, abs=1e-4)
    assert S.t_two_sided_p(1.96, 1e6) == pytest.approx(0.05, abs=1e-4)
    assert S.t_two_sided_p(0.0, 5) == pytest.approx(1.0)
    assert S.t_two_sided_p(None, 5) is None


def test_small_helpers():
    assert S.one_sample([]) == {"n": 0, "mean": None, "sd": None, "se": None, "t": None, "p": None}
    assert S.one_sample([3.0, 3.0, 3.0])["t"] is None               # zero variance: no t-stat, not infinity
    assert S.median([3, 1, 2, 10]) == 2.5
    assert S.mad([1.0, 3.0, -2.0]) == 2.0                           # median 1; |dev| = 0, 2, 3
    assert S.max_drawdown([0.65, -3.09, 7.0]) == pytest.approx(3.09)
    assert S.max_drawdown([-1, -1, 5, -2, -2, 1]) == pytest.approx(4.0)
    assert S.max_drawdown([]) == 0.0
    assert S.pearson([1, 0, 1, 1], [0, 1, 1, 0]) == pytest.approx(-0.5 / math.sqrt(0.75))
    assert S.pearson([1, 1, 1], [0, 1, 0]) is None


def test_clustered_mean_hand_computation():
    # clusters (sum, n): (2, 2), (0, 1), (-1, 1) -> mean 0.25
    # residuals S - n*mean: 1.5, -0.25, -1.25 -> squares sum 3.875; var = 3/2 * 3.875 / 16
    cm = S.clustered_mean([(2.0, 2), (0.0, 1), (-1.0, 1)])
    assert cm["mean"] == pytest.approx(0.25)
    assert cm["se"] == pytest.approx(math.sqrt(1.5 * 3.875 / 16))
    assert cm["t"] == pytest.approx(0.25 / math.sqrt(1.5 * 3.875 / 16))
    assert S.clustered_mean([(1.0, 3)])["se"] is None               # one cluster: no SE


def test_bootstrap_is_deterministic_and_brackets_the_mean():
    rng = random.Random(1)
    xs = [rng.gauss(1.0, 5.0) for _ in range(200)]
    lo1, hi1, b = S.bootstrap_mean_ci(xs, 2000, 7)
    lo2, hi2, _ = S.bootstrap_mean_ci(xs, 2000, 7)
    assert (lo1, hi1) == (lo2, hi2) and b == 2000
    m, se = S.mean(xs), S.stdev(xs) / math.sqrt(200)
    assert lo1 < m < hi1
    assert lo1 == pytest.approx(m - 1.96 * se, abs=0.15) and hi1 == pytest.approx(m + 1.96 * se, abs=0.15)
    assert S.bootstrap_mean_ci([1.0], 2000, 7) == (None, None, 0)


def test_parse_time():
    now = T0
    assert R.parse_time(None, now) is None
    assert R.parse_time("24", now) == now - 86400
    assert R.parse_time("90m", now) == now - 5400
    assert R.parse_time("7d", now) == now - 7 * 86400
    assert R.parse_time("1800000000", now) == 1_800_000_000.0
    assert R.parse_time("2027-01-15T08:00:00Z", now) == T0
    assert R.parse_time("2027-01-15 08:00", now) == T0             # naive = UTC
    assert R.parse_time("2027-01-15T09:00:00+01:00", now) == T0
    with pytest.raises(ValueError):
        R.parse_time("yesterday-ish", now)


# ---------------------------------------------------------------------------------------------
# empty / partial databases
# ---------------------------------------------------------------------------------------------
def test_empty_db_reports_what_is_missing(tmp_path):
    st = reopen(new_store(tmp_path))
    rep = R.build_report(st, "live", None, None, now=T0, tick_interval=1.0)
    json.dumps(rep, allow_nan=False)
    missing = " | ".join(rep["missing"])
    for word in ("ticks", "markets", "heartbeats", "orders/fills", "strategy_versions"):
        assert word in missing
    assert rep["scoreboard"]["rows"] == []
    assert rep["breakdowns"] == []
    assert rep["market_calibration"]["taus"] == []
    md = R.render_markdown(rep)
    assert "## 7. Caveats" in md and "Missing data" in md and "could not be rendered" not in md
    assert "No orders or fills for run `live`" in md


def test_database_without_tables_does_not_crash(tmp_path):
    path = tmp_path / "bare.db"
    sqlite3.connect(path).close()                      # a valid but completely empty SQLite file
    st = Store(path, readonly=True)
    rep = R.build_report(st, "live", None, None, now=T0, tick_interval=1.0)
    assert any("missing table" in m for m in rep["missing"])
    assert "error" in rep["scoreboard"] and "error" in rep["data_health"]["ticks"]
    md = R.render_markdown(rep)
    assert "could not be rendered" not in md and "## 7. Caveats" in md


def test_partial_db_markets_and_ticks_but_no_trading(tmp_path):
    st = new_store(tmp_path)
    add_market(st, "KXBTC15M-1", "BTC", T0 + W, "yes")
    add_ticks(st, [tick_row("KXBTC15M-1", T0 + i) for i in range(900)])
    rep = R.build_report(reopen(st), "live", None, None, now=T0 + 1000, tick_interval=1.0)
    assert rep["data_health"]["ticks"]["n"] == 900
    assert any("orders/fills" in m and "orders table is empty" in m for m in rep["missing"])
    assert rep["market_calibration"]["taus"][0]["n"] == 1
    assert "could not be rendered" not in R.render_markdown(rep)


def test_unknown_run_lists_the_runs_that_exist(tmp_path):
    st, now = scoreboard_db(tmp_path)
    rep = R.build_report(reopen(st), "replay:nope", None, None, now=now, tick_interval=1.0)
    assert rep["scoreboard"]["rows"] == []
    assert any("replay:nope" in m and "live (" in m for m in rep["missing"])


# ---------------------------------------------------------------------------------------------
# scoreboard
# ---------------------------------------------------------------------------------------------
def test_scoreboard_numbers(tmp_path):
    st, now = scoreboard_db(tmp_path)
    rep = R.build_report(reopen(st), "live", None, None, now=now, tick_interval=1.0)
    json.dumps(rep, allow_nan=False)
    r = row_for(rep, "s1")
    # fees: 0.07*10*.4*.6=0.168->0.17 ; 0.07*10*.25=0.175->0.18 ; 0.07*5*.24=0.084->0.09 ; maker 0
    assert r["fills"] == 4 and r["unsettled_fills"] == 1
    assert r["contracts"] == pytest.approx(35.0)
    assert r["staked"] == pytest.approx(4.0 + 5.0 + 3.0 + 3.0)
    assert r["fees"] == pytest.approx(0.44)
    assert r["payout"] == pytest.approx(20.0)
    assert r["gross_pnl"] == pytest.approx(5.0)
    assert r["net_pnl"] == pytest.approx(4.56)
    assert r["roi"] == pytest.approx(4.56 / 15.0)
    assert r["win_rate"] == pytest.approx(0.5)
    assert r["win_rate_contracts"] == pytest.approx(20 / 35)
    assert r["breakeven_win_rate"] == pytest.approx(15.44 / 35)
    assert r["avg_price"] == pytest.approx(15 / 35)
    # windows: +0.65, -3.09, +7.00
    assert r["windows"] == 3 and r["win_windows"] == 2 and r["loss_windows"] == 1
    assert r["mean_per_window"] == pytest.approx(1.52)
    assert r["se_per_window"] == pytest.approx(2.945035, abs=1e-5)
    assert r["t_stat"] == pytest.approx(0.516123, abs=1e-5)
    assert r["max_drawdown"] == pytest.approx(3.09)
    assert r["ci95_mean_per_window"][0] <= 1.52 <= r["ci95_mean_per_window"][1]
    assert r["ci95_total"][0] == pytest.approx(3 * r["ci95_mean_per_window"][0])
    # orders: filled x4, partial x1, missed x1, resting x1 -> terminal 6
    assert r["orders"] == 7 and r["orders_open"] == 1 and r["orders_terminal"] == 6
    assert r["fill_rate"] == pytest.approx(5 / 6)
    assert r["missed_rate"] == pytest.approx(1 / 6)
    assert r["qty_fill_ratio"] == pytest.approx(39 / 58)            # filled 10+10+5+10+4 of 10+10+5+5+20+4+4
    # claimed edge on the 3 fills that carry one: (0.05*10 + 0.02*10 + 0.04*5) / 25 ; realised -2.44 / 25
    assert r["edge"]["fills_with_edge"] == 3
    assert r["edge"]["claimed_per_contract"] == pytest.approx(0.036)
    assert r["edge"]["realized_per_contract"] == pytest.approx(-2.44 / 25)
    assert r["edge"]["realized_minus_claimed"] == pytest.approx(-2.44 / 25 - 0.036)
    assert r["participation"] == pytest.approx(1.0)                 # 3 of 3 settled windows
    assert r["verdict"] == R.V_INSUFFICIENT and "3 windows < 100" in r["verdict_reason"]
    assert rep["scoreboard"]["versions_compared"] == 1
    assert all(v == 0 for v in rep["scoreboard"]["integrity"].values())


def test_unsettled_exposure_is_separate(tmp_path):
    st, now = scoreboard_db(tmp_path)
    rep = R.build_report(reopen(st), "live", None, None, now=now, tick_interval=1.0)
    (u,) = rep["scoreboard"]["unsettled"]
    assert (u["strategy"], u["fills"], u["markets"]) == ("s1", 1, 1)
    assert u["contracts"] == pytest.approx(4.0) and u["staked"] == pytest.approx(2.0)
    assert u["fees"] == pytest.approx(0.07)                         # 0.07*4*.25 = 0.07
    assert u["max_loss"] == pytest.approx(2.07) and u["max_gain"] == pytest.approx(4 - 2.07)
    md = R.render_markdown(rep)
    assert "Unsettled exposure" in md


def test_strategy_with_zero_fills(tmp_path):
    st, now = scoreboard_db(tmp_path)
    rep = R.build_report(reopen(st), "live", None, None, now=now, tick_interval=1.0)
    r = row_for(rep, "idle")
    assert r["orders"] == 2 and r["fills"] == 0
    assert r["fill_rate"] == 0.0 and r["missed_rate"] == 1.0
    assert r["net_pnl"] == 0 and r["roi"] is None and r["t_stat"] is None and r["ci95_total"] is None
    assert r["verdict"] == R.V_NO_FILLS
    assert not any(b["strategy"] == "idle" for b in rep["breakdowns"])
    s1 = next(b for b in rep["breakdowns"] if b["strategy"] == "s1")
    assert s1["enough"] is False and "4 settled fills" in s1["note"]
    assert "idle v1 | **no settled fills**" in R.render_markdown(rep)


def test_since_until_select_by_market_close(tmp_path):
    st, now = scoreboard_db(tmp_path)
    ro = reopen(st)
    rep = R.build_report(ro, "live", T0 + W + 1, T0 + 3 * W, now=now, tick_interval=1.0)   # only window 2
    r = row_for(rep, "s1")
    assert r["fills"] == 1 and r["windows"] == 1 and r["net_pnl"] == pytest.approx(-3.09)
    assert r["orders"] == 2 and r["unsettled_fills"] == 0
    assert rep["data_health"]["markets"]["seen"] == 1
    rep = R.build_report(ro, "live", T0 + 3 * W, None, now=now, tick_interval=1.0)         # windows 3 and 4
    r = row_for(rep, "s1")
    assert r["net_pnl"] == pytest.approx(7.0) and r["unsettled_fills"] == 1


def test_integrity_mismatch_is_flagged(tmp_path):
    st, now = scoreboard_db(tmp_path)
    add_market(st, "KXETH15M-2", "ETH", T0 + 2 * W, "no")
    o = add_order(st, T0 + 2 * W - 5, "s1", "KXETH15M-2", "no", 0.5, 2, "filled", 2)
    add_fill(st, o, T0 + 2 * W - 4, "s1", "KXETH15M-2", "no", 0.5, 2, 0.04, "no", pnl=5.0)    # true pnl is 0.96
    o = add_order(st, T0 + 2 * W - 5, "s1", "KXETH15M-2", "yes", 0.5, 2, "filled", 2)
    add_fill(st, o, T0 + 2 * W - 4, "s1", "KXETH15M-2", "yes", 0.5, 2, 0.04, None)            # market settled, fill not
    rep = R.build_report(reopen(st), "live", None, None, now=now, tick_interval=1.0)
    integ = rep["scoreboard"]["integrity"]
    assert integ["pnl_mismatch"] == 1 and integ["pnl_mismatch_abs_dollars"] == pytest.approx(4.04)
    assert integ["unsettled_fills_in_settled_markets"] == 1
    assert any("pnl mismatch" in a for a in rep["alerts"])


# ---------------------------------------------------------------------------------------------
# verdicts on large synthetic samples
# ---------------------------------------------------------------------------------------------
def many_windows_db(tmp_path, n_windows, strategies, seed=11) -> Store:
    """Each strategy buys 10 contracts of ONE side in all four assets of every window at `price`,
    fee-free. Asset outcomes inside a window are identical (perfect correlation), so a window is
    a single bet. `strategies` = [(name, price, P(pick the winning side))]."""
    st = new_store(tmp_path, "many.db")
    rng = random.Random(seed)
    mk, od, fl = [], [], []
    oid = 0
    for w in range(n_windows):
        close = T0 + W * (w + 1)
        result = "yes" if rng.random() < 0.5 else "no"
        for a in ("BTC", "ETH", "SOL", "XRP"):
            mk.append((f"KX{a}15M-{w}", f"KX{a}15M", a, close - W, close, 1.0, result, 1.0, 1.0, close + 30))
        for name, price, p_win in strategies:
            side = result if rng.random() < p_win else ("no" if result == "yes" else "yes")
            for a in ("BTC", "ETH", "SOL", "XRP"):
                oid += 1
                tk = f"KX{a}15M-{w}"
                meta = json.dumps({"p_side": p_win, "edge": p_win - price, "mid": price if side == "yes" else 1 - price,
                                   "tau": 120})
                od.append((oid, "live", close - 120, name, "1", tk, side, "maker", price, 10.0, "filled", 10.0, meta))
                payout = 10.0 if side == result else 0.0
                fl.append(("live", oid, close - 110, name, "1", tk, side, "maker", price, 10.0, 0.0, result, payout,
                           payout - price * 10.0))
    st.executemany("INSERT INTO markets (ticker, series, asset, open_ts, close_ts, strike, result, expiration_value, "
                   "our_value, settled_ts) VALUES (?,?,?,?,?,?,?,?,?,?)", mk)
    st.executemany("INSERT INTO orders (id, run, ts, strategy, version, ticker, side, kind, price, qty, status, "
                   "filled_qty, meta) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)", od)
    st.executemany("INSERT INTO fills (run, order_id, ts, strategy, version, ticker, side, kind, price, qty, fee, "
                   "result, payout, pnl) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)", fl)
    return st


def test_zero_edge_is_not_promising_and_real_edge_is(tmp_path):
    n = 300
    strategies = [(f"zero{i:02d}", 0.50, 0.50) for i in range(20)] + [("edge", 0.50, 0.63), ("bad", 0.50, 0.37)]
    st = many_windows_db(tmp_path, n, strategies)
    now = T0 + W * (n + 2)
    rep = R.build_report(reopen(st), "live", None, None, now=now, tick_interval=1.0)
    rows = {r["strategy"]: r for r in rep["scoreboard"]["rows"]}
    assert rep["scoreboard"]["versions_compared"] == 22

    # a true edge of +$0.13/contract (mean +$5.2 per window, sd ~ $19) over 300 windows is found...
    edge = rows["edge"]
    assert edge["windows"] == n and edge["fills"] == 4 * n
    assert edge["verdict"] == R.V_PROMISING
    assert edge["ci95_mean_per_window"][0] > 0 and edge["t_stat"] > 2
    assert rows["bad"]["verdict"] == R.V_NEGATIVE
    # ...and its claimed edge (0.13) materialises: realised - claimed is not significantly different from 0
    assert edge["edge"]["claimed_per_contract"] == pytest.approx(0.13)
    assert abs(edge["edge"]["t"]) < 2.5

    # ...while 20 independent zero-edge strategies are (almost) never promising: expected 0.5 of 20.
    zeros = [rows[f"zero{i:02d}"] for i in range(20)]
    assert zeros[0]["verdict"] != R.V_PROMISING
    assert sum(r["verdict"] == R.V_PROMISING for r in zeros) <= 2
    assert sum(r["verdict"] == R.V_NO_EVIDENCE for r in zeros) >= 16
    assert not any(r["survives_bonferroni"] for r in zeros)
    for r in zeros:
        assert r["verdict"] in (R.V_NO_EVIDENCE, R.V_PROMISING, R.V_NEGATIVE)      # enough data for a verdict
        assert r["ci95_mean_per_window"][0] < r["mean_per_window"] < r["ci95_mean_per_window"][1]

    # The statistics are per window, not per fill: with 4 perfectly correlated fills per window the
    # per-fill t-stat would be twice as large.
    z = zeros[0]
    per_window = S.one_sample([40 * (0.5 if w > 0 else -0.5) for w in [1] * z["win_windows"] + [-1] * z["loss_windows"]])
    assert z["t_stat"] == pytest.approx(per_window["t"])
    assert z["se_per_window"] == pytest.approx(20.0 / math.sqrt(n), rel=0.02)     # sd of +-$20 is $20

    md = R.render_markdown(rep)
    assert "MULTIPLE COMPARISONS: 22 strategy version(s)" in md
    assert "edge v1 | **promising (CI excludes 0)**" in md
    # breakdowns exist for strategies with enough fills and flag thin buckets
    b = next(x for x in rep["breakdowns"] if x["strategy"] == "edge")
    assert b["enough"] and {r["bucket"] for r in b["dims"]["asset"]["rows"]} == {"BTC", "ETH", "SOL", "XRP"}
    assert sum(r["fills"] for r in b["dims"]["asset"]["rows"]) == 4 * n
    assert [r["bucket"] for r in b["dims"]["tau"]["rows"]] == ["120-300s"]
    assert [r["bucket"] for r in b["dims"]["price"]["rows"]] == ["0.50-0.60"]
    assert [r["bucket"] for r in b["dims"]["kind"]["rows"]] == ["maker"]
    assert len(b["dims"]["hour_utc"]["rows"]) == 24
    assert all(r["low_n"] for r in b["dims"]["hour_utc"]["rows"])                # ~12 windows per hour of day
    assert "Not enough data in ANY bucket" in md


def test_favourite_that_has_not_lost_yet_is_insufficient_data(tmp_path):
    # 150 windows buying at 0.95 and never losing: P&L looks perfect, but the tail is unobserved.
    st = many_windows_db(tmp_path, 150, [("fav", 0.95, 1.0), ("almost", 0.95, 0.98)])
    rep = R.build_report(reopen(st), "live", None, None, now=T0 + W * 200, tick_interval=1.0)
    fav = row_for(rep, "fav")
    assert fav["net_pnl"] == pytest.approx(150 * 4 * 10 * 0.05) and fav["loss_windows"] == 0
    assert fav["verdict"] == R.V_INSUFFICIENT and "losing windows" in fav["verdict_reason"]
    assert row_for(rep, "almost")["verdict"] != R.V_PROMISING


def test_verdict_rules_directly():
    base = {"fills": 500, "windows": 200, "win_windows": 110, "loss_windows": 90}
    assert R.verdict({"fills": 0})[0] == R.V_NO_FILLS
    assert R.verdict({**base, "windows": 99, "ci95_mean_per_window": [1, 2], "t_stat": 5})[0] == R.V_INSUFFICIENT
    assert R.verdict({**base, "fills": 99, "ci95_mean_per_window": [1, 2], "t_stat": 5})[0] == R.V_INSUFFICIENT
    assert R.verdict({**base, "loss_windows": 4, "ci95_mean_per_window": [1, 2], "t_stat": 5})[0] == R.V_INSUFFICIENT
    assert R.verdict({**base, "ci95_mean_per_window": None, "t_stat": None})[0] == R.V_INSUFFICIENT
    assert R.verdict({**base, "ci95_mean_per_window": [0.1, 2.0], "t_stat": 2.4})[0] == R.V_PROMISING
    assert R.verdict({**base, "ci95_mean_per_window": [0.1, 2.0], "t_stat": 1.9})[0] == R.V_NO_EVIDENCE
    assert R.verdict({**base, "ci95_mean_per_window": [-0.1, 2.0], "t_stat": 2.1})[0] == R.V_NO_EVIDENCE
    assert R.verdict({**base, "ci95_mean_per_window": [-2.0, -0.1], "t_stat": -2.4})[0] == R.V_NEGATIVE


# ---------------------------------------------------------------------------------------------
# model calibration
# ---------------------------------------------------------------------------------------------
def test_model_calibration_numbers(tmp_path):
    st, now = scoreboard_db(tmp_path)
    rep = R.build_report(reopen(st), "live", None, None, now=now, tick_interval=1.0)
    mc = rep["model_calibration"]
    # settled-market orders: 5 from s1 (all with p) + 2 from idle (bad JSON, NaN p)
    assert mc["counts"] == {"orders_in_settled_markets": 7, "with_model_p": 5, "without_model_p": 2, "with_mid": 4}
    assert [g["strategy"] for g in mc["by_strategy"]] == ["s1"]
    c = mc["overall"]
    # (p_side, win): (0.7,1) (0.6,0) (0.65,0; derived from p) (0.55,0) (0.35,1)
    assert c["n"] == 5 and c["windows"] == 3 and c["markets"] == 4
    assert c["freq"] == pytest.approx(0.4) and c["mean_p"] == pytest.approx(0.57)
    assert c["brier"] == pytest.approx((0.09 + 0.36 + 0.4225 + 0.3025 + 0.4225) / 5)
    ll = -(math.log(0.7) + math.log(0.4) + math.log(0.35) + math.log(0.45) + math.log(0.35)) / 5
    assert c["log_loss"] == pytest.approx(ll)
    # market mid for the order's side on the 4 decisions that have one: 0.38, 0.48 (NO order, 1-0.52), 0.50, 0.33
    assert c["n_with_mid"] == 4
    assert c["brier_model_same_decisions"] == pytest.approx((0.09 + 0.36 + 0.3025 + 0.4225) / 4)
    assert c["brier_market"] == pytest.approx((0.3844 + 0.2304 + 0.25 + 0.4489) / 4)
    assert c["brier_market_minus_model"] == pytest.approx(0.328425 - 0.29375)
    assert c["log_loss_market"] == pytest.approx(-(math.log(0.38) + math.log(0.52) + math.log(0.5) + math.log(0.33)) / 4)
    assert c["assessment"].startswith("insufficient data")
    b = {x["label"]: x for x in c["buckets"]}
    assert set(b) == {"0.30-0.40", "0.50-0.60", "0.60-0.70", "0.70-0.80"}
    assert (b["0.60-0.70"]["n"], b["0.60-0.70"]["freq"]) == (2, 0.0)
    assert b["0.60-0.70"]["mean_p"] == pytest.approx(0.625) and b["0.60-0.70"]["gap"] == pytest.approx(-0.625)
    assert b["0.60-0.70"]["mean_bench"] == pytest.approx(0.48)       # only one of the two has a mid
    assert (b["0.70-0.80"]["n"], b["0.70-0.80"]["freq"]) == (1, 1.0)
    assert (b["0.30-0.40"]["n"], b["0.30-0.40"]["freq"]) == (1, 1.0)
    assert (b["0.50-0.60"]["n"], b["0.50-0.60"]["freq"]) == (1, 0.0)
    md = R.render_markdown(rep)
    assert "SELECTION EFFECT" in md and "Reliability table omitted: only 5 decisions" in md


def test_calibration_z_is_not_inflated_by_a_bucket_with_one_outcome():
    # 40 forecasts of 0.97 that all came true: gap +0.03. The empirical SE is 0, so a naive z would be
    # infinite; the SE implied by the forecast is sqrt(0.97*0.03/40) = 0.027 -> z ~ 1.1.
    cal = R._Calib(R.DECILE_EDGES)
    for i in range(40):
        cal.add(0.97, 1, float(i), f"m{i}")
    (b,) = cal.buckets()
    assert b["gap"] == pytest.approx(0.03) and b["gap_se_clustered"] == pytest.approx(0.0)
    assert b["gap_se"] == pytest.approx(math.sqrt(0.97 * 0.03 / 40))
    assert b["gap_z"] == pytest.approx(0.03 / math.sqrt(0.97 * 0.03 / 40))


def test_model_beats_market_assessment(tmp_path):
    # the "edge" strategy forecasts 0.70 where the market mid says 0.50 and it is right 70% of the time:
    # expected Brier 0.21 vs 0.25, i.e. a clustered t of about 4 over 400 windows
    st = many_windows_db(tmp_path, 400, [("edge", 0.50, 0.70), ("zero", 0.50, 0.50)])
    rep = R.build_report(reopen(st), "live", None, None, now=T0 + W * 500, tick_interval=1.0)
    by = {g["strategy"]: g for g in rep["model_calibration"]["by_strategy"]}
    e = by["edge"]
    assert e["n"] == 1600 and e["windows"] == 400
    assert e["brier_market"] == pytest.approx(0.25)
    assert e["brier_model_same_decisions"] < 0.25 and e["brier_diff_t"] > 2
    assert e["assessment"].startswith("model beats the market mid")
    assert by["zero"]["brier_market_minus_model"] == pytest.approx(0.0)
    assert "no evidence" in by["zero"]["assessment"] or "insufficient" in by["zero"]["assessment"]
    (bucket,) = e["buckets"]
    assert bucket["label"] == "0.70-0.80" and bucket["n"] == 1600 and abs(bucket["gap_z"]) < 3


# ---------------------------------------------------------------------------------------------
# data health
# ---------------------------------------------------------------------------------------------
def health_db(tmp_path) -> tuple[Store, float]:
    st = new_store(tmp_path)
    add_market(st, "KXBTC15M-A", "BTC", T0 + W, "yes", strike=100.0, exp=100.0, ours=100.01)      # +1 bps
    add_market(st, "KXETH15M-A", "ETH", T0 + W, "no", strike=200.0, exp=199.0, ours=199.0597)     # +3 bps
    add_market(st, "KXBTC15M-0", "BTC", T0, "no", strike=100.0, exp=100.0, ours=99.98)            # -2 bps
    add_market(st, "KXBTC15M-Z", "BTC", T0 - W, "yes", strike=50.0, exp=50.01, ours=None)         # no our_value
    add_market(st, "KXETH15M-0", "ETH", T0 - 2 * W, None)                                         # overdue
    add_market(st, "KXETH15M-B", "ETH", T0 + 2 * W, None)                                         # still open
    rows = [tick_row("KXETH15M-A", T0 + i) for i in range(600)]
    rows += [tick_row("KXBTC15M-A", T0 + i) for i in range(600) if not 200 <= i < 300]            # 100 s hole
    add_ticks(st, rows)
    for i in range(10):
        st.execute("INSERT INTO heartbeats VALUES (?,?,?,?)", (T0 + 60 * i, "kalshi", 0 if i in (3, 7) else 1,
                                                               "http 503" if i in (3, 7) else ""))
        if i != 5:
            st.execute("INSERT INTO heartbeats VALUES (?,?,?,?)", (T0 + 60 * i, "engine", 1, ""))
    return st, T0 + 600.0


def test_tick_coverage_and_gaps(tmp_path):
    st, now = health_db(tmp_path)
    rep = R.build_report(reopen(st), "live", None, None, now=now, tick_interval=1.0)
    tk = rep["data_health"]["ticks"]
    assert tk["n"] == 1100 and tk["first_ts"] == T0 and tk["last_ts"] == T0 + 599
    assert tk["span_seconds"] == 599 and tk["last_tick_age"] == pytest.approx(1.0)
    assert tk["by_asset"]["ETH"] == {"n": 600, "expected": 600.0, "coverage": 1.0}
    assert tk["by_asset"]["BTC"]["n"] == 500 and tk["by_asset"]["BTC"]["coverage"] == pytest.approx(500 / 600)
    l24 = tk["last_24h"]
    assert l24["start_ts"] == T0 and l24["end_ts"] == now           # clipped to the first tick ever recorded
    (hour,) = l24["hours"]
    assert hour["hour_ts"] == T0 and hour["expected"] == 600
    assert hour["by_asset"]["BTC"]["n"] == 500 and hour["by_asset"]["BTC"]["coverage"] == pytest.approx(500 / 600)
    assert hour["by_asset"]["ETH"]["coverage"] == 1.0
    (gap,) = l24["gaps"]                                            # last tick before at +199, first after at +300
    assert (gap["asset"], gap["start_ts"], gap["end_ts"], gap["seconds"]) == ("BTC", T0 + 199, T0 + 300, 101)
    assert l24["gap_seconds_by_asset"] == {"BTC": 101, "ETH": 0}
    assert any("tick coverage for BTC is 83.3%" in a for a in rep["alerts"])
    assert any("1 tick gap(s) longer than 60s" in a for a in rep["alerts"])
    assert not any("recorder may be down" in a for a in rep["alerts"])
    assert rep["data_health"]["db_bytes"] > 0
    md = R.render_markdown(rep)
    assert "| BTC | 500 | 600 | 83.3% | 83.3% | 101s |" in md


def test_coverage_respects_the_configured_cadence(tmp_path):
    st = new_store(tmp_path)
    add_market(st, "KXBTC15M-A", "BTC", T0 + W, "yes")
    add_ticks(st, [tick_row("KXBTC15M-A", T0 + 2 * i) for i in range(300)])      # one tick every 2 s
    ro = reopen(st)
    assert R.build_report(ro, "live", None, None, now=T0 + 600, tick_interval=2.0)["data_health"]["ticks"][
               "by_asset"]["BTC"]["coverage"] == pytest.approx(1.0)
    assert R.build_report(ro, "live", None, None, now=T0 + 600, tick_interval=1.0)["data_health"]["ticks"][
               "by_asset"]["BTC"]["coverage"] == pytest.approx(300 / 599)


def test_stale_feed_alert_and_trailing_gap(tmp_path):
    st, _ = health_db(tmp_path)
    rep = R.build_report(reopen(st), "live", None, None, now=T0 + 599 + 3600, tick_interval=1.0)
    assert rep["data_health"]["ticks"]["last_tick_age"] == pytest.approx(3600.0)
    assert any("recorder may be down" in a for a in rep["alerts"])
    gaps = rep["data_health"]["ticks"]["last_24h"]["gaps"]
    assert sum(g["open_ended"] for g in gaps) == 2 and len(gaps) == 3           # both assets silent since +599
    hours = rep["data_health"]["ticks"]["last_24h"]["hours"]
    assert len(hours) == 2 and hours[1]["by_asset"]["ETH"]["coverage"] == 0.0


def test_markets_heartbeats_basis(tmp_path):
    st, now = health_db(tmp_path)
    h = R.build_report(reopen(st), "live", None, None, now=now, tick_interval=1.0)["data_health"]
    mk = h["markets"]
    assert (mk["seen"], mk["settled"], mk["open"], mk["unsettled_past_close"], mk["overdue"]) == (6, 4, 1, 1, 1)
    assert mk["overdue_examples"][0]["ticker"] == "KXETH15M-0"
    assert mk["overdue_examples"][0]["minutes_past_close"] == pytest.approx(40.0)
    assert mk["by_asset"]["BTC"]["seen"] == 3 and mk["by_asset"]["BTC"]["expected_by_span"] == 3
    assert mk["by_asset"]["ETH"]["seen"] == 3 and mk["by_asset"]["ETH"]["expected_by_span"] == 5   # 2 windows missing
    assert mk["settle_lag_median"] == pytest.approx(30.0)

    hb = {c["component"]: c for c in h["heartbeats"]["components"]}
    assert (hb["kalshi"]["n"], hb["kalshi"]["failures"], hb["kalshi"]["missing_minutes"]) == (10, 2, 0)
    assert hb["kalshi"]["failure_rate"] == pytest.approx(0.2) and hb["kalshi"]["failures_24h"] == 2
    assert hb["kalshi"]["last_failure_detail"] == "http 503" and hb["kalshi"]["last_age"] == pytest.approx(60.0)
    assert (hb["engine"]["n"], hb["engine"]["failures"], hb["engine"]["missing_minutes"]) == (9, 0, 1)

    bs = h["basis"]
    assert bs["settled_markets"] == 4 and bs["missing_values"] == 1
    assert bs["by_asset"]["BTC"]["n"] == 2
    assert bs["by_asset"]["BTC"]["median_bps"] == pytest.approx(-0.5, abs=1e-6)       # {+1, -2}
    assert bs["by_asset"]["ETH"]["median_bps"] == pytest.approx(3.0, abs=1e-3)
    o = bs["overall"]                                                                  # {+1, +3, -2}
    assert o["n"] == 3 and o["median_bps"] == pytest.approx(1.0, abs=1e-3) and o["mad_bps"] == pytest.approx(2.0, abs=1e-3)
    assert o["mean_bps"] == pytest.approx(2 / 3, abs=1e-3) and o["std_bps"] == pytest.approx(math.sqrt(19 / 3), abs=1e-3)
    # our average is on the wrong side of the strike for KXETH15M-A (199.06 < 200 is 'no' = official: agree),
    # for KXBTC15M-0 (99.98 < 100 -> 'no': agree) and KXBTC15M-A (100.01 >= 100 -> 'yes': agree) -> 0 of 3
    assert (o["result_disagreements"], o["n_with_strike"]) == (0, 3)


def test_basis_counts_results_our_feed_would_have_got_wrong(tmp_path):
    st = new_store(tmp_path)
    add_market(st, "KXBTC15M-A", "BTC", T0 + W, "yes", strike=100.0, exp=100.002, ours=99.995)   # we say no
    add_market(st, "KXBTC15M-B", "BTC", T0 + 2 * W, "no", strike=100.0, exp=99.9, ours=99.91)
    bs = R.build_report(reopen(st), "live", None, None, now=T0 + 5 * W, tick_interval=1.0)["data_health"]["basis"]
    assert (bs["overall"]["result_disagreements"], bs["overall"]["n_with_strike"]) == (1, 2)
    assert bs["overall"]["disagreement_rate"] == 0.5


# ---------------------------------------------------------------------------------------------
# market calibration
# ---------------------------------------------------------------------------------------------
def market_cal_db(tmp_path) -> tuple[Store, float]:
    st = new_store(tmp_path)
    btc = ["yes", "no", "yes", "yes", "no", None]
    eth = ["yes", "no", "yes", "no", "no", None]
    for k in range(6):
        add_market(st, f"KXBTC15M-{k + 1}", "BTC", T0 + W * (k + 1), btc[k])
        add_market(st, f"KXETH15M-{k + 1}", "ETH", T0 + W * (k + 1), eth[k])
    c = lambda k: T0 + W * k
    add_ticks(st, [
        # market 1 (yes): nearest tick to close-600 is 0.4 s after it: bid 0.60 / ask 0.64 -> mid 0.62
        tick_row("KXBTC15M-1", c(1) - 600 - 2.0, 0.20, 0.70),
        tick_row("KXBTC15M-1", c(1) - 600 + 0.4, 0.60, 0.36, 100, 50),
        tick_row("KXBTC15M-1", c(1) - 600 + 3.0, 0.90, 0.05),
        # market 2 (no): bid 0.64 / ask 0.66 -> mid 0.65
        tick_row("KXBTC15M-2", c(2) - 600 - 0.3, 0.64, 0.34, 100, 50),
        # market 3 (yes): bid 0.10 / ask 0.14 -> mid 0.12
        tick_row("KXBTC15M-3", c(3) - 600, 0.10, 0.86, 100, 50),
        # market 4 (yes): only tick is 30 s from the target -> missing
        tick_row("KXBTC15M-4", c(4) - 630, 0.50, 0.48),
        # market 5 (no): one-sided book
        tick_row("KXBTC15M-5", c(5) - 600, None, 0.40),
        # market 6 is unsettled and must be ignored
        tick_row("KXBTC15M-6", c(6) - 600, 0.50, 0.48),
    ])
    return st, T0 + W * 7


def test_market_calibration_buckets(tmp_path):
    st, now = market_cal_db(tmp_path)
    mc = R.build_report(reopen(st), "live", None, None, now=now, tick_interval=1.0)["market_calibration"]
    assert mc["settled_markets"] == 10 and mc["sampled_markets"] == 10
    t600 = next(t for t in mc["taus"] if t["tau"] == 600)
    # of 10 settled markets: 3 usable, BTC-5 one-sided, BTC-4 + five ETH markets without a tick
    assert (t600["n"], t600["no_two_sided_book"], t600["missing_tick"]) == (3, 1, 6)
    assert t600["avg_spread"] == pytest.approx((0.04 + 0.02 + 0.04) / 3)
    assert t600["avg_yes_bid_size"] == pytest.approx(100) and t600["avg_yes_ask_size"] == pytest.approx(50)
    assert t600["brier"] == pytest.approx((0.38 ** 2 + 0.65 ** 2 + 0.88 ** 2) / 3)
    assert t600["avg_abs_dt"] == pytest.approx((0.4 + 0.3 + 0.0) / 3)
    b = {x["label"]: x for x in t600["buckets"]}
    assert set(b) == {"0.10-0.20", "0.60-0.70"}
    hi = b["0.60-0.70"]                                            # mids 0.62 (yes) and 0.65 (no)
    assert hi["n"] == 2 and hi["windows"] == 2
    assert hi["mean_mid"] == pytest.approx(0.635) and hi["yes_freq"] == pytest.approx(0.5)
    assert hi["se_binom"] == pytest.approx(math.sqrt(0.25 / 2))
    assert hi["gap"] == pytest.approx(-0.135)
    assert hi["avg_spread"] == pytest.approx(0.03)
    assert hi["needed_gap"] == pytest.approx(0.015 + 0.07 * 0.635 * 0.365)
    lo = b["0.10-0.20"]
    assert (lo["n"], lo["yes_freq"]) == (1, 1.0) and lo["mean_mid"] == pytest.approx(0.12)
    for t in mc["taus"]:
        if t["tau"] != 600:
            assert t["n"] == 0 and t["missing_tick"] == 10 and t["buckets"] == []


def test_base_rates_and_autocorrelation(tmp_path):
    st, now = market_cal_db(tmp_path)
    rep = R.build_report(reopen(st), "live", None, None, now=now, tick_interval=1.0)
    br = rep["market_calibration"]["base_rates"]
    btc = br["BTC"]                                                # yes no yes yes no
    assert btc["n"] == 5 and btc["yes_frac"] == pytest.approx(0.6)
    assert btc["se"] == pytest.approx(math.sqrt(0.24 / 5))
    assert btc["lag1_pairs"] == 4 and btc["lag1_autocorr"] == pytest.approx(-0.5 / math.sqrt(0.75))
    assert btc["p_yes_after_yes"] == pytest.approx(1 / 3) and btc["p_yes_after_no"] == pytest.approx(1.0)
    assert br["ETH"]["yes_frac"] == pytest.approx(0.4)
    (cross,) = rep["market_calibration"]["cross_asset"]            # BTC 1,0,1,1,0 vs ETH 1,0,1,0,0
    assert (cross["a"], cross["b"], cross["n"]) == ("BTC", "ETH", 5)
    assert cross["corr"] == pytest.approx(0.8 / 1.2)
    assert "+0.67" in next(c for c in rep["caveats"] if "correlated" in c)
    md = R.render_markdown(rep)
    assert "Market YES mid vs realised YES frequency" in md and "| 600s | 0.60-0.70 | 2 | 2 | 0.635 | 0.500 |" in md


def test_lag1_autocorrelation_skips_missing_windows(tmp_path):
    st = new_store(tmp_path)
    for k, res in [(1, "yes"), (2, "yes"), (5, "no"), (6, "no")]:      # windows 3 and 4 were never recorded
        add_market(st, f"KXBTC15M-{k}", "BTC", T0 + W * k, res)
    br = R.build_report(reopen(st), "live", None, None, now=T0 + W * 9, tick_interval=1.0)["market_calibration"]["base_rates"]
    assert br["BTC"]["lag1_pairs"] == 2                                # (1,2) and (5,6); not (2,5)


# ---------------------------------------------------------------------------------------------
# versions, compare, CLI, read-only, performance guards
# ---------------------------------------------------------------------------------------------
def test_version_history(tmp_path):
    st, now = scoreboard_db(tmp_path)
    rep = R.build_report(reopen(st), "live", None, None, now=now, tick_interval=1.0)
    v1, v2 = rep["versions"]["rows"]
    assert (v1["strategy"], v1["version"], v1["params"], v1["first_ts"]) == ("s1", "1", {"min_edge": 0.03}, T0)
    assert v1["orders_in_run"] == 7 and v1["settled_fills_in_run"] == 4 and v1["net_pnl_in_run"] == pytest.approx(4.56)
    assert v1["diff_vs_previous"] is None
    assert v2["diff_vs_previous"] == {"changed": {"min_edge": [0.03, 0.05]}, "added": {"late": True}, "removed": {}}
    assert v2["orders_in_run"] == 0 and v2["net_pnl_in_run"] is None
    assert rep["versions"]["unregistered"] == [["idle", "1"]]
    assert any("idle v1" in a for a in rep["alerts"])
    md = R.render_markdown(rep)
    assert "min_edge: 0.03 -> 0.05" in md and '`{"min_edge":0.03}`' in md


def test_compare_two_runs(tmp_path):
    st, now = scoreboard_db(tmp_path)
    c1, c2 = T0 + W, T0 + 2 * W
    # the replay reproduces window 1 exactly, misses the losing window-2 fill, and never reaches window 3
    o = add_order(st, c1 - 100, "s1", "KXBTC15M-1", "yes", 0.40, 10, "filled", 10, run="replay:x")
    add_fill(st, o, c1 - 99, "s1", "KXBTC15M-1", "yes", 0.40, 10, 0.17, "yes", run="replay:x")
    o = add_order(st, c1 - 400, "s1", "KXETH15M-1", "no", 0.50, 10, "filled", 10, run="replay:x")
    add_fill(st, o, c1 - 399, "s1", "KXETH15M-1", "no", 0.50, 10, 0.18, "yes", run="replay:x")
    add_order(st, c2 - 20, "s1", "KXBTC15M-2", "yes", 0.60, 5, "missed", 0, run="replay:x")
    ro = reopen(st)
    cmp_ = R.build_compare(ro, "live", "replay:x", None, None, now=now)
    json.dumps(cmp_, allow_nan=False)
    # common span = overlap of order timestamps = windows 1 and 2 only
    row = next(r for r in cmp_["rows"] if r["strategy"] == "s1")
    assert row["a"]["net_pnl"] == pytest.approx(0.65 - 3.09) and row["a"]["fills"] == 3 and row["a"]["orders"] == 4
    assert row["b"]["net_pnl"] == pytest.approx(0.65) and row["b"]["fills"] == 2 and row["b"]["orders"] == 3
    assert row["paired"]["windows_union"] == 2 and row["paired"]["windows_both"] == 1
    assert row["paired"]["net_pnl_a_minus_b"] == pytest.approx(-3.09)
    assert row["paired"]["mean_diff_per_window"] == pytest.approx(-1.545)
    idle = next(r for r in cmp_["rows"] if r["strategy"] == "idle")
    assert idle["b"] is None and idle["a"]["fills"] == 0
    md = R.render_compare_markdown(cmp_)
    assert "`live` (A) vs `replay:x` (B)" in md and "| net P&L $ | -2.44 | +0.65 |" in md
    # an explicit span overrides the overlap
    full = R.build_compare(ro, "live", "replay:x", T0, T0 + 10 * W, now=now)
    assert next(r for r in full["rows"] if r["strategy"] == "s1")["a"]["net_pnl"] == pytest.approx(4.56)
    # a run that does not exist is reported, not fatal
    none = R.build_compare(ro, "live", "replay:missing", None, None, now=now)
    assert any("replay:missing" in n for n in none["notes"])
    assert "## s1 v1" in R.render_compare_markdown(none)


def test_cli_writes_latest_and_timestamped_files(tmp_path, capsys):
    st, _ = scoreboard_db(tmp_path)
    st.commit()
    st.close()
    out = tmp_path / "reports"
    assert R.main(["--db", str(st.path), "--out", str(out), "--run", "live", "--tick-interval", "1"]) == 0
    names = sorted(p.name for p in out.iterdir())
    assert "latest.md" in names and "latest.json" in names
    stamped = [n for n in names if n.startswith("report-")]
    assert len(stamped) == 2 and {n.rsplit(".", 1)[1] for n in stamped} == {"md", "json"}
    assert len(stamped[0]) == len("report-YYYYMMDD-HHMM.json")
    data = json.loads((out / "latest.json").read_text())
    assert data["meta"]["run"] == "live" and row_for(data, "s1")["net_pnl"] == pytest.approx(4.56)
    assert (out / "latest.md").read_text() == (out / stamped[1]).read_text()
    assert (out / "latest.md").read_text().startswith("# Kalshi 15-minute crypto shadow-trading report")
    capsys.readouterr()

    # --stdout prints and writes nothing unless --out is given
    before = set(p.name for p in tmp_path.iterdir())
    assert R.main(["--db", str(st.path), "--stdout", "--since", "2027-01-15T08:00:00Z", "--until", "1800003600"]) == 0
    printed = capsys.readouterr().out
    assert "## 2. Strategy scoreboard" in printed and set(p.name for p in tmp_path.iterdir()) == before
    assert R.main(["--db", str(st.path), "--compare", "live", "replay:x"]) == 0
    assert "Scoreboard comparison" in capsys.readouterr().out


def test_cli_missing_database_still_writes_a_report(tmp_path, capsys):
    out = tmp_path / "reports"
    assert R.main(["--db", str(tmp_path / "nope.db"), "--out", str(out)]) == 1
    md = (out / "latest.md").read_text()
    assert "file does not exist" in md and "## 7. Caveats" in md
    assert json.loads((out / "latest.json").read_text())["scoreboard"]["rows"] == []
    assert not (tmp_path / "nope.db").exists()                    # read-only: never creates the DB


def test_report_never_writes_to_the_database(tmp_path):
    st, now = scoreboard_db(tmp_path)
    add_ticks(st, [tick_row("KXBTC15M-1", T0 + i) for i in range(300)])
    ro = reopen(st)
    before = {t: ro.query(f"SELECT count(*) FROM {t}")[0][0]
              for t in ("markets", "ticks", "orders", "fills", "strategy_versions", "heartbeats")}
    changes = ro.db.total_changes
    R.build_report(ro, "live", None, None, now=now, tick_interval=1.0)
    R.build_compare(ro, "live", "replay:x", None, None, now=now)
    assert ro.db.total_changes == changes
    assert before == {t: ro.query(f"SELECT count(*) FROM {t}")[0][0] for t in before}
    with pytest.raises(sqlite3.OperationalError):
        ro.execute("DELETE FROM fills")


def test_report_while_the_writer_is_still_open(tmp_path):
    st, now = scoreboard_db(tmp_path)
    st.commit()                                                    # writer keeps its WAL connection open
    ro = Store(st.path, readonly=True)
    rep = R.build_report(ro, "live", None, None, now=now, tick_interval=1.0)
    assert row_for(rep, "s1")["net_pnl"] == pytest.approx(4.56)
    ro.close()
    st.close()


def test_tick_queries_use_indexes_only(tmp_path):
    st, _ = health_db(tmp_path)
    ro = reopen(st)
    tf = R._ticks_from(ro)
    assert tf == "ticks INDEXED BY ticks_ts"

    def plan(sql, params=()):
        return " / ".join(r[3] for r in ro.query("EXPLAIN QUERY PLAN " + sql, params))

    counts = plan(f"SELECT CAST(ts / 86400 AS INTEGER) AS d, ticker, count(*) FROM {tf} GROUP BY d, ticker")
    assert "COVERING INDEX ticks_ts" in counts
    minute = plan(f"SELECT CAST(ts / 60 AS INTEGER) AS m, ticker, count(*), min(ts), max(ts) FROM {tf} "
                  "WHERE ts >= ? AND ts < ? GROUP BY m, ticker", (0, 1))
    assert "SEARCH ticks USING COVERING INDEX ticks_ts" in minute
    near = plan(R._NEAR_SQL, ("x", 0, "x", 0))
    assert near.count("SEARCH ticks USING PRIMARY KEY (ticker=? AND ts") == 2 and "SCAN ticks" not in near


def test_report_json_is_strict_and_survives_garbage(tmp_path):
    st, now = scoreboard_db(tmp_path)
    add_ticks(st, [tick_row("KXBTC15M-1", T0 + W - 600)])
    st.execute("UPDATE ticks SET yes_bids = 'garbage', no_bids = '[[\"x\", 1]]'")
    st.execute("UPDATE strategy_versions SET params = '{broken' WHERE version = '2'")
    o = add_order(st, T0 + W - 5, "weird", "NOT-A-MARKET", "yes", 0.5, 1, "filled", 1, {"edge": "abc", "tau": None})
    add_fill(st, o, T0 + W - 4, "weird", "NOT-A-MARKET", "yes", 0.5, 1, 0.02, "yes")
    rep = R.build_report(reopen(st), "live", None, None, now=now, tick_interval=1.0)
    text = json.dumps(rep, allow_nan=False)
    assert "NaN" not in text and "Infinity" not in text
    assert rep["scoreboard"]["integrity"]["fills_without_market"] == 1
    assert row_for(rep, "weird")["net_pnl"] == pytest.approx(0.48)
    assert "could not be rendered" not in R.render_markdown(rep)
