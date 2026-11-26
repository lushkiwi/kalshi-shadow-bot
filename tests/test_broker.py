"""Shadow broker: the fill model, limits, persistence and restart recovery."""
from __future__ import annotations

import json

import pytest

from kalshi_bot.broker import ShadowBroker
from kalshi_bot.core import (Basis, Book, MarketInfo, OrderIntent, Settlement, SettleWindow, Spot,
                             Tick, Trade, maker_fee, taker_fee)
from kalshi_bot.store import Store

CFG = {"latency": 1.0, "bankroll": 1000.0, "max_cost_per_market": 50.0, "participation": 0.25}


class Dummy:
    kind = "dummy"

    def __init__(self, name="s1", version="1", **params):
        self.name, self.version, self.params = name, version, params

    def on_tick(self, tick, pos):
        return []

    def on_settle(self, s):
        pass


def market(ticker="KXBTC15M-T1", close_ts=900.0, fee_type="quadratic", strike=100.0):
    return MarketInfo(ticker=ticker, series="KXBTC15M", asset="BTC", open_ts=close_ts - 900.0,
                      close_ts=close_ts, strike=strike, fee_type=fee_type)


def tick(ts, yes_bids=((0.49, 100.0),), no_bids=((0.49, 100.0),), book_ts=None, trades=(), m=None):
    """Default book: YES bid 0.49 / YES ask 0.51 (NO bid 0.49)."""
    return Tick(ts=ts, market=m or market(),
                book=Book(ts=ts if book_ts is None else book_ts, yes_bids=tuple(yes_bids),
                          no_bids=tuple(no_bids)),
                spot=Spot(ts=ts, price=100.0, n_sources=4, sigma={"300": 8e-5}),
                window=SettleWindow(), basis=Basis(), trades=tuple(trades))


def taker(side="yes", price=0.51, qty=10.0, **meta):
    return OrderIntent(side=side, kind="taker", price=price, qty=qty, reason="t", meta=meta)


def maker(side="yes", price=0.49, qty=10.0):
    return OrderIntent(side=side, kind="maker", price=price, qty=qty, reason="m")


def sold_yes(ts, yes_price, count):
    """A print where the taker SOLD yes (bought no): it hits resting YES bids."""
    return Trade(ts=ts, yes_price=yes_price, count=count, taker_side="no")


@pytest.fixture
def store(tmp_path):
    s = Store(tmp_path / "t.db")
    yield s
    s.close()


@pytest.fixture
def setup(store):
    b = ShadowBroker(store, CFG, run="live")
    s = Dummy()
    b.register(s)
    return b, s, store


def orders(store, **where):
    sql = "SELECT * FROM orders"
    if where:
        sql += " WHERE " + " AND ".join(f"{k} = ?" for k in where)
    return store.query(sql + " ORDER BY id", tuple(where.values()))


def fills(store):
    return store.query("SELECT * FROM fills ORDER BY id")


# ---- takers ---------------------------------------------------------------------------------

def test_register_writes_strategy_version_once(setup):
    b, s, store = setup
    b.register(s)
    rows = store.query("SELECT * FROM strategy_versions")
    assert len(rows) == 1
    assert (rows[0]["strategy"], rows[0]["version"], rows[0]["kind"]) == ("s1", "1", "dummy")
    assert b.position("s1", "X").bankroll == 1000.0
    s2 = Dummy("s2", bankroll=250.0, max_cost_per_market=5.0)
    b.register(s2)
    assert b.position("s2", "X").bankroll == 250.0
    assert json.loads(store.query("SELECT params FROM strategy_versions WHERE strategy='s2'")[0]["params"]) \
        == {"bankroll": 250.0, "max_cost_per_market": 5.0}
    with pytest.raises(KeyError):
        b.submit(Dummy("ghost"), tick(1.0), [taker()])


def test_taker_never_fills_on_the_decision_book_and_waits_for_latency(setup):
    b, s, store = setup
    t0 = tick(100.0)
    b.on_tick(t0)
    b.submit(s, t0, [taker(qty=10)])
    assert b.position("s1", t0.market.ticker).pending_qty == 10
    assert orders(store)[0]["status"] == "pending"

    b.on_tick(tick(100.5))                       # fresh book, but only 0.5s after the decision
    assert not fills(store)
    b.on_tick(tick(101.5, book_ts=100.0))        # late enough, but it is still the decision book
    assert not fills(store)
    b.on_tick(tick(101.6, book_ts=100.9))        # a newer book that predates decision + latency
    assert not fills(store)
    assert b.position("s1", t0.market.ticker).pending_qty == 10

    b.on_tick(tick(102.0, book_ts=101.0))        # first book at or after decision + latency
    f = fills(store)
    assert len(f) == 1 and f[0]["qty"] == 10 and f[0]["price"] == pytest.approx(0.51)
    assert f[0]["ts"] == 102.0 and f[0]["kind"] == "taker" and f[0]["order_id"] == orders(store)[0]["id"]
    o = orders(store)[0]
    assert (o["status"], o["filled_qty"], o["closed_ts"]) == ("filled", 10, 102.0)
    pos = b.position("s1", t0.market.ticker)
    assert pos.yes_qty == 10 and pos.pending_qty == 0 and pos.n_fills == 1 and pos.last_fill_ts == 102.0


def test_taker_fills_at_the_new_books_prices_not_the_decision_price(setup):
    b, s, store = setup
    t0 = tick(100.0)
    b.submit(s, t0, [taker(price=0.51, qty=10)])
    b.on_tick(tick(101.0, no_bids=((0.52, 100.0),)))     # YES ask improved to 0.48
    assert fills(store)[0]["price"] == pytest.approx(0.48)


def test_depth_walk_participation_cap_and_fee_per_level(setup):
    b, s, store = setup
    t0 = tick(100.0)
    b.submit(s, t0, [taker(price=0.51, qty=30)])
    # YES asks: 0.50 x 40, 0.51 x 100, 0.55 x 1000 -> at 25% participation 10 and 25 are takeable
    deep = (((0.50, 40.0), (0.49, 100.0), (0.45, 1000.0)))
    b.on_tick(tick(101.0, no_bids=deep))
    f = fills(store)[0]
    assert f["qty"] == pytest.approx(30.0)
    assert f["price"] == pytest.approx((10 * 0.50 + 20 * 0.51) / 30)
    assert f["fee"] == pytest.approx(taker_fee(0.50, 10) + taker_fee(0.51, 20))
    assert f["fee"] == pytest.approx(0.18 + 0.35)       # 17.5c and 34.986c, each rounded up
    assert orders(store)[0]["status"] == "filled"
    pos = b.position("s1", t0.market.ticker)
    assert pos.cost == pytest.approx(15.2) and pos.fees == pytest.approx(0.53)
    assert pos.open_cost == pytest.approx(15.73)


def test_participation_cap_leaves_a_partial_and_the_rest_is_gone(setup):
    b, s, store = setup
    t0 = tick(100.0)
    b.submit(s, t0, [taker(price=0.51, qty=50)])
    deep = (((0.50, 40.0), (0.49, 100.0), (0.45, 1000.0)))
    b.on_tick(tick(101.0, no_bids=deep))
    o = orders(store)[0]
    assert (o["status"], o["filled_qty"]) == ("partial", 35.0)      # 10 + 25, never the 0.55 level
    b.on_tick(tick(102.0, no_bids=deep))                             # IOC: no second bite
    assert len(fills(store)) == 1
    assert b.position("s1", t0.market.ticker).pending_qty == 0


def test_ioc_miss_is_recorded_and_not_retried(setup):
    b, s, store = setup
    t0 = tick(100.0)
    b.submit(s, t0, [taker(price=0.51, qty=10, p=0.6)])
    b.on_tick(tick(101.0, no_bids=((0.48, 100.0),)))      # YES ask moved up to 0.52
    o = orders(store)[0]
    assert (o["status"], o["filled_qty"], o["closed_ts"]) == ("missed", 0, 101.0)
    meta = json.loads(o["meta"])
    assert meta["fill_ask"] == pytest.approx(0.52) and meta["fill_delay"] == 1.0 and meta["p"] == 0.6
    b.on_tick(tick(102.0))                                # ask is back at 0.51: too late
    assert not fills(store)
    assert b.position("s1", t0.market.ticker).yes_qty == 0


def test_empty_book_side_is_a_miss(setup):
    b, s, store = setup
    b.submit(s, tick(100.0), [taker()])
    b.on_tick(tick(101.0, no_bids=()))
    assert orders(store)[0]["status"] == "missed"


def test_pending_taker_cancelled_at_close_and_on_data_gap(setup):
    b, s, store = setup
    t0 = tick(100.0)
    b.submit(s, t0, [taker()])
    b.on_tick(tick(110.0, book_ts=100.0))                 # feed stalled: no book newer than the decision
    o = orders(store)[0]
    assert o["status"] == "cancelled" and json.loads(o["meta"])["broker_note"] == "no_fresh_book"

    b.submit(s, tick(200.0), [taker()])
    b.on_tick(tick(207.0))                                # a fresh book, but 6s after decision + latency
    assert orders(store)[1]["status"] == "cancelled"

    m2 = market("KXBTC15M-T2", close_ts=300.0)
    b.submit(s, tick(298.5, m=m2), [taker()])
    b.on_tick(tick(300.0, m=m2))                          # the market closed before it could fill
    o = orders(store)[2]
    assert o["status"] == "cancelled" and json.loads(o["meta"])["broker_note"] == "market_closed"
    assert not fills(store)


def test_no_orders_after_close_or_too_late_to_arrive(setup):
    b, s, store = setup
    m = market(close_ts=300.0)
    b.submit(s, tick(300.0, m=m), [taker(), maker()])     # at the close
    b.submit(s, tick(301.0, m=m), [taker()])              # after it
    b.submit(s, tick(299.5, m=m), [taker()])              # would land after the close (1s latency)
    assert not orders(store)
    assert b.rejected["s1"] == 4
    b.submit(s, tick(1.0), [OrderIntent("yes", "taker", 1.2, 5), OrderIntent("yes", "taker", 0.5, 0.0)])
    assert not orders(store) and b.rejected["s1"] == 6


def test_order_meta_gets_tau_mid_spot_and_keeps_strategy_values(setup):
    b, s, store = setup
    b.submit(s, tick(100.0), [taker(p=0.61, edge=0.03, tau=123.0)])
    o = orders(store)[0]
    meta = json.loads(o["meta"])
    assert meta["tau"] == 123.0                       # the strategy's own value wins
    assert meta["mid"] == pytest.approx(0.50) and meta["spot"] == 100.0 and meta["p"] == 0.61
    assert (o["run"], o["strategy"], o["version"], o["kind"], o["reason"]) == ("live", "s1", "1", "taker", "t")
    b.submit(s, tick(101.0), [OrderIntent("no", "taker", 0.51, 1.0)])
    meta = json.loads(orders(store)[1]["meta"])
    assert meta == {"tau": 799.0, "mid": pytest.approx(0.50), "spot": 100.0}


# ---- limits ---------------------------------------------------------------------------------

def test_max_cost_per_market_clips_then_rejects(store):
    b = ShadowBroker(store, CFG)
    s = Dummy(max_cost_per_market=10.0)
    b.register(s)
    big = ((0.49, 10000.0),)
    t0 = tick(100.0, no_bids=big)
    b.submit(s, t0, [taker(price=0.51, qty=100)])
    o = orders(store)[0]
    assert o["qty"] < 100 and o["qty"] * 0.51 + taker_fee(0.51, o["qty"]) <= 10.0 + 1e-9
    assert o["qty"] == 18                                  # whole contracts were asked for
    b2 = ShadowBroker(store, CFG, run="replay:frac")
    b2.register(s)
    b2.submit(s, t0, [taker(price=0.51, qty=99.5)])       # fractional request: clipped to 0.01
    frac = orders(store, run="replay:frac")[0]["qty"]
    assert frac == pytest.approx(18.94, abs=0.03) and frac * 0.51 + taker_fee(0.51, frac) <= 10.0 + 1e-9
    b.submit(s, t0, [taker(price=0.51, qty=100)])         # the first order already reserves the room
    assert len(orders(store, run="live")) == 1 and b.rejected["s1"] == 1
    b.on_tick(tick(101.0, no_bids=big))
    pos = b.position("s1", t0.market.ticker)
    assert pos.yes_qty == 18 and pos.cost + pos.fees <= 10.0 + 1e-9
    b.submit(s, tick(102.0, no_bids=big), [taker(price=0.51, qty=5)])
    assert len(orders(store, run="live")) == 1            # market is full
    # another market is unaffected
    m2 = market("KXBTC15M-T2")
    b.submit(s, tick(102.0, no_bids=big, m=m2), [taker(price=0.51, qty=5)])
    assert len(orders(store, run="live")) == 2


def test_bankroll_limit_spans_markets_and_shrinks_with_losses(store):
    b = ShadowBroker(store, CFG)
    s = Dummy(bankroll=20.0, max_cost_per_market=15.0)
    b.register(s)
    big = ((0.49, 10000.0),)
    m1, m2, m3 = market("M1"), market("M2"), market("M3")
    b.submit(s, tick(100.0, no_bids=big, m=m1), [taker(qty=25)])       # ~$13.2
    b.on_tick(tick(101.0, no_bids=big, m=m1))
    b.submit(s, tick(101.0, no_bids=big, m=m2), [taker(qty=25)])       # only ~$6.8 left
    b.on_tick(tick(102.0, no_bids=big, m=m2))
    p1, p2 = b.position("s1", "M1"), b.position("s1", "M2")
    assert p1.cost + p1.fees == pytest.approx(25 * 0.51 + taker_fee(0.51, 25))
    assert p2.yes_qty < 25
    assert p2.open_cost == pytest.approx(p1.cost + p1.fees + p2.cost + p2.fees)
    assert p2.open_cost <= 20.0 + 1e-9
    b.submit(s, tick(102.0, no_bids=big, m=m3), [taker(qty=25)])
    assert len(orders(store)) == 2                                     # nothing left to commit
    # lose both: realized P&L is negative, so capacity stays reduced after settlement
    b.on_settle(Settlement(ts=901.0, market=m1, result="no", expiration_value=99.0))
    b.on_settle(Settlement(ts=901.0, market=m2, result="no", expiration_value=99.0))
    pos = b.position("s1", "M3")
    assert pos.open_cost == 0 and pos.realized_pnl == pytest.approx(-p2.open_cost)
    b.submit(s, tick(902.0, no_bids=big, m=market("M4", close_ts=1800.0)), [taker(qty=25)])
    assert len(orders(store)) == 2 and b.rejected["s1"] == 2          # the bankroll is gone


def test_resting_quotes_count_against_limits(store):
    b = ShadowBroker(store, CFG)
    s = Dummy(max_cost_per_market=10.0)
    b.register(s)
    t0 = tick(100.0)
    b.submit(s, t0, [maker("yes", 0.49, 15), maker("no", 0.49, 15)])
    pos = b.position("s1", t0.market.ticker)
    total = sum(price * qty for _, price, qty in pos.resting)
    assert total <= 10.0 + 1e-9 and len(pos.resting) == 2
    assert dict((side, qty) for side, _, qty in pos.resting)["yes"] == 15     # first quote fits whole
    assert dict((side, qty) for side, _, qty in pos.resting)["no"] == 5       # clipped to whole contracts


# ---- makers ---------------------------------------------------------------------------------

def test_maker_queue_model(setup):
    b, s, store = setup
    t0 = tick(100.0, yes_bids=((0.49, 100.0), (0.48, 300.0)))
    b.submit(s, t0, [maker("yes", 0.49, 10)])
    tk = t0.market.ticker
    assert b.position("s1", tk).resting == (("yes", 0.49, 10.0),)
    assert orders(store)[0]["status"] == "resting"

    q = [maker("yes", 0.49, 10)]
    # a print before our quote is live (decision + latency) does nothing
    t1 = tick(101.5, trades=[sold_yes(100.5, 0.49, 500)])
    b.on_tick(t1); b.submit(s, t1, q)
    assert not fills(store)
    # takers BUYING yes (hitting NO bids) never fill a YES bid, at any price
    t2 = tick(102.0, trades=[Trade(101.6, 0.49, 500, "yes"), Trade(101.7, 0.30, 500, "yes")])
    b.on_tick(t2); b.submit(s, t2, q)
    assert not fills(store)
    # prints above our price: nothing
    t3 = tick(103.0, trades=[sold_yes(102.5, 0.50, 500)])
    b.on_tick(t3); b.submit(s, t3, q)
    assert not fills(store)
    # 60 trade at our price: the 100 displayed ahead of us go first
    t4 = tick(104.0, trades=[sold_yes(103.5, 0.49, 60)])
    b.on_tick(t4); b.submit(s, t4, q)
    assert not fills(store)
    # another 46: 40 finish the queue, 6 reach us
    t5 = tick(105.0, trades=[sold_yes(104.5, 0.49, 46)])
    b.on_tick(t5); b.submit(s, t5, [maker("yes", 0.49, 4)])    # restate what is left
    f = fills(store)
    assert len(f) == 1 and f[0]["qty"] == 6 and f[0]["price"] == 0.49 and f[0]["fee"] == 0.0
    assert f[0]["kind"] == "maker" and f[0]["ts"] == 104.5
    assert b.position("s1", tk).resting == (("yes", 0.49, 4.0),)
    o = orders(store)[0]
    assert (o["status"], o["filled_qty"]) == ("resting", 6)
    # the queue is done: the next print at our price fills the rest
    t6 = tick(106.0, trades=[sold_yes(105.5, 0.49, 50)])
    b.on_tick(t6)
    o = orders(store)[0]
    assert (o["status"], o["filled_qty"], o["closed_ts"]) == ("filled", 10, 106.0)
    pos = b.position("s1", tk)
    assert pos.yes_qty == 10 and pos.cost == pytest.approx(4.9) and pos.fees == 0 and pos.resting == ()


def test_maker_fills_on_a_trade_through_regardless_of_queue(setup):
    b, s, store = setup
    t0 = tick(100.0, yes_bids=((0.49, 100000.0),))
    b.submit(s, t0, [maker("yes", 0.49, 10), maker("no", 0.40, 10)])
    # someone sold YES at 0.48, below our 0.49 bid: we would have been hit first, up to print size
    t1 = tick(102.0, yes_bids=((0.49, 100000.0),), trades=[sold_yes(101.5, 0.48, 4)])
    b.on_tick(t1)
    f = fills(store)
    assert len(f) == 1 and (f[0]["side"], f[0]["qty"], f[0]["price"]) == ("yes", 4, 0.49)
    # NO bid at 0.40: a taker bought YES at 0.61 = sold NO at 0.39, through our bid
    t2 = tick(103.0, yes_bids=((0.49, 100000.0),), trades=[Trade(102.5, 0.61, 25, "yes")])
    b.on_tick(t2)
    f = fills(store)
    assert len(f) == 2 and (f[1]["side"], f[1]["qty"], f[1]["price"]) == ("no", 10, 0.40)
    # a NO trade exactly at 0.40 would have needed the queue; a YES buy at 0.59 (NO at 0.41) misses us
    assert b.position("s1", t0.market.ticker).no_qty == 10


def test_quote_below_visible_depth_only_fills_on_trade_through(setup):
    b, s, store = setup
    book = ((0.49, 100.0), (0.48, 100.0))
    t0 = tick(100.0, yes_bids=book)
    b.submit(s, t0, [maker("yes", 0.45, 10)])            # deeper than anything we can see
    t1 = tick(102.0, yes_bids=book, trades=[sold_yes(101.5, 0.45, 100000)])
    b.on_tick(t1); b.submit(s, t1, [maker("yes", 0.45, 10)])
    assert not fills(store)                              # unknown queue: at-price prints never reach us
    t2 = tick(103.0, yes_bids=book, trades=[sold_yes(102.5, 0.44, 3)])
    b.on_tick(t2)
    assert fills(store)[0]["qty"] == 3


def test_improving_quote_has_no_queue(setup):
    b, s, store = setup
    t0 = tick(100.0, yes_bids=((0.48, 500.0),))          # we bid 0.49, above the best bid
    b.submit(s, t0, [maker("yes", 0.49, 10)])
    b.on_tick(tick(102.0, yes_bids=((0.48, 500.0),), trades=[sold_yes(101.5, 0.49, 7)]))
    assert fills(store)[0]["qty"] == 7


def test_restating_keeps_queue_position_and_new_size_goes_to_the_back(setup):
    b, s, store = setup
    book = ((0.49, 100.0),)
    t0 = tick(100.0, yes_bids=book)
    b.submit(s, t0, [maker("yes", 0.49, 10)])
    t1 = tick(102.0, yes_bids=book, trades=[sold_yes(101.5, 0.49, 90)])     # queue ahead: 100 -> 10
    b.on_tick(t1)
    b.submit(s, t1, [maker("yes", 0.49, 10)])            # restated: same order, same queue spot
    assert len(orders(store)) == 1
    b.submit(s, t1, [maker("yes", 0.49, 25)])            # want 15 more: a new order behind 100 displayed
    assert [o["qty"] for o in orders(store)] == [10, 15]
    assert b.position("s1", t0.market.ticker).resting == (("yes", 0.49, 25.0),)
    t2 = tick(103.5, yes_bids=book, trades=[sold_yes(103.2, 0.49, 30)])
    b.on_tick(t2)
    f = fills(store)
    assert len(f) == 1 and f[0]["qty"] == 10 and f[0]["order_id"] == orders(store)[0]["id"]
    assert orders(store)[0]["status"] == "filled" and orders(store)[1]["status"] == "resting"
    # shrinking the level trims the newest order and keeps it resting
    b.submit(s, t2, [maker("yes", 0.49, 5)])
    assert orders(store)[1]["qty"] == 5
    assert b.position("s1", t0.market.ticker).resting == (("yes", 0.49, 5.0),)


def test_unrestated_quote_is_cancelled_but_stays_live_for_the_latency(setup):
    b, s, store = setup
    book = ((0.48, 100.0),)
    tk = market().ticker
    t0 = tick(100.0, yes_bids=book)
    b.submit(s, t0, [maker("yes", 0.49, 10), maker("no", 0.45, 10)])
    t1 = tick(102.0, yes_bids=book)
    b.on_tick(t1)
    b.submit(s, t1, [maker("no", 0.45, 10)])             # YES quote dropped at t=102, cancel lands at 103
    assert b.position("s1", tk).resting == (("no", 0.45, 10.0),)
    # a print at 102.6 arrives before the cancel does: the stale quote is hit
    t2 = tick(103.5, yes_bids=book, trades=[sold_yes(102.6, 0.49, 3), sold_yes(103.2, 0.49, 3)])
    b.on_tick(t2)
    f = fills(store)
    assert len(f) == 1 and f[0]["qty"] == 3 and f[0]["ts"] == 102.6      # the 103.2 print was too late
    # returning no intents at all cancels the rest
    b.submit(s, t2, [])
    assert b.position("s1", tk).resting == ()
    # the orders are only closed once no late-delivered print could still fill them (trade_lag)
    b.on_tick(tick(111.0, yes_bids=book))
    o = orders(store, side="yes")[0]
    assert (o["status"], o["filled_qty"], o["closed_ts"]) == ("partial", 3, 103.0)
    o = orders(store, side="no")[0]
    assert (o["status"], o["filled_qty"]) == ("cancelled", 0)
    assert not b._by_ticker                               # nothing left working: per-tick cost is nil


def test_moving_a_quote_creates_a_new_order(setup):
    b, s, store = setup
    t0 = tick(100.0)
    b.submit(s, t0, [maker("yes", 0.49, 10)])
    t1 = tick(101.0)
    b.on_tick(t1)
    b.submit(s, t1, [maker("yes", 0.48, 10)])
    rows = orders(store)
    assert [(o["price"], o["status"]) for o in rows] == [(0.49, "resting"), (0.48, "resting")]
    b.on_tick(tick(103.0))
    assert b.position("s1", market().ticker).resting == (("yes", 0.48, 10.0),)
    b.on_tick(tick(109.0))                                # past trade_lag: the old order is closed
    rows = orders(store)
    assert [(o["price"], o["status"]) for o in rows] == [(0.49, "cancelled"), (0.48, "resting")]


def test_print_delivered_after_the_cancel_landed_still_fills_the_cancelled_quote(setup):
    """The feed delivers prints seconds late. A print from while the quote was live must fill
    it even though the cancel has landed by the time we hear of it; later prints must not."""
    b, s, store = setup
    book = ((0.48, 100.0),)
    tk = market().ticker
    t0 = tick(100.0, yes_bids=book)
    b.submit(s, t0, [maker("yes", 0.49, 10)])
    t1 = tick(102.0, yes_bids=book)
    b.on_tick(t1)
    b.submit(s, t1, [])                                   # cancel lands at 103
    b.on_tick(tick(104.0, yes_bids=book))                 # cancel has landed, nothing heard yet
    assert fills(store) == []
    reserved_after_cancel = b._by_ticker[tk]["s1"].reserved()
    assert reserved_after_cancel == 0                     # a cancelled quote ties up no capital
    b.on_tick(tick(106.0, yes_bids=book, trades=[sold_yes(102.5, 0.49, 4), sold_yes(103.5, 0.49, 4)]))
    f = fills(store)
    assert len(f) == 1 and f[0]["qty"] == 4 and f[0]["ts"] == 102.5
    b.on_tick(tick(110.0, yes_bids=book))
    o = orders(store)[0]
    assert (o["status"], o["filled_qty"], o["closed_ts"]) == ("partial", 4, 103.0)
    assert not b._by_ticker


def test_late_print_on_a_cancelled_quote_cannot_push_the_market_past_its_cap(store):
    """A cancelled quote frees its budget, a newer quote takes it, then a late print fills the
    old one after all. The later fill gives way so cost stays within max_cost_per_market."""
    b = ShadowBroker(store, CFG)
    s = Dummy(max_cost_per_market=10.0)
    b.register(s)
    book = ((0.48, 100.0),)
    tk = market().ticker
    t0 = tick(100.0, yes_bids=book)
    b.submit(s, t0, [maker("yes", 0.49, 20)])             # $9.80 of the $10 cap
    t1 = tick(102.0, yes_bids=book)
    b.on_tick(t1)
    b.submit(s, t1, [])                                   # cancel lands at 103
    t2 = tick(104.0, yes_bids=book)
    b.on_tick(t2)
    b.submit(s, t2, [maker("yes", 0.48, 20)])             # the freed budget goes to a new quote
    assert b.position("s1", tk).resting == (("yes", 0.48, 20.0),)
    # Heard at 106: 10 sold to the old quote at 102.5 (before its cancel), then 20 through the new one.
    t3 = tick(106.0, yes_bids=book, trades=[sold_yes(102.5, 0.49, 10), sold_yes(105.5, 0.47, 20)])
    b.on_tick(t3)
    assert [(f["price"], f["qty"], f["ts"]) for f in fills(store)] == [(0.49, 10, 102.5), (0.48, 10, 105.5)]
    pos = b.position("s1", tk)
    assert pos.cost == pytest.approx(9.7) and pos.cost <= 10.0
    assert pos.resting == (("yes", 0.48, 10.0),)          # the part that did not fit is still unfilled
    b.submit(s, t3, [])
    b.on_tick(tick(108.0, yes_bids=book))
    b.on_tick(tick(115.0, yes_bids=book))
    assert [(o["price"], o["status"], o["filled_qty"]) for o in orders(store)] == \
        [(0.49, "partial", 10), (0.48, "partial", 10)]


def test_crossed_book_fills_a_stale_bid_in_full(setup):
    b, s, store = setup
    t0 = tick(100.0)                                      # YES 0.49 / 0.51
    b.submit(s, t0, [maker("yes", 0.49, 10)])
    # the market drops through us with no print: YES is now offered at 0.47
    t1 = tick(102.0, yes_bids=((0.45, 100.0),), no_bids=((0.53, 100.0),))
    b.on_tick(t1)
    f = fills(store)
    assert len(f) == 1 and f[0]["qty"] == 10 and f[0]["price"] == 0.49 and f[0]["ts"] == 102.0
    o = orders(store)[0]
    assert o["status"] == "filled" and json.loads(o["meta"])["cross_filled"] == 10


def test_crossed_book_rule_respects_latency_and_can_be_disabled(store):
    b = ShadowBroker(store, {**CFG, "maker_cross_fill": False})
    s = Dummy()
    b.register(s)
    crossed = dict(yes_bids=((0.45, 100.0),), no_bids=((0.53, 100.0),))
    b.submit(s, tick(100.0), [maker("yes", 0.49, 10)])
    b.on_tick(tick(102.0, **crossed))
    assert not fills(store)

    b2 = ShadowBroker(store, CFG, run="replay:x")
    b2.register(s)
    m = market("M2")
    b2.submit(s, tick(100.0, m=m), [maker("yes", 0.49, 10)])
    b2.on_tick(tick(100.6, m=m, **crossed))               # our quote is not live yet
    assert not fills(store)
    b2.on_tick(tick(101.2, m=m, **crossed))
    assert len(fills(store)) == 1 and fills(store)[0]["run"] == "replay:x"


def test_post_only_and_market_close_for_quotes(setup):
    b, s, store = setup
    t0 = tick(100.0)                                      # YES ask is 0.51
    b.submit(s, t0, [maker("yes", 0.51, 10), maker("yes", 0.52, 10)])
    assert not orders(store) and b.rejected["s1"] == 2
    m = market("M2", close_ts=300.0)
    b.submit(s, tick(290.0, m=m), [maker("yes", 0.49, 10)])
    # prints stamped after the close do not fill; the quote is closed with the market
    b.on_tick(tick(300.5, m=m, trades=[sold_yes(300.2, 0.40, 50)]))
    assert not fills(store)
    assert orders(store)[0]["status"] == "cancelled"
    assert b.position("s1", "M2").resting == ()


def test_maker_fee_only_on_maker_fee_series(setup):
    b, s, store = setup
    m = market("KXFEE-1", fee_type="quadratic_with_maker_fees")
    t0 = tick(100.0, yes_bids=((0.48, 10.0),), m=m)
    b.submit(s, t0, [maker("yes", 0.49, 10)])
    b.on_tick(tick(102.0, yes_bids=((0.48, 10.0),), m=m, trades=[sold_yes(101.5, 0.47, 10)]))
    f = fills(store)[0]
    assert f["fee"] == pytest.approx(maker_fee(0.49, 10, "quadratic_with_maker_fees")) == pytest.approx(0.05)
    assert maker_fee(0.49, 10, "quadratic") == 0.0


# ---- settlement and recovery ------------------------------------------------------------------

def test_settlement_pnl(setup):
    b, s, store = setup
    s2 = Dummy("s2")
    b.register(s2)
    m = market()
    t0 = tick(100.0)
    b.submit(s, t0, [taker("yes", 0.51, 10)])
    b.submit(s2, t0, [taker("no", 0.51, 20), maker("yes", 0.49, 10)])
    b.on_tick(tick(101.0))
    b.submit(s, tick(101.0), [taker("no", 0.51, 4)])       # s1 ends up holding both sides (not netted)
    b.on_tick(tick(102.0))
    assert len(fills(store)) == 3
    p1 = b.position("s1", m.ticker)
    assert (p1.yes_qty, p1.no_qty) == (10, 4)

    b.on_settle(Settlement(ts=905.0, market=m, result="yes", expiration_value=100.2))
    f = {(r["strategy"], r["side"]): r for r in fills(store)}
    a = f[("s1", "yes")]
    assert (a["result"], a["payout"]) == ("yes", 10)
    assert a["pnl"] == pytest.approx(10 - 5.1 - taker_fee(0.51, 10)) == pytest.approx(4.72)
    c = f[("s1", "no")]
    assert (c["result"], c["payout"]) == ("yes", 0) and c["pnl"] == pytest.approx(-(4 * 0.51 + 0.07))
    d = f[("s2", "no")]
    assert d["pnl"] == pytest.approx(-(20 * 0.51 + taker_fee(0.51, 20)))

    p1 = b.position("s1", m.ticker)
    assert p1.realized_pnl == pytest.approx(a["pnl"] + c["pnl"])
    assert (p1.yes_qty, p1.no_qty, p1.cost, p1.open_cost, p1.n_fills) == (0, 0, 0, 0, 0)
    p2 = b.position("s2", m.ticker)
    assert p2.realized_pnl == pytest.approx(d["pnl"]) and p2.resting == ()
    assert orders(store, strategy="s2", kind="maker")[0]["status"] == "cancelled"
    total = store.query("SELECT strategy, SUM(pnl) AS pnl FROM fills GROUP BY strategy")
    assert {r["strategy"]: r["pnl"] for r in total} == {
        "s1": pytest.approx(p1.realized_pnl), "s2": pytest.approx(p2.realized_pnl)}
    # settling twice changes nothing
    b.on_settle(Settlement(ts=906.0, market=m, result="no", expiration_value=99.0))
    assert b.position("s1", m.ticker).realized_pnl == pytest.approx(p1.realized_pnl)
    assert fills(store)[0]["result"] == "yes"


def test_runs_are_isolated(store):
    live = ShadowBroker(store, CFG, run="live")
    rep = ShadowBroker(store, CFG, run="replay:a")
    s = Dummy()
    live.register(s); rep.register(s)
    m = market()
    for b in (live, rep):
        b.submit(s, tick(100.0), [taker("yes", 0.51, 10)])
        b.on_tick(tick(101.0))
    rep.on_settle(Settlement(ts=905.0, market=m, result="no", expiration_value=99.0))
    rows = {r["run"]: r for r in fills(store)}
    assert rows["replay:a"]["result"] == "no" and rows["live"]["result"] is None
    assert live.position("s1", m.ticker).yes_qty == 10 and live.position("s1", m.ticker).realized_pnl == 0
    rep.clear_run()
    assert [r["run"] for r in fills(store)] == ["live"]
    with pytest.raises(ValueError):
        live.clear_run()
    # a replay broker never inherits state, even from its own label
    assert ShadowBroker(store, CFG, run="replay:a")._strats == {}


def test_restart_recovers_positions_and_realized_pnl(tmp_path):
    path = tmp_path / "live.db"
    store = Store(path)
    b = ShadowBroker(store, CFG)
    s = Dummy()
    b.register(s)
    m1, m2, m3 = market("M1"), market("M2"), market("M3")
    for m in (m1, m2, m3):
        b.submit(s, tick(100.0, m=m), [taker("yes", 0.51, 10)])
        b.on_tick(tick(101.0, m=m))
    b.submit(s, tick(102.0, m=m2), [taker("no", 0.51, 4)])
    b.on_tick(tick(103.0, m=m2))
    b.on_settle(Settlement(ts=905.0, market=m1, result="yes", expiration_value=101.0))
    realized = b.position("s1", "M1").realized_pnl
    assert realized == pytest.approx(4.72)
    # left working when the process dies: a pending taker, a resting quote with a partial fill
    b.submit(s, tick(104.0, m=m2), [maker("no", 0.49, 10)])
    b.on_tick(tick(105.5, m=m2, trades=[Trade(105.2, 0.52, 2, "yes")]))     # 2 of the NO quote fill
    b.submit(s, tick(105.5, m=m2), [taker("yes", 0.51, 3), maker("no", 0.49, 8)])
    before2, before3 = b.position("s1", "M2"), b.position("s1", "M3")
    assert before2.pending_qty == 3 and before2.resting == (("no", 0.49, 8.0),)
    # M3 settles while we are down: the feed writes the result into `markets`
    store.execute("INSERT INTO markets (ticker, series, asset, open_ts, close_ts, strike, result) "
                  "VALUES ('M3', 'KXBTC15M', 'BTC', 0, 900, 100, 'no')")
    b.flush()
    store.close()                                          # crash

    store = Store(path)
    b2 = ShadowBroker(store, CFG)
    b2.register(Dummy())
    after2 = b2.position("s1", "M2")
    assert (after2.yes_qty, after2.no_qty, after2.n_fills) == (before2.yes_qty, before2.no_qty, 3) == (10, 6, 3)
    assert after2.cost == pytest.approx(before2.cost) and after2.fees == pytest.approx(before2.fees)
    assert after2.last_fill_ts == before2.last_fill_ts
    assert after2.pending_qty == 0 and after2.resting == ()            # working orders are not carried over
    m3_loss = -(before3.cost + before3.fees)
    assert after2.realized_pnl == pytest.approx(realized + m3_loss)    # M3 settled on startup
    assert after2.open_cost == pytest.approx(after2.cost + after2.fees)
    assert b2.position("s1", "M3").yes_qty == 0
    left = store.query("SELECT status, COUNT(*) AS n FROM orders GROUP BY status")
    assert {r["status"]: r["n"] for r in left} == {"filled": 4, "cancelled": 1, "partial": 1}
    assert store.query("SELECT COUNT(*) AS n FROM fills WHERE ticker='M3' AND result='no'")[0]["n"] == 1
    # and it carries on normally
    b2.on_settle(Settlement(ts=905.0, market=m2, result="no", expiration_value=99.0))
    final = b2.position("s1", "M2")
    assert final.realized_pnl == pytest.approx(realized + m3_loss + 6 - after2.cost - after2.fees)
    assert final.open_cost == 0
    assert len(store.query("SELECT * FROM strategy_versions")) == 1
    store.close()


def test_commits_are_batched_but_flush_and_settle_persist(tmp_path):
    path = tmp_path / "c.db"
    store = Store(path)
    b = ShadowBroker(store, {**CFG, "commit_interval": 3600.0, "commit_every": 3})
    s = Dummy()
    b.register(s)
    reader = Store(path, readonly=True)
    n = lambda: reader.query("SELECT COUNT(*) AS n FROM orders")[0]["n"]
    b.submit(s, tick(100.0), [taker(qty=1)])
    assert n() == 0                                        # written, not yet committed
    b.submit(s, tick(100.0, m=market("M2")), [taker(qty=1)])
    b.submit(s, tick(100.0, m=market("M3")), [taker(qty=1)])
    assert n() == 3                                        # third write forces the commit
    b.submit(s, tick(100.0, m=market("M4")), [taker(qty=1)])
    assert n() == 3
    b.flush()
    assert n() == 4
    reader.close(); store.close()
