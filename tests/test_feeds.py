"""Data layer tests: Kalshi payload parsing, spot composite / sigma / settle window / basis math,
exchange message handling, and the live -> store -> replay round trip. No network access."""
from __future__ import annotations

import asyncio
import contextlib
import math
import statistics
import time

import pytest

from kalshi_bot.core import Basis, Book, MarketInfo, SettleWindow, Settlement, Spot, Tick, Trade
from kalshi_bot.feeds import kalshi as K
from kalshi_bot.feeds import spot as S
from kalshi_bot.feeds.live import LiveSource
from kalshi_bot.feeds.record import STRIKE_REVEAL_TIMEOUT, Recorder, strike_visible_from
from kalshi_bot.feeds.replay import ReplaySource
from kalshi_bot.store import Store

# ---- payloads as returned by the API on 2026-11-26 (trimmed) -------------------------------------

MARKET = {
    "ticker": "KXBTC15M-26NOV260200-00", "event_ticker": "KXBTC15M-26NOV260200",
    "open_time": "2026-11-26T06:45:00Z", "close_time": "2026-11-26T07:00:00Z",
    "floor_strike": 60412.37, "strike_type": "greater_or_equal", "status": "active", "result": "",
    "expiration_value": "", "yes_bid_dollars": "0.4200", "yes_ask_dollars": "0.4300",
    "no_bid_dollars": "0.5700", "no_ask_dollars": "0.5800", "yes_sub_title": "Target Price: $60,412.37",
}
ORDERBOOK = {"orderbook_fp": {
    "no_dollars": [["0.4400", "8166.28"], ["0.4500", "4262.09"], ["0.4600", "4310.22"],
                   ["0.4700", "4835.22"], ["0.4800", "4512.56"]],
    "yes_dollars": [["0.4700", "2880.11"], ["0.4800", "3095.16"], ["0.4900", "2882.48"],
                    ["0.5000", "2773.45"], ["0.5100", "8049.44"]]}}
TRADE = {"count_fp": "5.77", "created_time": "2026-11-26T06:49:05.312185Z", "is_block_trade": False,
         "no_price_dollars": "0.4800", "taker_book_side": "bid", "taker_outcome_side": "yes", "taker_side": "yes",
         "ticker": "KXBTC15M-26NOV260200-00", "trade_id": "072a4ce8-f491-af50-1dc6-efd219c35443",
         "yes_price_dollars": "0.5200"}


# ---- Kalshi parsing ------------------------------------------------------------------------------

def test_parse_time():
    assert K.parse_time("2026-11-26T07:00:00Z") == 1795676400.0
    assert K.parse_time("2026-11-26T06:49:05.312185Z") == pytest.approx(1795675745.312185, abs=1e-6)
    assert K.parse_time("2026-11-26T06:49:05.27612Z") == pytest.approx(1795675745.27612, abs=1e-6)   # 5 digits
    assert K.parse_time("2026-11-26T06:51:05.240175889Z") == pytest.approx(1795675865.240175889, abs=1e-6)
    with pytest.raises(ValueError):
        K.parse_time("yesterday")


def test_parse_market():
    m = K.parse_market(MARKET, fee_type="quadratic", fee_multiplier=1)
    assert m == MarketInfo(ticker="KXBTC15M-26NOV260200-00", series="KXBTC15M", asset="BTC",
                           open_ts=1795675500.0, close_ts=1795676400.0, strike=60412.37,
                           fee_type="quadratic", fee_multiplier=1.0)
    assert m.close_ts - m.open_ts == 900
    assert [K.asset_of(s) for s in ("KXBTC15M", "KXETH15M", "KXSOL15M", "KXXRP15M")] == ["BTC", "ETH", "SOL", "XRP"]


def test_parse_market_strike_missing_at_open():
    raw = dict(MARKET, yes_sub_title="Target Price: TBD")
    del raw["floor_strike"]
    assert K.parse_market(raw).strike is None
    assert K.parse_market(dict(MARKET, floor_strike=None)).strike is None


def test_parse_book_orders_best_first_and_derives_asks():
    b = K.parse_book(ORDERBOOK, ts=123.0)
    assert b.ts == 123.0
    assert b.yes_bids[0] == (0.51, 8049.44) and b.yes_bids[-1] == (0.47, 2880.11)
    assert b.no_bids[0] == (0.48, 4512.56)
    assert [p for p, _ in b.yes_bids] == sorted((p for p, _ in b.yes_bids), reverse=True)
    assert b.best_bid("yes") == 0.51
    assert b.best_ask("yes") == 0.52            # 1 - best NO bid
    assert b.best_ask("yes") > b.best_bid("yes")
    assert b.mid == pytest.approx(0.515)


def test_parse_book_depth_empty_sides_and_zero_sizes():
    b = K.parse_book(ORDERBOOK, ts=1.0, depth=2)
    assert b.yes_bids == ((0.51, 8049.44), (0.50, 2773.45))
    assert len(b.no_bids) == 2
    # late in a decided market one side is simply absent; the batch endpoint wraps each book with its ticker
    late = {"ticker": "X", "orderbook_fp": {"yes_dollars": [["0.9980", "10.00"], ["0.9990", "0.00"], ["0.9990", "1811.95"]],
                                            "no_dollars": []}}
    b = K.parse_book(late, ts=1.0, depth=5)
    assert b.yes_bids == ((0.999, 1811.95), (0.998, 10.0)) and b.no_bids == ()
    assert b.best_ask("yes") is None and b.mid is None
    assert K.parse_book({"orderbook_fp": {}}, ts=1.0) == Book(ts=1.0)
    assert K.parse_book({"orderbook_fp": {"yes_dollars": None, "no_dollars": None}}, ts=1.0) == Book(ts=1.0)


def test_parse_trade():
    tid, t = K.parse_trade(TRADE)
    assert tid == "072a4ce8-f491-af50-1dc6-efd219c35443"
    assert t == Trade(ts=pytest.approx(1795675745.312185, abs=1e-6), yes_price=0.52, count=5.77, taker_side="yes")
    # the new field wins over the deprecated one; the old one still works alone
    assert K.parse_trade(dict(TRADE, taker_outcome_side="no"))[1].taker_side == "no"
    legacy = {k: v for k, v in TRADE.items() if k != "taker_outcome_side"}
    assert K.parse_trade(dict(legacy, taker_side="no"))[1].taker_side == "no"
    with pytest.raises(ValueError):
        K.parse_trade(dict(legacy, taker_side=""))


def test_aggregate_trades_groups_by_second_price_side():
    raw = [Trade(100.20, 0.52, 5.77, "yes"), Trade(100.90, 0.52, 1.85, "yes"), Trade(100.50, 0.52, 3.0, "no"),
           Trade(100.60, 0.53, 2.0, "yes"), Trade(101.10, 0.52, 4.0, "yes")]
    agg = K.aggregate_trades(raw)
    assert agg == [Trade(100.20, 0.52, 7.62, "yes"), Trade(100.50, 0.52, 3.0, "no"),
                   Trade(100.60, 0.53, 2.0, "yes"), Trade(101.10, 0.52, 4.0, "yes")]
    assert sum(t.count for t in agg) == pytest.approx(sum(t.count for t in raw))


def test_parse_result():
    assert K.parse_result(MARKET) is None
    done = dict(MARKET, status="finalized", result="yes", expiration_value="60481.80")
    assert K.parse_result(done) == ("yes", 60481.80)
    assert K.parse_result(dict(done, result="no", expiration_value="")) == ("no", None)


def test_token_bucket():
    b = K.TokenBucket(rate=100.0, burst=50.0)
    assert b.try_acquire(50) and not b.try_acquire(10)
    b.take(10)
    assert b._tokens < 0


# ---- composite ---------------------------------------------------------------------------------

def test_composite_by_source_count():
    assert S.composite({}) is None
    assert S.composite({"a": 100.0}) == (100.0, {"a": 100.0})
    assert S.composite({"a": 100.0, "b": 101.0})[0] == 100.5                       # two -> mean
    assert S.composite({"a": 100.0, "b": 100.4, "c": 100.1})[0] == 100.1           # three -> middle
    assert S.composite({"a": 100.0, "b": 100.4, "c": 100.2, "d": 100.1})[0] == pytest.approx(100.15)


def test_composite_ignores_a_dislocated_venue():
    price, used = S.composite({"a": 100.0, "b": 100.02, "c": 100.01, "d": 103.0})
    assert "d" not in used and price == 100.01
    # a thin book a few bps away is a normal input, not an outlier
    price, used = S.composite({"a": 100.0, "b": 100.02, "c": 100.01, "d": 100.08})
    assert len(used) == 4 and price == pytest.approx(100.015)
    assert S.composite({"a": 100.0, "b": float("nan"), "c": 0.0}) == (100.0, {"a": 100.0})


# ---- history: sigma / ret ------------------------------------------------------------------------

def _walk(n, seed=1, vol=1e-4, p0=100.0):
    import random
    rng = random.Random(seed)
    p, out = p0, []
    for _ in range(n):
        p *= math.exp(rng.gauss(0.0, vol))
        out.append(p)
    return out


def test_sigma_matches_std_of_log_returns():
    prices = _walk(400)
    h = S.History(maxlen=2000)
    for i, p in enumerate(prices):
        h.add(1000 + i, p)
    rets = [math.log(b / a) for a, b in zip(prices, prices[1:])]
    assert h.sigma(60) == pytest.approx(statistics.stdev(rets[-60:]), rel=1e-9)
    assert h.sigma(300) == pytest.approx(statistics.stdev(rets[-300:]), rel=1e-9)
    assert 0.8e-4 < h.sigma(300) < 1.2e-4                      # per sqrt(second), as generated
    assert h.ret(10) == pytest.approx(math.log(prices[-1] / prices[-11]), rel=1e-9)
    assert h.ret(300) == pytest.approx(math.log(prices[-1] / prices[-301]), rel=1e-9)
    assert h.sigma(1800) is None and h.ret(1800) is None       # not enough history: say so


def test_sigma_warm_up_omits_what_it_cannot_compute():
    h = S.History(maxlen=2000)
    prices = _walk(70, seed=2)
    for i, p in enumerate(prices[:40]):
        h.add(i, p)
    assert h.sigma(60) is None and h.ret(60) is None and h.ret(10) is not None
    for i, p in enumerate(prices[40:], start=40):
        h.add(i, p)
    assert h.sigma(60) is not None and h.sigma(300) is None


def test_sigma_with_gaps():
    prices = _walk(200, seed=3)
    h = S.History(maxlen=2000)
    for i, p in enumerate(prices):
        if i in (150, 151):
            continue                        # two missing seconds (all exchanges stale)
        h.add(i, p)
    assert h.price_at(150) is None and h.price_at(149) == pytest.approx(prices[149])
    # returns ending at 150, 151, 152 do not exist: 57 valid returns in the last 60 s
    valid = [math.log(prices[i] / prices[i - 1]) for i in range(140, 200) if i not in (150, 151, 152)]
    assert len(valid) == 57
    assert h.sigma(60) == pytest.approx(statistics.stdev(valid), rel=1e-9)
    h2 = S.History(maxlen=2000)
    for i, p in enumerate(prices):
        if 100 <= i < 160:
            h2.add(i, None)                 # explicit gap samples behave the same
        else:
            h2.add(i, p)
    assert h2.sigma(60) is None             # only 39 valid returns in the window: below 90% coverage


def test_history_trim_keeps_results_exact():
    prices = _walk(900, seed=4)
    h = S.History(maxlen=100)               # forces several trims
    for i, p in enumerate(prices):
        h.add(5000 + i, p)
    assert len(h) <= 2 * 100 + 64
    rets = [math.log(b / a) for a, b in zip(prices, prices[1:])]
    assert h.sigma(60) == pytest.approx(statistics.stdev(rets[-60:]), rel=1e-7)
    assert h.last_sec == 5899 and h.price_at(5899) == pytest.approx(prices[-1])
    h.add(5899, 1.0)                        # duplicate / out of order seconds are ignored
    assert h.price_at(5899) == pytest.approx(prices[-1])
    h.add(99999, 50.0)                      # a huge jump forward drops the stale history
    assert len(h) == 1 and h.sigma(60) is None


# ---- settle window ---------------------------------------------------------------------------

def test_settle_window_progression():
    close = 10_000.0
    h = S.History()
    for s in range(9_900, 9_940):
        h.add(s, 100.0)
    assert S.settle_window(h, close, now=9_939.5) == SettleWindow()                  # not started
    for s in range(9_940, 9_970):                # first 30 seconds of the window: 101
        h.add(s, 101.0)
    w = S.settle_window(h, close, now=9_969.1)
    assert w.n == 30 and w.avg_so_far == pytest.approx(101.0) and w.elapsed == pytest.approx(29.1)
    assert S.window_value(h, close) is None                                          # too few samples yet
    for s in range(9_970, 10_000):               # last 30 seconds: 103
        h.add(s, 103.0)
    h.add(10_000, 500.0)                          # the print AT close is not part of [close-60, close)
    w = S.settle_window(h, close, now=10_000.2)
    assert w == SettleWindow(elapsed=60.0, avg_so_far=pytest.approx(102.0), n=60)
    assert S.window_value(h, close) == pytest.approx(102.0)


def test_window_value_needs_most_of_the_window():
    h = S.History()
    for s in range(9_950, 10_000):               # joined 10 s into the window: 50 of 60 samples
        h.add(s, 100.0)
    assert S.settle_window(h, 10_000.0, 10_001.0).n == 50
    assert S.window_value(h, 10_000.0) is None
    h2 = S.History()
    for s in range(9_944, 10_000):               # 56 of 60
        h2.add(s, 100.0)
    assert S.window_value(h2, 10_000.0) == pytest.approx(100.0)


# ---- basis ---------------------------------------------------------------------------------------

def test_basis_prior_until_enough_settlements():
    assert S.basis_from([]) == Basis(bias=0.0, std=0.0003, n=0)
    b = S.basis_from([1e-4, 1.1e-4, 0.9e-4])
    assert (b.bias, b.std, b.n) == (0.0, 0.0003, 3)


def test_basis_median_and_mad():
    xs = [1e-5, 2e-5, 3e-5, 4e-5, 5e-5, 6e-5, 7e-5]
    b = S.basis_from(xs)
    assert b.n == 7 and b.bias == pytest.approx(4e-5)
    assert b.std == pytest.approx(1.4826 * 2e-5)             # MAD = 2e-5
    # one wild settlement moves neither the bias nor the scale much
    b2 = S.basis_from(xs + [50e-4])
    assert b2.bias == pytest.approx(4.5e-5) and b2.std < 2 * b.std
    assert S.basis_from([3e-5] * 10).std == S.BASIS_STD_FLOOR  # identical errors do not mean zero uncertainty


def test_basis_tracker_window_and_garbage():
    t = S.BasisTracker(maxlen=50)
    assert t.get("BTC") == Basis()
    assert t.add("BTC", None, 60000.0) is None and t.add("BTC", 60000.0, None) is None
    assert t.add("BTC", 61000.0, 60000.0) is None            # 167 bps off: a broken feed, not basis
    for i in range(60):
        assert t.add("BTC", 60000.0 * (1 + (i % 5) * 1e-5), 60000.0) == pytest.approx((i % 5) * 1e-5)
    b = t.get("BTC")
    assert b.n == 50 and b.bias == pytest.approx(2e-5) and b.std == pytest.approx(1.4826e-5)
    assert t.get("ETH") == Basis()


def test_basis_rebuilt_from_markets_table(tmp_path):
    store = Store(tmp_path / "t.db")
    for i in range(8):
        err = (i - 3) * 1e-5
        store.execute("INSERT INTO markets (ticker, series, asset, open_ts, close_ts, strike, result, "
                      "expiration_value, our_value, settled_ts) VALUES (?,?,?,?,?,?,?,?,?,?)",
                      (f"KXBTC15M-{i}", "KXBTC15M", "BTC", i * 900.0, (i + 1) * 900.0, 60000.0, "yes",
                       60000.0, 60000.0 * (1 + err), (i + 1) * 900.0 + 8))
    # rows that must not count: unsettled, and settled without our own value
    store.execute("INSERT INTO markets (ticker, series, asset, open_ts, close_ts, our_value) VALUES "
                  "('KXBTC15M-open','KXBTC15M','BTC',7200,8100,60500.0)")
    store.execute("INSERT INTO markets (ticker, series, asset, open_ts, close_ts, result, expiration_value, settled_ts) "
                  "VALUES ('KXETH15M-0','KXETH15M','ETH',0,900,'no',1685.0,908)")
    store.commit()
    t = S.BasisTracker()
    t.load(store)
    b = t.get("BTC")
    assert b.n == 8 and b.bias == pytest.approx(0.5e-5, abs=1e-9) and b.std == pytest.approx(1.4826 * 2e-5, rel=1e-6)
    assert t.get("ETH") == Basis()
    store.close()


# ---- exchange message handling ---------------------------------------------------------------

ASSETS = ["BTC", "ETH", "SOL", "XRP"]


def test_l2_book_tracks_best_levels():
    b = S.L2Book()
    b.load([["100.0", "1"], ["99.5", "2"], ["99.0", "0"]], [["100.5", "1"], ["101.0", "3"]])
    assert (b.best_bid, b.best_ask) == (100.0, 100.5)
    b.set(True, 100.2, 0.5)
    assert b.best_bid == 100.2
    b.set(True, 100.2, 0.0)
    assert b.best_bid == 100.0
    b.set(False, 100.5, 0.0)
    assert b.best_ask == 101.0
    b.set(False, 100.5, 0.0)                 # deleting an absent level is harmless
    b.set(True, 98.0, 4.0)
    assert (b.best_bid, b.best_ask) == (100.0, 101.0)


def test_coinbase_handler():
    ex = S.Coinbase(ASSETS)
    ex.reset()
    assert ex.subscriptions()[0]["product_ids"] == ["BTC-USD", "ETH-USD", "SOL-USD", "XRP-USD"]
    ex.handle({"type": "snapshot", "product_id": "BTC-USD", "bids": [["60448.67", "0.1"], ["60440.47", "0.2"]],
               "asks": [["60448.68", "0.05"], ["60449.39", "0.2"]]}, 10.0)
    assert ex.quotes["BTC"].mid == pytest.approx(60448.675) and ex.quotes["BTC"].ts == 10.0
    ex.handle({"type": "l2update", "product_id": "BTC-USD", "time": "2026-11-26T06:51:26.890428Z",
               "changes": [["buy", "60448.67", "0.00000000"], ["sell", "60448.68", "0.00000000"]]}, 11.0)
    q = ex.quotes["BTC"]
    assert (q.bid, q.ask, q.ts) == (60440.47, 60449.39, 11.0)
    ex.handle({"type": "heartbeat", "product_id": "BTC-USD", "sequence": 1, "time": "x"}, 12.5)
    assert ex.quotes["BTC"].ts == 12.5 and "ETH" not in ex.quotes and ex.clock_skew is None
    ex.handle({"type": "heartbeat", "product_id": "BTC-USD", "time": "2026-11-26T06:50:58.000000Z"}, 1795675858.25)
    assert ex.clock_skew == pytest.approx(0.25)
    with pytest.raises(RuntimeError):
        ex.handle({"type": "error", "message": "Failed to subscribe"}, 13.0)


def test_kraken_handler():
    ex = S.Kraken(ASSETS)
    assert ex.subscriptions()[0]["params"]["symbol"] == ["BTC/USD", "ETH/USD", "SOL/USD", "XRP/USD"]
    ex.handle({"channel": "ticker", "type": "snapshot", "data": [
        {"symbol": "ETH/USD", "bid": 1684.56, "bid_qty": 5.2, "ask": 1684.57, "ask_qty": 0.4, "last": 1684.57}]}, 5.0)
    assert ex.quotes["ETH"].mid == pytest.approx(1684.565)
    ex.handle({"channel": "heartbeat"}, 6.0)
    ex.handle({"channel": "status", "type": "update", "data": [{"system": "online"}]}, 6.0)
    assert ex.quotes["ETH"].ts == 5.0
    with pytest.raises(RuntimeError):
        ex.handle({"method": "subscribe", "success": False, "error": "Currency pair not supported"}, 7.0)


def test_bitstamp_handler():
    ex = S.Bitstamp(ASSETS)
    assert ex.subscriptions()[3] == {"event": "bts:subscribe", "data": {"channel": "order_book_xrpusd"}}
    ex.handle({"event": "bts:subscription_succeeded", "channel": "order_book_xrpusd", "data": {}}, 1.0)
    ex.handle({"event": "data", "channel": "order_book_xrpusd", "data": {
        "timestamp": "1795675903", "bids": [["0.94874", "2450.0"], ["0.94870", "6611.9"]],
        "asks": [["0.94890", "100.0"], ["0.94900", "5.0"]]}}, 2.0)
    assert ex.quotes["XRP"].mid == pytest.approx(0.94882)
    with pytest.raises(RuntimeError):
        ex.handle({"event": "bts:request_reconnect", "channel": "", "data": ""}, 3.0)


def test_gemini_handler():
    ex = S.Gemini(ASSETS)
    ex.reset()
    assert ex.subscriptions()[0]["subscriptions"][0]["symbols"] == ["BTCUSD", "ETHUSD", "SOLUSD", "XRPUSD"]
    ex.handle({"type": "l2_updates", "symbol": "SOLUSD", "auction_events": [], "trades": [],
               "changes": [["buy", "70.518", "1.48"], ["buy", "70.5", "700.0"], ["sell", "70.572", "180.7"],
                           ["sell", "70.578", "3.0"]]}, 1.0)
    assert ex.quotes["SOL"].mid == pytest.approx(70.545)
    ex.handle({"type": "l2_updates", "symbol": "SOLUSD", "changes": [["sell", "70.572", "0.0"]]}, 2.0)
    assert (ex.quotes["SOL"].ask, ex.quotes["SOL"].ts) == (70.578, 2.0)
    ex.handle({"type": "heartbeat", "timestamp": 1795675924822}, 3.0)
    ex.handle({"type": "trade", "symbol": "SOLUSD", "price": "70.5", "quantity": "1"}, 3.0)
    assert ex.quotes["SOL"].ts == 2.0


def test_crossed_book_is_not_quoted_and_forces_resync():
    ex = S.Kraken(ASSETS)
    ex.update("BTC", 100.0, 100.1, 1.0)
    ex.update("BTC", 100.3, 100.2, 2.0)                    # crossed: keep the last good quote
    assert (ex.quotes["BTC"].bid, ex.quotes["BTC"].ts) == (100.0, 1.0)
    ex.touch("BTC", 2.5)
    assert ex.quotes["BTC"].ts == 1.0                      # and do not pretend it is confirmed
    with pytest.raises(RuntimeError):
        ex.update("BTC", 100.3, 100.2, 5.5)
    ex2 = S.Kraken(ASSETS)
    ex2.update("BTC", 100.3, 100.2, 2.0)
    ex2.update("BTC", 100.0, 100.1, 3.0)                   # uncrossed again: all is forgiven
    ex2.update("BTC", 100.3, 100.2, 9.0)
    assert ex2.quotes["BTC"].ts == 3.0


# ---- spot feed: staleness, n_sources, stats --------------------------------------------------

CFG = {"exchanges": ["coinbase", "kraken", "bitstamp", "gemini"], "stale_after": 5.0,
       "sigma_lookbacks": [60, 300, 1800], "ret_lookbacks": [10, 60, 300]}


def _feed(now, mids, ages):
    f = S.SpotFeed(CFG, ASSETS)
    for ex in f.exchanges:
        if ex.name in mids:
            ex.update("BTC", mids[ex.name] - 0.5, mids[ex.name] + 0.5, now - ages[ex.name])
            ex.last_msg = now - ages[ex.name]
    return f


def test_spot_drops_stale_exchanges_and_reports_sources():
    now = 1_000_000.0
    mids = {"coinbase": 60000.0, "kraken": 60010.0, "bitstamp": 60004.0, "gemini": 60030.0}
    f = _feed(now, mids, {"coinbase": 0.2, "kraken": 0.5, "bitstamp": 1.0, "gemini": 0.1})
    s = f.spot("BTC", now)
    assert s.n_sources == 4 and s.price == pytest.approx(60007.0) and s.sources == mids
    assert s.ts == pytest.approx(now - 0.1)                 # freshest input
    assert s.sigma == {} and s.ret == {}                    # nothing sampled yet: warming up is visible

    f = _feed(now, mids, {"coinbase": 0.2, "kraken": 0.5, "bitstamp": 1.0, "gemini": 6.0})
    s = f.spot("BTC", now)
    assert s.n_sources == 3 and "gemini" not in s.sources and s.price == 60004.0

    f = _feed(now, mids, {"coinbase": 7.0, "kraken": 9.0, "bitstamp": 1.0, "gemini": 2.0})
    s = f.spot("BTC", now)
    assert s.n_sources == 2 and s.price == pytest.approx(60017.0) and s.ts == pytest.approx(now - 1.0)

    f = _feed(now, mids, {"coinbase": 7.0, "kraken": 9.0, "bitstamp": 4.0, "gemini": 20.0})
    s = f.spot("BTC", now)
    assert s.n_sources == 1 and s.price == 60004.0 and s.ts == pytest.approx(now - 4.0)

    f = _feed(now, mids, {"coinbase": 7.0, "kraken": 9.0, "bitstamp": 14.0, "gemini": 20.0})
    assert f.spot("BTC", now) is None and f.spot("ETH", now) is None
    assert f.health(now)["kraken"][0] is False


def test_quote_confirmed_by_connection_liveness_up_to_max_quiet():
    now = 1_000_000.0
    f = S.SpotFeed(CFG, ASSETS)
    kr = next(e for e in f.exchanges if e.name == "kraken")
    kr.update("XRP", 0.9488, 0.9490, now - 12.0)            # top of book unchanged for 12 s ...
    kr.last_msg = now - 0.3                                 # ... on a connection that is talking
    s = f.spot("XRP", now)
    assert s is not None and s.n_sources == 1 and s.ts == pytest.approx(now - 0.3)
    kr.quotes["XRP"].ts = now - 40.0                        # nothing about XRP itself for 40 s: stale anyway
    assert f.spot("XRP", now) is None
    kr.quotes["XRP"].ts = now - 12.0
    kr.last_msg = now - 6.0                                 # connection gone quiet: stale
    assert f.spot("XRP", now) is None


def test_sampling_fills_sigma_and_ret():
    f = S.SpotFeed(CFG, ["BTC"])
    prices = _walk(400, seed=5, p0=60000.0)
    for i, p in enumerate(prices):
        f.add_sample("BTC", 1_000_000 + i, p)
    now = 1_000_399.2
    for ex in f.exchanges:
        ex.update("BTC", prices[-1] - 0.5, prices[-1] + 0.5, now)
        ex.last_msg = now
    s = f.spot("BTC", now)
    rets = [math.log(b / a) for a, b in zip(prices, prices[1:])]
    assert set(s.sigma) == {"60", "300"}                    # 1800 not computable yet -> omitted
    assert s.sigma["60"] == pytest.approx(statistics.stdev(rets[-60:]), rel=1e-3)
    assert s.sigma["300"] == pytest.approx(statistics.stdev(rets[-300:]), rel=1e-3)
    assert set(s.ret) == {"10", "60", "300"}
    assert s.ret["60"] == pytest.approx(math.log(prices[-1] / prices[-61]), abs=1e-7)
    assert f.window("BTC", 1_000_400.0, now).n == 60
    assert f.seed("BTC", [(1_000_100.3, 1.0), (1_000_400.4, 60010.0)]) == 1     # only what is new


# ---- store round trip --------------------------------------------------------------------------

def _tick(ts, market, **kw):
    base = dict(
        ts=ts, market=market,
        book=Book(ts=ts - 0.012, yes_bids=((0.51, 8049.44), (0.5, 2773.45)), no_bids=((0.48, 4512.56),)),
        spot=Spot(ts=ts - 0.2, price=60443.075, n_sources=4,
                  sources={"coinbase": 60443.075, "kraken": 60449.05, "bitstamp": 60444.1, "gemini": 60423.0},
                  sigma={"60": 4.123e-05, "300": 3.9e-05}, ret={"10": -1.2e-06, "60": 0.0001234}),
        window=SettleWindow(elapsed=12.5, avg_so_far=60440.123456789, n=12),
        basis=Basis(bias=-1.3e-05, std=2.2e-05, n=17),
        trades=(Trade(ts - 0.9, 0.52, 7.62, "yes"), Trade(ts - 0.4, 0.51, 3.0, "no")),
    )
    base.update(kw)
    return Tick(**base)


def test_codec_round_trip_through_recorder_and_replay(tmp_path):
    store = Store(tmp_path / "rt.db")
    rec = Recorder(store)
    a = MarketInfo("KXBTC15M-A", "KXBTC15M", "BTC", 1000.0, 1900.0, 60412.37)
    b = MarketInfo("KXBTC15M-B", "KXBTC15M", "BTC", 1900.0, 2800.0, 60481.8)       # follows A
    e = MarketInfo("KXETH15M-A", "KXETH15M", "ETH", 1000.0, 1900.0, None, "quadratic_with_maker_fees", 0.5)
    for m in (a, b, e):
        rec.market(m)
    b_hidden = MarketInfo("KXBTC15M-B", "KXBTC15M", "BTC", 1900.0, 2800.0, None)
    settle = Settlement(ts=1908.25, market=a, result="yes", expiration_value=60481.8, our_value=60480.95)
    live = [
        _tick(1850.1, a),
        _tick(1850.1, e, book=Book(ts=1850.0), trades=(), spot=Spot(ts=1849.0, price=1685.5, n_sources=1,
                                                                    sources={"kraken": 1685.5})),
        _tick(1899.1, a, window=SettleWindow(elapsed=59.1, avg_so_far=60480.9, n=59)),
        _tick(1900.1, b_hidden, window=SettleWindow(), basis=Basis(), trades=()),
        _tick(1907.1, b_hidden, window=SettleWindow(elapsed=0.0, avg_so_far=None, n=0)),
        settle,
        _tick(1908.25, b),                 # same timestamp as the settlement: comes after it, strike now visible
        _tick(1909.1, b),
    ]
    for ev in live:
        if isinstance(ev, Tick):
            rec.tick(ev)
        else:
            rec.settlement(ev)
    assert rec.flush() == 7
    store.close()

    ro = Store(tmp_path / "rt.db", readonly=True)
    assert list(ReplaySource(ro).events()) == live
    # filters
    assert list(ReplaySource(ro, tickers=["KXETH15M-A"]).events()) == [live[1]]
    assert list(ReplaySource(ro, start_ts=1900.0, end_ts=1908.25).events()) == live[3:7]
    assert list(ReplaySource(ro, start_ts=1908.5).events()) == [live[7]]
    assert list(ReplaySource(ro, tickers=[]).events()) == []
    got = [ev for ev in ReplaySource(ro, tickers=["KXBTC15M-A"]).events()]
    assert got == [live[0], live[2], settle]
    ro.close()


def test_strike_visibility_rule():
    assert strike_visible_from(1900.0, False, None) == -math.inf          # no previous market on record
    assert strike_visible_from(1900.0, True, 1908.2) == 1908.2            # when the previous one settled
    assert strike_visible_from(1900.0, True, None) == 1900.0 + STRIKE_REVEAL_TIMEOUT
    assert strike_visible_from(1900.0, True, 5000.0) == 1900.0 + STRIKE_REVEAL_TIMEOUT


def test_replay_streams_many_ticks_in_order(tmp_path):
    store = Store(tmp_path / "big.db")
    rec = Recorder(store)
    ms = [MarketInfo(f"KX{a}15M-A", f"KX{a}15M", a, 0.0, 1e9, 1.0) for a in ("BTC", "ETH", "SOL")]
    for m in ms:
        rec.market(m)
    n = 4200                                    # > 2 chunks of 5000 rows in total
    for i in range(n):
        for m in ms:
            rec.tick(_tick(1000.0 + i, m, trades=()))
    rec.flush()
    events = ReplaySource(store).events()
    first = next(events)
    assert first.ts == 1000.0 and first.market.ticker == "KXBTC15M-A"
    seen, last = 1, (first.ts, first.market.ticker)
    for ev in events:
        key = (ev.ts, ev.market.ticker)
        assert key > last
        last, seen = key, seen + 1
    assert seen == 3 * n
    store.close()


# ---- LiveSource -> store -> ReplaySource ---------------------------------------------------------

class FakeKalshi:
    """Scripted KalshiFeed: market A closes at `close`, B opens then; A's result shows up 0.3 s
    later and B's floor_strike 0.3 s after that, as on the real API (just faster)."""

    def __init__(self, close: float):
        self.a = MarketInfo("KXBTC15M-A", "KXBTC15M", "BTC", close - 900, close, 100.25)
        self.b = MarketInfo("KXBTC15M-B", "KXBTC15M", "BTC", close, close + 900, None)
        self.close = close
        self.settled_sent = False
        self.n = 0
        self.stopped = False

    async def start(self): ...

    async def stop(self):
        self.stopped = True

    async def refresh(self):
        self.n += 1

    def active(self, now):
        if now < self.close:
            return [self.a]
        return [K.replace(self.b, strike=100.5) if now >= self.close + 0.6 else self.b]

    def market(self, ticker):
        return {"KXBTC15M-A": self.a, "KXBTC15M-B": self.b}.get(ticker)

    def book(self, ticker):
        return Book(ts=round(time.time(), 3), yes_bids=((0.5 + (self.n % 5) / 100, 10.0 + self.n),),
                    no_bids=((0.4, 5.5), (0.39, 7.25)))

    def take_trades(self, ticker):
        return (Trade(round(time.time() - 0.01, 3), 0.55, 1.0 + self.n, "yes"),) if self.n % 3 == 0 else ()

    def take_settled(self):
        if not self.settled_sent and time.time() >= self.close + 0.3:
            self.settled_sent = True
            return [K.SettledMarket(self.a, "yes", 100.5)]
        return []

    def watch_settlement(self, market): ...

    def health(self):
        return True, "{}"


class FakeSpot(S.SpotFeed):
    def __init__(self):
        super().__init__({"exchanges": [], "sigma_lookbacks": [60], "ret_lookbacks": [10]}, ["BTC"])

    async def start(self): ...
    async def stop(self): ...

    def fresh(self, asset, now):
        return {"coinbase": (100.4, now - 0.05), "kraken": (100.6, now - 0.2)}


def test_live_to_replay_round_trip(tmp_path):
    store = Store(tmp_path / "live.db")
    close = float(math.floor(time.time()) + 2)
    kalshi, spot = FakeKalshi(close), FakeSpot()
    for i, sec in enumerate(range(int(close) - 100, int(close))):
        spot.add_sample("BTC", sec, 100.0 + (1.0 if sec >= close - 60 and i % 2 else 0.0))
    src = LiveSource(store, {"tick_interval": 0.1, "book_depth": 5}, {"series": ["KXBTC15M"]}, {}, kalshi=kalshi, spot=spot)

    async def run():
        out = []
        async with contextlib.aclosing(src.events()) as events:
            async for ev in events:
                out.append(ev)
                if ev.ts >= close + 1.0:
                    break
        return out

    live = asyncio.run(run())
    assert kalshi.stopped                                     # clean shutdown reached the feeds

    ticks = [e for e in live if isinstance(e, Tick)]
    settlements = [e for e in live if isinstance(e, Settlement)]
    assert len(settlements) == 1 and len(ticks) >= 20
    s = settlements[0]
    assert s.market.ticker == "KXBTC15M-A" and s.result == "yes" and s.expiration_value == 100.5
    assert s.our_value == pytest.approx(100.5)                # mean of our 60 window samples
    assert close + 0.3 <= s.ts < close + 0.6

    a = [t for t in ticks if t.market.ticker == "KXBTC15M-A"]
    b = [t for t in ticks if t.market.ticker == "KXBTC15M-B"]
    assert a and b and all(t.ts < close for t in a) and all(t.ts >= close for t in b)
    assert min(t.ts for t in b) - max(t.ts for t in a) < 0.3  # rollover without a gap
    assert all(t.market.strike == 100.25 for t in a)
    assert a[-1].window.n > 0 and a[0].spot.sigma.keys() == {"60"} and a[0].spot.n_sources == 2
    # B's strike is unknown until A settles; from that moment it is A's expiration value
    before = [t for t in b if t.ts < s.ts]
    after = [t for t in b if t.ts >= s.ts]
    assert before and after
    assert all(t.market.strike is None for t in before) and all(t.market.strike == 100.5 for t in after)
    assert all(t.basis == Basis() for t in before)
    assert all(t.basis.n == 1 for t in after)                 # the settlement fed the basis tracker
    assert all(0 <= t.ts - t.book.ts < 0.5 and 0 <= t.ts - t.spot.ts < 0.5 for t in ticks)
    assert any(t.trades for t in ticks)

    rows = {r["ticker"]: r for r in store.query("SELECT * FROM markets")}
    assert rows["KXBTC15M-A"]["result"] == "yes" and rows["KXBTC15M-A"]["our_value"] == pytest.approx(100.5)
    assert rows["KXBTC15M-A"]["settled_ts"] == s.ts and rows["KXBTC15M-B"]["strike"] == 100.5
    assert rows["KXBTC15M-B"]["result"] is None
    assert store.query("SELECT COUNT(*) FROM ticks")[0][0] == len(ticks)
    comps = {r[0] for r in store.query("SELECT DISTINCT component FROM heartbeats")}
    assert {"kalshi", "engine"} <= comps

    replayed = list(ReplaySource(store).events())
    assert replayed == live
    store.close()


def test_live_source_resolves_markets_left_unsettled_by_a_previous_run(tmp_path):
    store = Store(tmp_path / "pending.db")
    now = time.time()
    old = MarketInfo("KXBTC15M-OLD", "KXBTC15M", "BTC", now - 1900, now - 1000, 99.0)
    rec = Recorder(store)
    rec.market(old)
    rec.our_value(old.ticker, 99.4)
    rec.flush()

    class Pending(FakeKalshi):
        def __init__(self):
            super().__init__(float(math.floor(time.time()) + 500))
            self.watched = []

        def watch_settlement(self, market):
            self.watched.append(market)

        def take_settled(self):
            if self.watched and not self.settled_sent:
                self.settled_sent = True
                return [K.SettledMarket(self.watched[0], "no", 99.5)]
            return []

    kalshi = Pending()
    src = LiveSource(store, {"tick_interval": 0.05}, {"series": ["KXBTC15M"]}, {}, kalshi=kalshi, spot=FakeSpot())

    async def run():
        async with contextlib.aclosing(src.events()) as events:
            async for ev in events:
                if isinstance(ev, Settlement):
                    return ev

    s = asyncio.run(asyncio.wait_for(run(), 5))
    assert kalshi.watched == [old]
    assert (s.market, s.result, s.expiration_value, s.our_value) == (old, "no", 99.5, 99.4)
    row = store.query("SELECT result, our_value, settled_ts FROM markets WHERE ticker='KXBTC15M-OLD'")[0]
    assert row["result"] == "no" and row["our_value"] == 99.4 and row["settled_ts"] == s.ts
    store.close()


# ---- KalshiRestFeed against a fake API (httpx.MockTransport, no network) -------------------------

import httpx  # noqa: E402


def _iso(ts: float) -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(ts))


class FakeApi:
    """Just enough of the public API: one open market, the next one initialized, per-request scripting."""

    def __init__(self):
        now = time.time()
        self.open_ts = math.floor(now / 900) * 900.0
        self.cur = "KXBTC15M-CUR"
        self.nxt = "KXBTC15M-NXT"
        self.markets = {
            self.cur: dict(MARKET, ticker=self.cur, open_time=_iso(self.open_ts), close_time=_iso(self.open_ts + 900)),
            self.nxt: dict(MARKET, ticker=self.nxt, status="initialized", floor_strike=None,
                           open_time=_iso(self.open_ts + 900), close_time=_iso(self.open_ts + 1800)),
        }
        self.trades: list[dict] = []
        self.calls: list[tuple[str, list]] = []
        self.fail: dict[str, list[int]] = {}       # path -> status codes to return first

    def trade(self, tid, ts, price="0.5200", count="1.00", side="yes"):
        frac = f"{ts % 1:.6f}"[1:]
        return {"trade_id": tid, "ticker": self.cur, "created_time": _iso(ts)[:-1] + frac + "Z",
                "yes_price_dollars": price, "no_price_dollars": "0.4800", "count_fp": count,
                "taker_side": side, "taker_outcome_side": side}

    def handler(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path.split("/trade-api/v2", 1)[1]
        q = request.url.params
        self.calls.append((path, list(q.multi_items())))
        assert request.method == "GET" and "authorization" not in request.headers
        assert not any(h.lower().startswith("kalshi-access") for h in request.headers)
        if self.fail.get(path):
            return httpx.Response(self.fail[path].pop(0), json={"error": {"code": "x"}})
        if path == "/series/KXBTC15M":
            return httpx.Response(200, json={"series": {"fee_type": "quadratic_with_maker_fees", "fee_multiplier": 0.5}})
        if path == "/markets":
            return httpx.Response(200, json={"markets": list(self.markets.values()), "cursor": ""})
        if path == "/markets/orderbooks":
            return httpx.Response(200, headers={"x-ratelimit-cost": "10", "x-ratelimit-remaining": "590"}, json={
                "orderbooks": [dict(ORDERBOOK, ticker=t) if t == self.cur else {"ticker": t, "orderbook_fp": {}}
                               for t in q.get_list("tickers")]})
        if path == "/markets/trades":
            lim, min_ts = int(q["limit"]), float(q.get("min_ts", 0))
            rows = sorted((t for t in self.trades if K.parse_time(t["created_time"]) >= min_ts),
                          key=lambda t: t["created_time"], reverse=True)
            start = int(q.get("cursor", 0))
            page = rows[start:start + lim]
            more = start + lim < len(rows)
            return httpx.Response(200, headers={"x-ratelimit-cost": "50"},
                                  json={"trades": page, "cursor": str(start + lim) if more else ""})
        if path.endswith("/orderbook"):
            return httpx.Response(200, headers={"x-ratelimit-cost": "10"}, json=ORDERBOOK)
        if path.startswith("/markets/"):
            return httpx.Response(200, json={"market": self.markets[path.rsplit("/", 1)[1]]})
        return httpx.Response(404, json={})


def _rest_feed(api: FakeApi, **cfg):
    client = httpx.AsyncClient(transport=httpx.MockTransport(api.handler))
    rest = K.KalshiRest("https://example.test/trade-api/v2", client=client, budget_rate=1e6, budget_burst=1e6)
    return K.KalshiRestFeed({"series": ["KXBTC15M"], **cfg}, tick_interval=1.0, book_depth=3, rest=rest)


def test_rest_feed_discovery_books_trades_and_settlement(monkeypatch):
    api = FakeApi()
    monkeypatch.setattr(K, "TRADES_PAGE", 4)

    async def run():
        feed = _rest_feed(api, aggregate_trades=False)
        await feed._load_series("KXBTC15M")
        await feed._load_schedule("KXBTC15M")
        now = time.time()

        # discovery: the open market with fees from the series, the next one known but not active
        (cur,) = feed.active(now)
        assert cur == MarketInfo(api.cur, "KXBTC15M", "BTC", api.open_ts, api.open_ts + 900, 60412.37,
                                 "quadratic_with_maker_fees", 0.5)
        nxt = feed.market(api.nxt)
        assert nxt.strike is None and nxt.open_ts == api.open_ts + 900
        assert [m.ticker for m in feed.active(api.open_ts + 900.5)] == [api.nxt]      # rollover by the clock

        # books: one batch request, truncated to book_depth, receive-time stamped
        assert feed.book(api.cur) is None
        await feed.refresh()
        b = feed.book(api.cur)
        assert b.yes_bids == ((0.51, 8049.44), (0.5, 2773.45), (0.49, 2882.48)) and b.best_ask("yes") == 0.52
        assert 0 <= time.time() - b.ts < 1.0
        assert api.calls[-1] == ("/markets/orderbooks", [("tickers", api.cur)])
        assert feed.health()[0] is True

        # trades: only prints after we started, deduped across polls, paginated, oldest first
        m = feed._m[api.cur]
        m.trades_from = now - 10
        api.trades = [api.trade("old", now - 60)] + [api.trade(f"t{i}", now - 5 + i * 0.5) for i in range(6)]
        await feed._poll_trades(m)
        got = feed.take_trades(api.cur)
        assert len(got) == 6 and [t.ts for t in got] == sorted(t.ts for t in got)
        assert feed.take_trades(api.cur) == ()
        api.trades.append(api.trade("t6", now - 1.0, price="0.5300", count="2.50", side="no"))
        await feed._poll_trades(m)
        assert feed.take_trades(api.cur) == (Trade(pytest.approx(now - 1.0, abs=1e-3), 0.53, 2.5, "no"),)
        await feed._poll_trades(m)
        assert feed.take_trades(api.cur) == ()

        # a failed page must not lose prints: the whole poll is retried later
        api.trades += [api.trade(f"u{i}", now - 0.9 + i * 0.1) for i in range(7)]
        calls_before = len(api.calls)
        api.fail["/markets/trades"] = []
        orig = api.handler

        def flaky(request):
            if request.url.path.endswith("/markets/trades") and "cursor" in request.url.params:
                return httpx.Response(500, json={})
            return orig(request)
        feed.rest.client = httpx.AsyncClient(transport=httpx.MockTransport(flaky))
        with pytest.raises(K.KalshiError):
            await feed._poll_trades(m)
        assert feed.take_trades(api.cur) == ()
        feed.rest.client = httpx.AsyncClient(transport=httpx.MockTransport(orig))
        await feed._poll_trades(m)
        assert len(feed.take_trades(api.cur)) == 7 and len(api.calls) > calls_before

        # settlement: result + expiration_value appear on the closed market -> exactly one SettledMarket
        m.info = K.replace(m.info, open_ts=now - 900, close_ts=now - 2)
        assert feed.active(time.time()) == []
        await feed._poll_meta(m)
        assert feed.take_settled() == []
        api.markets[api.cur].update(status="finalized", result="no", expiration_value="60393.59")
        await feed._poll_meta(m)
        await feed._poll_meta(m)
        (s,) = feed.take_settled()
        assert (s.market.ticker, s.result, s.expiration_value) == (api.cur, "no", 60393.59)
        assert feed.take_settled() == []

        # the next market's strike shows up a few seconds after it opens
        n = feed._m[api.nxt]
        n.info = K.replace(n.info, open_ts=now - 1, close_ts=now + 899)
        await feed._poll_meta(n)
        assert feed.market(api.nxt).strike is None
        api.markets[api.nxt]["floor_strike"] = 60393.59
        await feed._poll_meta(n)
        assert feed.market(api.nxt).strike == 60393.59
        await feed.stop()

    asyncio.run(run())


def test_rest_client_retries_429_and_5xx_but_not_4xx():
    api = FakeApi()

    async def run():
        feed = _rest_feed(api)
        rest = feed.rest
        api.fail["/series/KXBTC15M"] = [429, 503]
        d = await rest.get("/series/KXBTC15M", retries=2)
        assert d["series"]["fee_multiplier"] == 0.5
        assert rest.stats.rate_limited == 1 and rest.stats.errors == 1 and rest.stats.requests == 3

        api.fail["/markets/trades"] = [429]
        with pytest.raises(K.KalshiRateLimited):
            await rest.get("/markets/trades", {"limit": 1}, retries=1, retries_429=0)
        assert rest.server_headroom() == 0.0                    # a 429 means the shared bucket is empty

        api.fail["/markets/orderbooks"] = [429, 429]            # order books get two quick retries
        await feed._load_schedule("KXBTC15M")
        await feed.refresh()
        assert feed.book(api.cur) is not None and feed.book_errors == 0
        assert rest.server_headroom() == 590.0

        api.fail["/markets/orderbooks"] = [400]                 # batch rejected -> per-market fallback
        feed._m[api.cur].book = None
        n_before = len(api.calls)
        await feed.refresh()
        assert [c[0] for c in api.calls[n_before:]] == ["/markets/orderbooks", f"/markets/{api.cur}/orderbook"]
        assert feed.book(api.cur).best_bid("yes") == 0.51

        with pytest.raises(K.KalshiRejected):
            await rest.get("/nope", retries=3)
        assert [c[0] for c in api.calls].count("/nope") == 1

        rest.bucket = K.TokenBucket(rate=1000.0, burst=25.0)    # our own budget never delays the order books ...
        rest.bucket.take(25)
        t0 = time.monotonic()
        await feed.refresh()
        assert time.monotonic() - t0 < 0.05 and rest.bucket._tokens < 0
        await rest.get("/series/KXBTC15M", cost=20)              # ... the other calls wait and pay it back
        assert time.monotonic() - t0 >= 0.02
        await feed.stop()

    asyncio.run(run())


def test_live_source_warns_when_strike_differs_from_previous_settlement(tmp_path, caplog):
    store = Store(tmp_path / "mismatch.db")
    close = float(math.floor(time.time()) + 1)

    class Mismatch(FakeKalshi):
        def active(self, now):
            if now < self.close:
                return [self.a]
            return [K.replace(self.b, strike=100.75) if now >= self.close + 0.5 else self.b]

    src = LiveSource(store, {"tick_interval": 0.1}, {"series": ["KXBTC15M"]}, {}, kalshi=Mismatch(close), spot=FakeSpot())

    async def run():
        out = []
        async with contextlib.aclosing(src.events()) as events:
            async for ev in events:
                out.append(ev)
                if ev.ts >= close + 0.9:
                    return out

    with caplog.at_level("WARNING"):
        live = asyncio.run(asyncio.wait_for(run(), 10))
    assert any("expiration_value" in r.getMessage() and "KXBTC15M-B" in r.getMessage() for r in caplog.records)
    strikes = [t.market.strike for t in live if isinstance(t, Tick) and t.market.ticker == "KXBTC15M-B"]
    assert strikes[0] is None and 100.5 in strikes and strikes[-1] == 100.75      # Kalshi's own number wins
    assert store.query("SELECT strike FROM markets WHERE ticker='KXBTC15M-B'")[0][0] == 100.75
    store.close()
