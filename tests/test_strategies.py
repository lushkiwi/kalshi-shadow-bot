"""Strategies, the engine, and an end-to-end synthetic run through Engine + ShadowBroker."""
from __future__ import annotations

import json
import random
import tomllib
from pathlib import Path

import pytest

from kalshi_bot.broker import ShadowBroker
from kalshi_bot.core import (Basis, Book, MarketInfo, OrderIntent, Position, Settlement, SettleWindow,
                             Spot, Strategy, Tick, Trade)
from kalshi_bot.engine import Engine
from kalshi_bot.model import floor_tick, prob_yes, taker_fee_per_contract
from kalshi_bot.store import Store
from kalshi_bot.strategies import (REQUIRED_META, FavoriteTaker, FvMaker, FvTaker, RandomTaker,
                                   build_strategies)

ROOT = Path(__file__).resolve().parent.parent
SIGMA = 8e-5


def market(ticker="KXBTC15M-T1", close_ts=900.0, strike=100.0):
    return MarketInfo(ticker=ticker, series="KXBTC15M", asset="BTC", open_ts=close_ts - 900.0,
                      close_ts=close_ts, strike=strike)


def mk_tick(tau=600.0, spot=100.0, yes_bid=0.49, yes_ask=0.51, size=500.0, m=None, sigma=None,
            spot_age=0.0, book_age=0.0, n_sources=4, window=None, basis=None, strike=100.0, trades=()):
    m = m or market(strike=strike)
    ts = m.close_ts - tau
    yes_bids = ((yes_bid, size),) if yes_bid is not None else ()
    no_bids = ((round(1.0 - yes_ask, 4), size),) if yes_ask is not None else ()
    if window is None and tau < 60:      # inside the averaging window: a flat running mean by default
        window = SettleWindow(elapsed=60.0 - tau, avg_so_far=spot, n=int(60.0 - tau) + 1)
    return Tick(ts=ts, market=m, book=Book(ts=ts - book_age, yes_bids=yes_bids, no_bids=no_bids),
                spot=Spot(ts=ts - spot_age, price=spot, n_sources=n_sources,
                          sigma={"60": SIGMA, "300": SIGMA, "1800": SIGMA} if sigma is None else sigma),
                window=window or SettleWindow(), basis=basis or Basis(bias=0.0, std=0.0003),
                trades=tuple(trades))


def pos(**kw):
    return Position(bankroll=1000.0, **kw)


def is_valid_tick(price):
    return abs(floor_tick(price) - price) < 1e-9


# ---- construction ---------------------------------------------------------------------------

def test_config_toml_builds_every_strategy_with_explicit_params():
    cfg = tomllib.loads((ROOT / "config.toml").read_text())
    strategies = build_strategies(cfg["strategy"])
    assert [(s.name, s.kind) for s in strategies] == [
        ("fv_taker", "fv_taker"), ("fv_late", "fv_taker"), ("fv_maker", "fv_maker"),
        ("ctl_random", "random_taker"), ("ctl_favorite", "favorite_taker"),
        ("ctl_fav_extreme", "favorite_taker")]
    for s, block in zip(strategies, cfg["strategy"]):
        assert isinstance(s, Strategy)
        assert s.version == block["version"]
        # every param the class knows is spelled out in config.toml, nothing is left implicit
        assert set(block["params"]) == set(s.params), s.name
        json.dumps(s.params)                                # must be storable in strategy_versions
    late = strategies[1]
    assert late.params["tau_max"] <= 90 and strategies[0].params["tau_min"] >= 60
    for s in strategies:        # conservative starting sizes: a market never risks more than 5% of bankroll
        assert s.params["max_cost_per_market"] <= 0.05 * s.params["bankroll"]


def test_build_strategies_rejects_typos_and_skips_disabled():
    assert build_strategies([{"name": "a", "kind": "fv_taker", "version": "1", "enabled": False}]) == []
    with pytest.raises(ValueError, match="unknown kind"):
        build_strategies([{"name": "a", "kind": "nope", "version": "1"}])
    with pytest.raises(ValueError, match="unknown params"):
        build_strategies([{"name": "a", "kind": "fv_taker", "version": "1", "params": {"min_egde": 0.1}}])
    with pytest.raises(ValueError, match="duplicate"):
        build_strategies([{"name": "a", "kind": "fv_taker"}, {"name": "a", "kind": "fv_maker"}])
    with pytest.raises(ValueError):
        build_strategies([{"name": "m", "kind": "fv_maker", "params": {"margin": 0.01, "inv_skew": 0.02}}])
    with pytest.raises(ValueError):
        build_strategies([{"name": "a", "kind": "fv_taker", "params": {"dof": 1.5}}])
    s = build_strategies([{"name": "a", "kind": "fv_taker", "version": 3, "params": {"min_edge": 0.05}}])[0]
    assert s.version == "3" and s.params["min_edge"] == 0.05 and s.params["tau_max"] == 840.0


# ---- fv_taker -------------------------------------------------------------------------------

HALF = {"market_weight": 0.5}     # fair value = half model, half market


def test_fv_taker_buys_the_underpriced_side():
    s = FvTaker("fv", params=HALF)
    t = mk_tick(tau=600, spot=100.2, yes_bid=0.59, yes_ask=0.61)     # model ~0.87, market 0.60
    out = s.on_tick(t, pos())
    assert len(out) == 1
    o = out[0]
    assert (o.side, o.kind, o.price) == ("yes", "taker", 0.61)
    assert set(REQUIRED_META) <= set(o.meta)
    p_model = prob_yes(100.2, 100.0, 600, SIGMA, basis_std=0.0003)
    assert o.meta["p_model"] == pytest.approx(p_model, abs=1e-5)
    assert o.meta["p"] == pytest.approx(0.5 * p_model + 0.5 * 0.60, abs=1e-5)     # shrunk to the market
    assert o.meta["p_side"] == o.meta["p"]
    assert o.meta["edge"] == pytest.approx(o.meta["p"] - 0.61 - o.meta["fee"] / o.qty, abs=1e-5)
    assert o.meta["edge"] > 0.02
    assert (o.meta["mid"], o.meta["spot"], o.meta["strike"], o.meta["sigma"], o.meta["tau"]) == (
        pytest.approx(0.60), 100.2, 100.0, pytest.approx(SIGMA), 600.0)
    assert o.qty == 25 and o.qty == int(o.qty)                       # capped by max_qty

    # mirror image: spot below the strike, NO is cheap
    s = FvTaker("fv", params=HALF)
    o = s.on_tick(mk_tick(tau=600, spot=99.8, yes_bid=0.39, yes_ask=0.41), pos())[0]
    assert (o.side, o.price) == ("no", 0.61)
    assert o.meta["p_side"] == pytest.approx(1 - o.meta["p"])
    assert o.meta["p"] < 0.5


def test_fv_taker_needs_edge_beyond_fee_and_min_edge():
    t = mk_tick(tau=600, spot=100.2, yes_bid=0.59, yes_ask=0.61)
    p_model = prob_yes(100.2, 100.0, 600, SIGMA, basis_std=0.0003)
    raw_edge = 0.5 * p_model + 0.5 * 0.60 - 0.61 - taker_fee_per_contract(0.61)
    assert FvTaker("a", params={**HALF, "min_edge": raw_edge - 0.01}).on_tick(t, pos())
    assert not FvTaker("b", params={**HALF, "min_edge": raw_edge + 0.005}).on_tick(t, pos())
    # more weight on the market shrinks the same disagreement into a smaller edge
    e50 = FvTaker("a", params=HALF).on_tick(t, pos())[0].meta["edge"]
    e75 = FvTaker("a", params={"market_weight": 0.75}).on_tick(t, pos())[0].meta["edge"]
    assert 0.02 < e75 < e50
    assert not FvTaker("c", params={"market_weight": 1.0}).on_tick(t, pos())     # pure market: never an edge
    # a market that already agrees with the model: nothing to do
    fair = round(p_model, 2)
    assert not FvTaker("d", params={"market_weight": 0.0}).on_tick(
        mk_tick(tau=600, spot=100.2, yes_bid=fair - 0.01, yes_ask=fair + 0.01), pos())


def test_fv_taker_skips_unhealthy_or_out_of_window_ticks():
    good = dict(tau=600, spot=100.2, yes_bid=0.59, yes_ask=0.61)
    assert FvTaker("x").on_tick(mk_tick(**good), pos())
    bad = [
        dict(good, strike=None),                        # strike not known yet
        dict(good, spot_age=3.5),                       # stale spot
        dict(good, book_age=3.5),                       # stale book
        dict(good, n_sources=1),                        # too few exchanges
        dict(good, sigma={}),                           # vol still warming up
        dict(good, sigma={"60": SIGMA}),                # only one minute of history
        dict(good, tau=850),                            # before tau_max
        dict(good, tau=59),                             # inside the averaging window
        dict(good, yes_bid=None),                       # one-sided book: no mid
        dict(good, yes_ask=None),
    ]
    for kw in bad:
        assert FvTaker("x").on_tick(mk_tick(**kw), pos()) == [], kw
    assert FvTaker("x").on_tick(mk_tick(**good), pos(pending_qty=5.0)) == []
    assert FvTaker("x").on_tick(mk_tick(tau=600, spot=100.6, yes_bid=0.91, yes_ask=0.93), pos()) == []  # price band


def test_fv_taker_cooldown_and_sizing_limits():
    s = FvTaker("fv", params={"cooldown": 30.0})
    m = market()
    kw = dict(spot=100.2, yes_bid=0.59, yes_ask=0.61, m=m)
    assert s.on_tick(mk_tick(tau=600, **kw), pos())
    assert s.on_tick(mk_tick(tau=590, **kw), pos()) == []            # 10s later: cooling down
    assert s.on_tick(mk_tick(tau=600, spot=100.2, yes_bid=0.59, yes_ask=0.61, m=market("OTHER")), pos())
    assert s.on_tick(mk_tick(tau=569, **kw), pos())                  # 31s later
    s.on_settle(Settlement(ts=905.0, market=m, result="yes", expiration_value=100.2))
    assert s._last_entry.keys() == {"OTHER"}

    # only $5 of room left in this market -> 7 contracts at ~0.627 all-in
    o = FvTaker("a", params=HALF).on_tick(mk_tick(tau=600, **kw), pos(cost=19.5, fees=0.5))[0]
    assert o.qty == 7
    assert FvTaker("a", params=HALF).on_tick(mk_tick(tau=600, **kw), pos(cost=24.6, fees=0.3)) == []
    # bankroll nearly all tied up elsewhere
    assert FvTaker("a", params=HALF).on_tick(mk_tick(tau=600, **kw), pos(open_cost=999.9)) == []
    # fractional Kelly: stake = kelly_fraction * edge / (1 - cost) * bankroll
    big = {**HALF, "max_qty": 1000, "max_cost_per_market": 1e6}
    base = FvTaker("a", params=big).on_tick(mk_tick(tau=600, **kw), pos())[0]
    c = 0.61 + taker_fee_per_contract(0.61)
    raw_edge = base.meta["p"] - c
    assert base.qty == int(0.10 * raw_edge / (1 - c) * 1000.0 / c)
    assert FvTaker("a", params={**big, "kelly_fraction": 0.2}).on_tick(
        mk_tick(tau=600, **kw), pos())[0].qty == pytest.approx(2 * base.qty, abs=1)
    # losses shrink the stake; gains do not grow it
    lost = FvTaker("a", params=big).on_tick(mk_tick(tau=600, **kw), pos(realized_pnl=-500.0))[0]
    won = FvTaker("a", params=big).on_tick(mk_tick(tau=600, **kw), pos(realized_pnl=500.0))[0]
    assert lost.qty == pytest.approx(base.qty / 2, abs=1) and won.qty == base.qty


def test_fv_late_uses_the_running_window_mean():
    late = FvTaker("fv_late", params={"tau_min": 5, "tau_max": 75, "price_min": 0.05, "price_max": 0.95,
                                      "market_weight": 0.0})
    # 40s into the window the mean so far is 6bp above the strike; spot has just dipped 1bp below it.
    w = SettleWindow(elapsed=40.0, avg_so_far=100.06, n=40)
    t = mk_tick(tau=20, spot=99.99, yes_bid=0.59, yes_ask=0.61, window=w)
    o = late.on_tick(t, pos())[0]
    assert o.side == "yes" and o.meta["p_model"] > 0.8
    # the same spot without the window state would look like a coin flip leaning NO
    assert prob_yes(99.99, 100.0, 20, SIGMA, basis_std=0.0003) < 0.5
    # deep in the window with no (or too few) samples the strategy stands aside
    for w in (SettleWindow(), SettleWindow(elapsed=40.0, avg_so_far=100.06, n=5)):
        fresh = FvTaker("fv_late", params=late.params)
        assert fresh.on_tick(mk_tick(tau=20, spot=99.99, yes_bid=0.59, yes_ask=0.61, window=w), pos()) == []
    # the whole-market instance never trades here
    assert FvTaker("fv").on_tick(t, pos()) == []


def test_fv_taker_slippage_limit_never_gives_up_the_min_edge():
    s = FvTaker("fv", params={**HALF, "slippage": 0.05, "min_edge": 0.02})
    o = s.on_tick(mk_tick(tau=600, spot=100.2, yes_bid=0.59, yes_ask=0.61), pos())[0]
    assert 0.61 < o.price <= 0.66 and is_valid_tick(o.price)
    assert o.meta["p"] - o.price - taker_fee_per_contract(0.61) >= 0.02 - 1e-9


# ---- fv_maker -------------------------------------------------------------------------------

PURE = {"market_weight": 0.0, "margin": 0.02, "inv_skew": 0.01}     # pure model, 2c margin


def test_fv_maker_quotes_both_sides_below_fair_value_without_crossing():
    s = FvMaker("mk", params=PURE)
    t = mk_tick(tau=600, spot=100.0, yes_bid=0.48, yes_ask=0.52)       # model: exactly 0.50
    out = s.on_tick(t, pos())
    assert {o.side for o in out} == {"yes", "no"} and all(o.kind == "maker" for o in out)
    for o in out:
        assert o.price == 0.48                    # fair 0.50 - margin 0.02, which also joins the best bid
        assert o.qty == 10 and set(REQUIRED_META) <= set(o.meta)
        assert o.meta["edge"] == pytest.approx(0.02) and o.meta["p_side"] == pytest.approx(0.5)

    # fair value well above the book: join the best bid, do not improve it
    t = mk_tick(tau=600, spot=100.2, yes_bid=0.59, yes_ask=0.61)
    quotes = {o.side: o for o in s.on_tick(t, pos())}
    assert quotes["yes"].price == 0.59
    assert quotes["no"].price < 0.39 and quotes["no"].price == floor_tick(1 - quotes["no"].meta["p"] - 0.02)
    # with improve on, step one tick ahead - but never onto the ask
    imp = FvMaker("mk2", params={**PURE, "improve": True})
    assert {o.side: o.price for o in imp.on_tick(mk_tick(tau=600, spot=100.2, yes_bid=0.57, yes_ask=0.61), pos())}["yes"] == 0.58
    assert {o.side: o.price for o in imp.on_tick(t, pos())}["yes"] == 0.60
    tight = mk_tick(tau=600, spot=100.2, yes_bid=0.60, yes_ask=0.61)
    assert {o.side: o.price for o in imp.on_tick(tight, pos())}["yes"] == 0.60


def test_fv_maker_never_crosses_and_always_keeps_its_margin():
    rng = random.Random(3)
    s = FvMaker("mk", params={"improve": True, "price_min": 0.02, "price_max": 0.98,
                              "margin": 0.02, "inv_skew": 0.01, "market_weight": 0.5})
    n_quotes = 0
    for _ in range(3000):
        bid = round(rng.uniform(0.02, 0.96), 2)
        ask = round(bid + rng.choice([0.01, 0.01, 0.02, 0.05]), 2)
        net = rng.choice([0, 0, 10, -10, 25, -25])
        p = pos(yes_qty=max(net, 0), no_qty=max(-net, 0), cost=abs(net) * 0.3)
        t = mk_tick(tau=rng.uniform(130, 830), spot=100.0 + rng.gauss(0, 0.15), yes_bid=bid, yes_ask=ask)
        for o in s.on_tick(t, p):
            n_quotes += 1
            fair = o.meta["p_side"]
            assert is_valid_tick(o.price)
            assert o.price < t.book.best_ask(o.side) - 1e-9                 # post-only
            assert o.price <= t.book.best_bid(o.side) + 0.01 + 1e-9         # at most one tick of improvement
            assert fair - o.price >= 0.02 - 0.01 - 1e-9                     # margin less the full skew
            assert o.meta["edge"] == pytest.approx(fair - o.price, abs=1e-5)
            assert o.qty >= 1 and o.qty == int(o.qty)
    assert n_quotes > 2000


def test_fv_maker_inventory_limits_and_skew():
    s = FvMaker("mk", params={"market_weight": 0.0, "max_inventory": 30, "inv_skew": 0.01, "margin": 0.03})
    wide = dict(tau=600, spot=100.0, yes_bid=0.40, yes_ask=0.60)       # fair 0.50, book out of the way
    flat = {o.side: o for o in s.on_tick(mk_tick(**wide), pos())}
    assert flat["yes"].price == 0.40 and flat["no"].price == 0.40      # joins the (wide) best bid
    s2 = FvMaker("mk", params={**s.params, "improve": True})
    # long 30 YES: no more YES bids, and the NO bid is raised by the skew to work the inventory off
    full = s.on_tick(mk_tick(**wide), pos(yes_qty=30.0, cost=12.0))
    assert [o.side for o in full] == ["no"]
    behind = dict(tau=600, spot=100.0, yes_bid=0.49, yes_ask=0.51)     # book tighter than our margin
    q0 = {o.side: o.price for o in s2.on_tick(mk_tick(**behind), pos())}
    q15 = {o.side: o.price for o in s2.on_tick(mk_tick(**behind), pos(yes_qty=15.0, cost=6.0))}
    q30 = {o.side: o.price for o in s2.on_tick(mk_tick(**behind), pos(yes_qty=30.0, cost=12.0))}
    assert q0 == {"yes": 0.47, "no": 0.47}
    assert q15["yes"] < q0["yes"] and q15["no"] >= q0["no"]            # 0.5c skew, floored to the tick
    assert q30 == {"no": 0.48}
    # quote size shrinks to the room left under max_inventory and the market budget
    near = {o.side: o.qty for o in s.on_tick(mk_tick(**wide), pos(yes_qty=26.0, cost=10.0))}
    assert near == {"yes": 4, "no": 10}
    tight_budget = s.on_tick(mk_tick(**wide), pos(yes_qty=5.0, cost=23.5))
    assert sum(o.qty * o.price for o in tight_budget) <= 1.5 + 1e-9


def test_fv_maker_pulls_quotes_when_inputs_are_stale_or_outside_its_window():
    s = FvMaker("mk")
    ok = dict(tau=600, spot=100.0, yes_bid=0.48, yes_ask=0.52)
    assert len(s.on_tick(mk_tick(**ok), pos())) == 2
    for kw in (dict(ok, spot_age=4.0), dict(ok, book_age=4.0), dict(ok, n_sources=1), dict(ok, sigma={}),
               dict(ok, strike=None), dict(ok, tau=100), dict(ok, tau=860), dict(ok, yes_bid=None)):
        assert s.on_tick(mk_tick(**kw), pos()) == [], kw      # an empty quote set = cancel everything


def test_fv_maker_keeps_queue_position_inside_the_requote_band():
    s = FvMaker("mk", params=PURE)
    resting = (("yes", 0.47, 10.0), ("no", 0.47, 10.0))
    # fair 0.50 -> target 0.48; we already rest at 0.47 (1c away, still has its margin): stay put
    t = mk_tick(tau=600, spot=100.0, yes_bid=0.48, yes_ask=0.52)
    assert {o.price for o in s.on_tick(t, pos(resting=resting))} == {0.47}
    # fair value drops so 0.47 no longer has the margin on YES: that side moves down at once
    t = mk_tick(tau=600, spot=99.9, yes_bid=0.30, yes_ask=0.70)
    q = {o.side: o.price for o in s.on_tick(t, pos(resting=resting))}
    assert q["yes"] < 0.47 and q["yes"] <= q_fair(t, s) - 0.02 + 1e-9
    # target far above the old price: follow it
    t = mk_tick(tau=600, spot=100.0, yes_bid=0.48, yes_ask=0.52)
    assert {o.price for o in s.on_tick(t, pos(resting=(("yes", 0.44, 10.0), ("no", 0.44, 10.0))))} == {0.48}


def q_fair(t, s):
    return prob_yes(t.spot.price, t.market.strike, t.tau, SIGMA, basis_std=t.basis.std)


# ---- controls -------------------------------------------------------------------------------

def run_market(strategy, m, step=1.0, **tick_kw):
    """Feed one full market at `step` seconds per tick; return [(tau, intent), ...]."""
    out = []
    tau = 900.0
    while tau > 0:
        for o in strategy.on_tick(mk_tick(tau=tau, m=m, **tick_kw), pos()):
            out.append((tau, o))
        tau -= step
    return out


def test_random_taker_is_deterministic_and_trades_a_fixed_number_of_times():
    params = {"entries_per_market": 3, "qty": 5.0, "seed": 11}
    runs = []
    for _ in range(2):
        s = RandomTaker("ctl", params=params)
        got = []
        for i in range(30):
            got += [(i, tau, o.side, o.price, o.qty) for tau, o in run_market(s, market(f"M{i}", close_ts=900.0 * (i + 1)))]
        runs.append(got)
    assert runs[0] == runs[1]                                   # same stream -> same orders
    got = runs[0]
    assert len(got) == 90                                       # exactly 3 per market
    sides = [g[2] for g in got]
    assert 25 <= sides.count("yes") <= 65                       # a coin, not a constant
    assert all(30 <= tau <= 870 for _, tau, *_ in got)
    assert len({round(tau) for _, tau, *_ in got}) > 60         # times differ across markets
    assert all(price == (0.51 if side in ("yes", "no") else None) and qty == 5.0 for _, _, side, price, qty in got)
    other_seed = RandomTaker("ctl", params={**params, "seed": 12})
    assert [(tau, o.side) for tau, o in run_market(other_seed, market("M0"))] != [(g[1], g[2]) for g in got if g[0] == 0]
    other_name = RandomTaker("ctl_b", params=params)
    assert [(tau, o.side) for tau, o in run_market(other_name, market("M0"))] != [(g[1], g[2]) for g in got if g[0] == 0]


def test_random_taker_meta_gating_and_late_start():
    s = RandomTaker("ctl", params={"entries_per_market": 4})
    got = run_market(s, market("M0"), step=3.0)                 # coarser ticks: still 4 entries
    assert len(got) == 4
    for _, o in got:
        assert set(REQUIRED_META) <= set(o.meta) and o.kind == "taker"
        assert o.meta["edge"] < 0                               # at a fair mid it pays spread + fee
    # unhealthy inputs delay an entry instead of dropping it; nothing fires without a model signal
    s = RandomTaker("ctl", params={"entries_per_market": 4})
    assert run_market(s, market("M0"), sigma={}) == []
    # first seen mid-market: entries scheduled earlier are skipped, not fired in a burst
    s = RandomTaker("ctl", params={"entries_per_market": 40})
    first = s.on_tick(mk_tick(tau=300, m=market("M0")), pos())
    assert len(first) <= 1
    later = [o for tau in range(299, 0, -1) for o in s.on_tick(mk_tick(tau=float(tau), m=market("M0")), pos())]
    assert 5 <= len(first) + len(later) <= 25                   # about 40 * 270/840, not 40
    # while an order is pending the next entry waits
    s = RandomTaker("ctl", params={"entries_per_market": 40})
    assert all(s.on_tick(mk_tick(tau=float(tau), m=market("M0")), pos(pending_qty=1.0)) == []
               for tau in range(900, 800, -1))
    s.on_settle(Settlement(ts=1.0, market=market("M0"), result="yes", expiration_value=None))
    assert s._plan == {}


def test_favorite_taker_buys_the_favourite_in_its_band_once():
    s = FavoriteTaker("fav")
    m = market()
    assert s.on_tick(mk_tick(tau=400, m=m, spot=100.5, yes_bid=0.90, yes_ask=0.91), pos()) == []   # too early
    assert s.on_tick(mk_tick(tau=200, m=m, spot=100.1, yes_bid=0.70, yes_ask=0.72), pos()) == []   # below the band
    assert s.on_tick(mk_tick(tau=200, m=m, spot=100.9, yes_bid=0.975, yes_ask=0.98), pos()) == []  # above the band
    out = s.on_tick(mk_tick(tau=200, m=m, spot=100.5, yes_bid=0.90, yes_ask=0.91), pos())
    assert len(out) == 1
    o = out[0]
    assert (o.side, o.kind, o.price, o.qty) == ("yes", "taker", 0.91, 10.0)
    assert set(REQUIRED_META) <= set(o.meta) and o.meta["p_side"] == o.meta["p"]
    assert s.on_tick(mk_tick(tau=120, m=m, spot=100.5, yes_bid=0.90, yes_ask=0.91), pos()) == []   # once per market
    # the favourite can be NO
    o = s.on_tick(mk_tick(tau=200, m=market("M2"), spot=99.5, yes_bid=0.08, yes_ask=0.09), pos())[0]
    assert (o.side, o.price) == ("no", 0.92) and o.meta["p_side"] == pytest.approx(1 - o.meta["p"])
    assert s.on_tick(mk_tick(tau=30, m=market("M3"), spot=100.5, yes_bid=0.90, yes_ask=0.91), pos()) == []
    # after a restart the position (not memory) stops a second entry
    fresh = FavoriteTaker("fav")
    assert fresh.on_tick(mk_tick(tau=200, m=m, spot=100.5, yes_bid=0.90, yes_ask=0.91), pos(n_fills=1)) == []
    assert fresh.on_tick(mk_tick(tau=200, m=m, spot=100.5, yes_bid=0.90, yes_ask=0.91, spot_age=10), pos()) == []


# ---- engine ---------------------------------------------------------------------------------

class Boom:
    kind = "boom"
    version = "1"

    def __init__(self, name, fail_after=0):
        self.name, self.params, self.calls, self.fail_after = name, {}, 0, fail_after

    def on_tick(self, tick, pos):
        self.calls += 1
        if self.calls > self.fail_after:
            raise RuntimeError("boom")
        return [OrderIntent("yes", "maker", 0.45, 5.0)]

    def on_settle(self, s):
        raise RuntimeError("boom on settle")


class Recorder:
    kind = "rec"
    version = "1"

    def __init__(self, name):
        self.name, self.params, self.ticks, self.settles, self.positions = name, {}, 0, 0, []

    def on_tick(self, tick, pos):
        self.ticks += 1
        self.positions.append(pos)
        return [OrderIntent("yes", "taker", 0.51, 2.0, meta={"p": 0.6})] if self.ticks == 1 else []

    def on_settle(self, s):
        self.settles += 1


def test_engine_isolates_failing_strategies(tmp_path, caplog):
    store = Store(tmp_path / "e.db")
    broker = ShadowBroker(store, {"latency": 1.0})
    boom, rec = Boom("boom", fail_after=1), Recorder("rec")
    eng = Engine([boom, rec], broker)
    m = market()
    with caplog.at_level("ERROR"):
        eng.handle(mk_tick(tau=600, m=m))
        assert broker.position("boom", m.ticker).resting == (("yes", 0.45, 5.0),)
        for tau in (599, 598, 597):
            eng.handle(mk_tick(tau=tau, m=m))
        eng.handle(Settlement(ts=905.0, market=m, result="yes", expiration_value=100.1))
    assert eng.error_counts() == {"boom": 4, "rec": 0, "_broker": 0}       # 3 ticks + 1 settle
    assert rec.ticks == 4 and rec.settles == 1                              # the other strategy never noticed
    assert eng.n_ticks == 4 and eng.n_settlements == 1 and eng.intents == {"boom": 1, "rec": 1}
    assert "Traceback" in caplog.text and "RuntimeError: boom" in caplog.text
    # the failing strategy's quote was pulled rather than left resting
    assert broker.position("boom", m.ticker).resting == ()
    # broker ran before the strategy on each tick: the fill from tick 1 is visible on tick 2
    assert [p.yes_qty for p in rec.positions] == [0, 2.0, 2.0, 2.0]
    assert [p.pending_qty for p in rec.positions] == [0, 0, 0, 0]
    assert broker.position("rec", m.ticker).realized_pnl == pytest.approx(2 - 2 * 0.51 - 0.04)
    with pytest.raises(TypeError):
        eng.handle("not an event")
    assert {r["strategy"] for r in store.query("SELECT strategy FROM strategy_versions")} == {"boom", "rec"}
    store.close()


def test_engine_survives_a_broken_broker(tmp_path):
    class BadBroker:
        def register(self, s): pass
        def on_tick(self, t): raise RuntimeError("db gone")
        def position(self, name, ticker): return Position()
        def submit(self, s, t, intents): pass
        def on_settle(self, s): raise RuntimeError("db gone")
        def flush(self): pass

    rec = Recorder("rec")
    eng = Engine([rec], BadBroker())
    eng.handle(mk_tick(tau=600))
    eng.handle(Settlement(ts=905.0, market=market(), result="yes", expiration_value=None))
    assert eng.errors["_broker"] == 2 and rec.ticks == 1 and rec.settles == 1


# ---- end to end -----------------------------------------------------------------------------

HALF_SPREAD = 0.01


def synth_events(n_markets, seed, tick_dt=3, shrink=0.7, size=500.0, trade_size=20.0):
    """A synthetic world where the true probability is known.

    Spot is a driftless random walk with vol SIGMA at 1s steps; the outcome is the mean of the
    last 60 one-second prints against the strike. The market's mid UNDER-reacts: it sits at
    0.5 + shrink * (p_true - 0.5), with a 2c spread. So a strategy that knows p_true has a real
    edge buying favourites, while a coin-flip buyer pays half the spread plus the fee on average
    (the mispricing cancels across sides).
    """
    rng = random.Random(seed)
    for i in range(n_markets):
        open_ts = 900.0 * i
        m = MarketInfo(ticker=f"KXBTC15M-S{i:04d}", series="KXBTC15M", asset="BTC", open_ts=open_ts,
                       close_ts=open_ts + 900.0, strike=100.0)
        s = 100.0 * (1.0 + rng.gauss(0.0, 0.0004))
        path = [s]
        for _ in range(900):
            s *= 1.0 + SIGMA * rng.gauss(0.0, 1.0)
            path.append(s)
        for j in range(0, 900, tick_dt):
            ts = open_ts + j
            tau = 900.0 - j
            if tau < 60:
                seen = path[840:j + 1]
                window = SettleWindow(elapsed=60.0 - tau, avg_so_far=sum(seen) / len(seen), n=len(seen))
            else:
                window = SettleWindow()
            p_true = prob_yes(path[j], 100.0, tau, SIGMA, avg_so_far=window.avg_so_far, dof=None, clamp=1e-4)
            mid = min(0.97, max(0.03, round(0.5 + shrink * (p_true - 0.5), 2)))
            yes_bid, yes_ask = round(mid - HALF_SPREAD, 2), round(mid + HALF_SPREAD, 2)
            taker_side = "yes" if rng.random() < 0.5 else "no"
            trades = (Trade(ts=ts - 0.5, yes_price=yes_ask if taker_side == "yes" else yes_bid,
                            count=trade_size, taker_side=taker_side),)
            yield Tick(ts=ts, market=m,
                       book=Book(ts=ts, yes_bids=((yes_bid, size),), no_bids=((round(1 - yes_ask, 2), size),)),
                       spot=Spot(ts=ts, price=path[j], n_sources=4, sigma={"60": SIGMA, "300": SIGMA}),
                       window=window, basis=Basis(bias=0.0, std=0.0), trades=trades)
        final = sum(path[840:900]) / 60.0
        yield Settlement(ts=open_ts + 905.0, market=m, result="yes" if final >= 100.0 else "no",
                         expiration_value=final, our_value=final)


ROOMY = {"bankroll": 1e6, "max_cost_per_market": 1e4, "basis_std_floor": 0.0, "dof": 0}


def synth_strategies(coin_entries=40):
    return build_strategies([
        # knows the true model: no shrink to the (biased) market, normal tails, true vol
        {"name": "edge", "kind": "fv_taker", "version": "t",
         "params": {**ROOMY, "market_weight": 0.0, "min_edge": 0.03, "cooldown": 45.0,
                    "kelly_fraction": 1.0, "max_qty": 20, "tau_min": 60, "tau_max": 840}},
        {"name": "coin", "kind": "random_taker", "version": "t",
         "params": {**ROOMY, "entries_per_market": coin_entries, "qty": 10.0, "seed": 5}},
        {"name": "quoter", "kind": "fv_maker", "version": "t",
         "params": {**ROOMY, "market_weight": 0.0}},
    ])


def run_synthetic(db_path, n_markets, seed, shrink=0.7, strategies=None, run="replay:test"):
    store = Store(db_path)
    broker = ShadowBroker(store, {"latency": 1.0, "participation": 0.25}, run=run)
    eng = Engine(strategies or synth_strategies(), broker)
    for ev in synth_events(n_markets, seed, shrink=shrink):
        eng.handle(ev)
    eng.flush()
    return store, broker, eng


def fill_stats(store):
    return {r["strategy"]: r for r in store.query(
        "SELECT strategy, COUNT(*) AS n, COUNT(DISTINCT ticker) AS markets, SUM(qty) AS qty, SUM(pnl) AS pnl, "
        "SUM(fee) AS fee, SUM(price * qty) AS cost, SUM(payout) AS payout "
        "FROM fills WHERE run = 'replay:test' GROUP BY strategy")}


def test_end_to_end_known_edge_makes_money(tmp_path):
    n_markets = 300
    store, broker, eng = run_synthetic(tmp_path / "e2e.db", n_markets=n_markets, seed=42)
    assert eng.error_counts() == {"edge": 0, "coin": 0, "quoter": 0, "_broker": 0}
    assert eng.n_settlements == n_markets and eng.n_ticks == n_markets * 300

    stats = fill_stats(store)
    summary = broker.summary()
    for name, r in stats.items():
        # the database and the in-memory books agree, and P&L is payout - cost - fees
        assert summary[name]["realized_pnl"] == pytest.approx(r["pnl"], abs=1e-6)
        assert r["pnl"] == pytest.approx(r["payout"] - r["cost"] - r["fee"], abs=1e-6)
        assert summary[name]["open_cost"] == pytest.approx(0.0, abs=1e-6)
        assert summary[name]["rejected"] == 0

    # 1. the strategy with a real, known edge makes money, clearly
    edge = stats["edge"]
    assert edge["n"] > 500 and edge["markets"] > 100
    edge_pc = edge["pnl"] / edge["qty"]
    assert edge["pnl"] > 0 and edge_pc > 0.03                 # it only enters with 3c of edge or more
    se = 0.5 / (edge["markets"] ** 0.5)                       # fills in one market share one outcome
    assert edge_pc > 2.0 * se

    # 2. the coin flip, in the same world, loses money and does far worse than the edge strategy
    coin = stats["coin"]
    coin_pc = coin["pnl"] / coin["qty"]
    assert coin["n"] > 5000 and coin_pc < -0.01 and coin_pc < edge_pc - 0.05

    # 3. the latency rule bites: a share of taker orders miss because the ask moved before the fill
    by_status = {(r["strategy"], r["status"]): r["n"] for r in store.query(
        "SELECT strategy, status, COUNT(*) AS n FROM orders WHERE run = 'replay:test' GROUP BY strategy, status")}
    assert {k[1] for k in by_status} <= {"filled", "partial", "missed", "cancelled"}   # nothing left open
    coin_orders = sum(n for (s, _), n in by_status.items() if s == "coin")
    assert 0.05 < by_status[("coin", "missed")] / coin_orders < 0.6
    assert by_status[("edge", "missed")] > 0

    # 4. every fill is settled, attributed and tied to an order; every order carries the report keys
    assert store.query("SELECT COUNT(*) AS n FROM fills WHERE result IS NULL OR pnl IS NULL")[0]["n"] == 0
    assert store.query("SELECT COUNT(*) AS n FROM fills f LEFT JOIN orders o ON o.id = f.order_id "
                       "WHERE o.id IS NULL OR o.strategy != f.strategy OR o.ticker != f.ticker "
                       "OR o.side != f.side OR f.price > o.price + 1e-9")[0]["n"] == 0
    assert store.query("SELECT COUNT(*) AS n FROM orders o LEFT JOIN "
                       "(SELECT order_id, SUM(qty) AS q FROM fills GROUP BY order_id) f ON f.order_id = o.id "
                       "WHERE ABS(o.filled_qty - COALESCE(f.q, 0)) > 0.011")[0]["n"] == 0
    for r in store.query("SELECT strategy, version, meta, ts, closed_ts FROM orders WHERE id % 37 = 0"):
        meta = json.loads(r["meta"])
        assert set(REQUIRED_META) <= set(meta), (r["strategy"], meta)
        assert all(meta[k] is not None for k in REQUIRED_META)
        assert r["version"] == "t" and r["closed_ts"] >= r["ts"]
    # the maker traded too (fee-free), including fills from the crossed-book rule
    assert stats["quoter"]["n"] > 50 and stats["quoter"]["fee"] == 0
    assert store.query("SELECT COUNT(*) AS n FROM orders WHERE strategy = 'quoter' "
                       "AND meta LIKE '%cross_filled%'")[0]["n"] > 0
    assert len(store.query("SELECT * FROM strategy_versions")) == 3
    store.close()


def test_end_to_end_coin_flip_pays_half_spread_plus_fee_and_no_edge_means_no_trades(tmp_path):
    # An efficient market (mid = true probability): nobody has an edge. The coin flip should lose
    # half the spread plus the fee per contract, and the model taker should find nothing to do.
    strategies = [s for s in synth_strategies(coin_entries=60) if s.name != "quoter"]
    store, broker, eng = run_synthetic(tmp_path / "eff.db", n_markets=400, seed=7, shrink=1.0,
                                       strategies=strategies)
    assert eng.error_counts() == {"edge": 0, "coin": 0, "_broker": 0}
    stats = fill_stats(store)
    assert "edge" not in stats and eng.intents["edge"] == 0

    coin = stats["coin"]
    assert coin["n"] > 9000
    fee_pc = coin["fee"] / coin["qty"]
    assert 0.010 < fee_pc < 0.0185                            # 7% * p * (1 - p), rounded up per order
    coin_pc = coin["pnl"] / coin["qty"]
    expected = -(HALF_SPREAD + fee_pc)
    se = 0.5 / (coin["n"] ** 0.5)
    assert 3 * se < 0.016
    assert coin_pc == pytest.approx(expected, abs=3 * se)
    assert coin_pc < -0.01
    assert broker.summary()["coin"]["realized_pnl"] == pytest.approx(coin["pnl"], abs=1e-6)
    store.close()


def test_end_to_end_replay_is_reproducible(tmp_path):
    def snapshot(path):
        store, _, _ = run_synthetic(path, n_markets=12, seed=9)
        orders = [tuple(r) for r in store.query(
            "SELECT ts, strategy, ticker, side, kind, price, qty, status, filled_qty, meta FROM orders ORDER BY id")]
        fills = [tuple(r) for r in store.query(
            "SELECT ts, strategy, ticker, side, price, qty, fee, result, pnl FROM fills ORDER BY id")]
        store.close()
        return orders, fills

    a, b = snapshot(tmp_path / "a.db"), snapshot(tmp_path / "b.db")
    assert a == b and len(a[0]) > 200 and len(a[1]) > 100
