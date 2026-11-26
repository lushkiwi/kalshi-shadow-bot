-- SQLite schema shared by every module. Times are epoch seconds (REAL, UTC). Prices in dollars.
-- Applied idempotently by kalshi_bot.store.Store on open.

-- ---- recorded market data (owned by feeds / recorder) -------------------------------------
CREATE TABLE IF NOT EXISTS markets (
    ticker          TEXT PRIMARY KEY,
    series          TEXT NOT NULL,
    asset           TEXT NOT NULL,
    open_ts         REAL NOT NULL,
    close_ts        REAL NOT NULL,
    strike          REAL,
    fee_type        TEXT NOT NULL DEFAULT 'quadratic',
    fee_multiplier  REAL NOT NULL DEFAULT 1.0,
    result          TEXT,            -- 'yes' | 'no' once settled
    expiration_value REAL,           -- official BRTI 60s average
    our_value       REAL,            -- our composite 60s average for the same window
    settled_ts      REAL
);
CREATE INDEX IF NOT EXISTS markets_close ON markets(close_ts);

-- One row per Tick handed to strategies. Must hold everything needed to rebuild the Tick
-- exactly, so replay sees what live saw.
CREATE TABLE IF NOT EXISTS ticks (
    ts          REAL NOT NULL,
    ticker      TEXT NOT NULL,
    book_ts     REAL NOT NULL,
    yes_bids    TEXT NOT NULL,       -- JSON [[price,size],...] best first
    no_bids     TEXT NOT NULL,
    spot_ts     REAL NOT NULL,
    spot        REAL NOT NULL,
    n_sources   INTEGER NOT NULL,
    sources     TEXT NOT NULL,       -- JSON {exchange: mid}
    sigma       TEXT NOT NULL,       -- JSON {lookback: vol}
    ret         TEXT NOT NULL,       -- JSON {lookback: log return}
    win_elapsed REAL NOT NULL,
    win_avg     REAL,
    win_n       INTEGER NOT NULL,
    basis_bias  REAL NOT NULL,
    basis_std   REAL NOT NULL,
    basis_n     INTEGER NOT NULL,
    trades      TEXT NOT NULL,       -- JSON [[ts,yes_price,count,taker_side],...] since previous tick
    PRIMARY KEY (ticker, ts)
) WITHOUT ROWID;
CREATE INDEX IF NOT EXISTS ticks_ts ON ticks(ts);

-- ---- shadow trading (owned by the shadow broker) -----------------------------------------
-- `run` separates live shadow trading ('live') from replays ('replay:<label>').
CREATE TABLE IF NOT EXISTS orders (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    run         TEXT NOT NULL DEFAULT 'live',
    ts          REAL NOT NULL,       -- decision time
    strategy    TEXT NOT NULL,
    version     TEXT NOT NULL,
    ticker      TEXT NOT NULL,
    side        TEXT NOT NULL,       -- 'yes' | 'no'
    kind        TEXT NOT NULL,       -- 'taker' | 'maker'
    price       REAL NOT NULL,       -- limit price
    qty         REAL NOT NULL,
    status      TEXT NOT NULL,       -- 'pending' | 'resting' | 'filled' | 'partial' | 'missed' | 'cancelled'
    filled_qty  REAL NOT NULL DEFAULT 0,
    reason      TEXT NOT NULL DEFAULT '',
    meta        TEXT NOT NULL DEFAULT '{}',  -- JSON from OrderIntent.meta (+ tau, mid, spot at decision)
    closed_ts   REAL
);
CREATE INDEX IF NOT EXISTS orders_strat ON orders(run, strategy, version, ts);
CREATE INDEX IF NOT EXISTS orders_ticker ON orders(run, ticker);

CREATE TABLE IF NOT EXISTS fills (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    run         TEXT NOT NULL DEFAULT 'live',
    order_id    INTEGER NOT NULL REFERENCES orders(id),
    ts          REAL NOT NULL,       -- fill time
    strategy    TEXT NOT NULL,
    version     TEXT NOT NULL,
    ticker      TEXT NOT NULL,
    side        TEXT NOT NULL,
    kind        TEXT NOT NULL,
    price       REAL NOT NULL,       -- average fill price
    qty         REAL NOT NULL,
    fee         REAL NOT NULL,
    -- filled in at settlement
    result      TEXT,                -- market result 'yes' | 'no'
    payout      REAL,                -- qty if side == result else 0
    pnl         REAL                 -- payout - price*qty - fee
);
CREATE INDEX IF NOT EXISTS fills_strat ON fills(run, strategy, version, ts);
CREATE INDEX IF NOT EXISTS fills_ticker ON fills(run, ticker);
CREATE INDEX IF NOT EXISTS fills_order ON fills(order_id);

-- Every strategy version that has ever run, with its params, so results stay attributable.
CREATE TABLE IF NOT EXISTS strategy_versions (
    strategy    TEXT NOT NULL,
    version     TEXT NOT NULL,
    kind        TEXT NOT NULL,       -- strategy class/type key
    params      TEXT NOT NULL,       -- JSON
    first_ts    REAL NOT NULL,
    PRIMARY KEY (strategy, version)
);

-- Feed health: one row per minute per component, for uptime/gap reporting.
CREATE TABLE IF NOT EXISTS heartbeats (
    ts          REAL NOT NULL,
    component   TEXT NOT NULL,       -- e.g. 'kalshi', 'spot:coinbase', 'engine'
    ok          INTEGER NOT NULL,
    detail      TEXT NOT NULL DEFAULT '',
    PRIMARY KEY (component, ts)
) WITHOUT ROWID;
