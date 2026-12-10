# Kalshi 15-minute crypto shadow-trading report - run `live`

- Generated: 2026-12-10 11:31Z, after the bot was stopped on 2026-11-27 02:35Z
- Window: start to 2026-11-27 03:00Z. trading statistics: markets with close_ts in [since, until); tick statistics: ticks with ts in [since, until)
- Database: `data/kalshi.db` (not published)
- SHADOW ONLY: every order and fill in this report is simulated.

## Summary

> **Read before acting.** Every P&L below carries a 95% confidence interval computed over 15-minute windows (the four assets in a window are one correlated bet). **A CI that includes 0 means the result is indistinguishable from luck** - do not tune parameters to it. 6 strategy version(s) are being compared, so about 0.15 false 'promising' labels are expected by chance; Bonferroni threshold p < 0.0083.

**Verdicts** (rules in section 2)

| strategy | VERDICT | windows | fills | net P&L $ | 95% CI of total $ | t | why |
|---|---|---|---|---|---|---|---|
| ctl_fav_extreme v1 | **insufficient data** | 42 | 72 | +18.72 | [-36.04, +50.65] | +0.74 | 42 windows < 100; 72 fills < 100; only 41 winning / 1 losing windows (need 5 of each) |
| ctl_favorite v1 | **insufficient data** | 57 | 153 | +27.69 | [-44.23, +91.65] | +0.79 | 57 windows < 100 |
| ctl_random v1 | **insufficient data** | 67 | 298 | -73.98 | [-231.55, +68.08] | -0.94 | 67 windows < 100 |
| fv_late v1 | **insufficient data** | 31 | 83 | -155.78 | [-265.31, -46.83] | -2.73 | 31 windows < 100; 83 fills < 100 |
| fv_maker v1 | **insufficient data** | 67 | 1873 | -276.88 | [-652.36, +98.67] | -1.38 | 67 windows < 100 |
| fv_taker v1 | **insufficient data** | 33 | 72 | -57.19 | [-163.99, +40.80] | -1.08 | 33 windows < 100; 72 fills < 100 |

**Alerts (10)**
- tick coverage for BTC is 89.3% over the report window
- tick coverage for ETH is 89.3% over the report window
- tick coverage for SOL is 89.3% over the report window
- tick coverage for XRP is 89.3% over the report window
- 8 tick gap(s) longer than 60s in the last 24h (total 580.3 asset-minutes)
- 4 market(s) still unsettled more than 10 min after close (oldest KXBTC15M-26NOV262145-45)
- heartbeat failures for engine: 8 of 1131 (8 in the last 24h)
- heartbeat failures for kalshi: 120 of 1131 (120 in the last 24h)
- heartbeat failures for spot:kraken: 3 of 1131 (3 in the last 24h)
- 28 fill(s) are still unsettled although their market closed (see unsettled exposure)

## 1. Data health

- DB size: 182.8 MB; configured tick cadence: 1.00s per market
- Ticks: 241,640 from 2026-11-26 07:47Z to 2026-11-27 02:34Z (span 18.8h); **last tick age: 13.4d** relative to report time
- expected = seconds / tick_interval (1s) per asset, i.e. assumes exactly one open market per asset at all times
- Tickers with ticks: 272; markets inside the tick span with zero ticks: 0; tickers with ticks but no `markets` row: 0

**Tick coverage per asset**

| asset | ticks | expected | coverage (window) | coverage (last 24h) | gap time last 24h |
|---|---|---|---|---|---|
| BTC | 60,410 | 67,642 | 89.3% | 87.4% | 2.4h |
| ETH | 60,410 | 67,642 | 89.3% | 87.4% | 2.4h |
| SOL | 60,410 | 67,642 | 89.3% | 87.4% | 2.4h |
| XRP | 60,410 | 67,642 | 89.3% | 87.4% | 2.4h |

**Coverage per UTC day** (last 2 of 2 days)

| day | BTC | ETH | SOL | XRP |
|---|---|---|---|---|
| 2026-11-26 | 87.6% | 87.6% | 87.6% | 87.6% |
| 2026-11-27 | 99.9% | 99.9% | 99.9% | 99.9% |

**Coverage per hour, last 24h** (2026-11-26 07:47Z to 2026-11-27 03:00Z; partial hours are pro-rated)

| hour (UTC) | BTC | ETH | SOL | XRP |
|---|---|---|---|---|
| 2026-11-26 07:00Z | 98% | 98% | 98% | 98% |
| 2026-11-26 08:00Z | 0% | 0% | 0% | 0% |
| 2026-11-26 09:00Z | 0% | 0% | 0% | 0% |
| 2026-11-26 10:00Z | 100% | 100% | 100% | 100% |
| 2026-11-26 11:00Z | 100% | 100% | 100% | 100% |
| 2026-11-26 12:00Z | 100% | 100% | 100% | 100% |
| 2026-11-26 13:00Z | 100% | 100% | 100% | 100% |
| 2026-11-26 14:00Z | 100% | 100% | 100% | 100% |
| 2026-11-26 15:00Z | 100% | 100% | 100% | 100% |
| 2026-11-26 16:00Z | 100% | 100% | 100% | 100% |
| 2026-11-26 17:00Z | 100% | 100% | 100% | 100% |
| 2026-11-26 18:00Z | 100% | 100% | 100% | 100% |
| 2026-11-26 19:00Z | 100% | 100% | 100% | 100% |
| 2026-11-26 20:00Z | 100% | 100% | 100% | 100% |
| 2026-11-26 21:00Z | 100% | 100% | 100% | 100% |
| 2026-11-26 22:00Z | 100% | 100% | 100% | 100% |
| 2026-11-26 23:00Z | 100% | 100% | 100% | 100% |
| 2026-11-27 00:00Z | 100% | 100% | 100% | 100% |
| 2026-11-27 01:00Z | 100% | 100% | 100% | 100% |
| 2026-11-27 02:00Z | 58% | 58% | 58% | 58% |

**Gaps longer than 60s in the last 24h: 8**

| asset | from | to | length |
|---|---|---|---|
| BTC | 07:59:59Z 2026-11-26 | 10:00:00Z | 2.0h |
| ETH | 07:59:59Z 2026-11-26 | 10:00:00Z | 2.0h |
| SOL | 07:59:59Z 2026-11-26 | 10:00:00Z | 2.0h |
| XRP | 07:59:59Z 2026-11-26 | 10:00:00Z | 2.0h |
| BTC | 02:34:57Z 2026-11-27 | end of window (still open) | 25.0min |
| ETH | 02:34:57Z 2026-11-27 | end of window (still open) | 25.0min |
| SOL | 02:34:57Z 2026-11-27 | end of window (still open) | 25.0min |
| XRP | 02:34:57Z 2026-11-27 | end of window (still open) | 25.0min |

**Markets**

Seen 272, settled 268, not yet closed 0, **unsettled past close 4** (of which overdue > 10 min: 4). Closes from 2026-11-26 08:00Z to 2026-11-27 02:45Z. Settlement lag: median 10s, max 2.1h.

| asset | seen | expected by span | seen/expected | settled | not yet closed | unsettled past close | overdue |
|---|---|---|---|---|---|---|---|
| BTC | 68 | 76 | 89.5% | 67 | 0 | 1 | 1 |
| ETH | 68 | 76 | 89.5% | 67 | 0 | 1 | 1 |
| SOL | 68 | 76 | 89.5% | 67 | 0 | 1 | 1 |
| XRP | 68 | 76 | 89.5% | 67 | 0 | 1 | 1 |

Overdue: KXBTC15M-26NOV262145-45 (19247 min), KXETH15M-26NOV262145-45 (19247 min), KXSOL15M-26NOV262145-45 (19247 min), KXXRP15M-26NOV262145-45 (19247 min)

**Heartbeats** (one row per minute per component)

| component | rows | failures | failure rate | failures 24h | missing minutes | last seen | age | last failure |
|---|---|---|---|---|---|---|---|---|
| engine | 1131 | 8 | 0.7% | 8 | 0 | 2026-11-27 02:34Z | 13.4d | 2026-11-27 02:33Z {"ticks":232,"open":4,"lag":0.993,"cycle":1.517,"skipped":2,"sampler_lag":1.007} |
| kalshi | 1131 | 120 | 10.6% | 120 | 0 | 2026-11-27 02:34Z | 13.4d | 2026-11-26 09:59Z {"req":5499,"err":32,"429":0,"tok":34330,"open":0,"book_age":7140.9,"book_err":0,"trade_skip":0,"pending":4,"last":"ReadTimeout: "} |
| spot:bitstamp | 1131 | 0 | 0.0% | 0 | 0 | 2026-11-27 02:34Z | 13.4d | - |
| spot:coinbase | 1131 | 0 | 0.0% | 0 | 0 | 2026-11-27 02:34Z | 13.4d | - |
| spot:gemini | 1131 | 0 | 0.0% | 0 | 0 | 2026-11-27 02:34Z | 13.4d | - |
| spot:kraken | 1131 | 3 | 0.3% | 3 | 0 | 2026-11-27 02:34Z | 13.4d | 2026-11-26 08:04Z {"fresh":0,"of":4,"conn":1,"msgs":30867,"stale":["BTC","ETH","SOL","XRP"]} |

**Basis: our 60s average vs the official settlement value** (measurement error of our price feed)

| asset | n | median bps | MAD bps | mean bps | std bps | max |bps| | result disagreements |
|---|---|---|---|---|---|---|---|
| BTC | 67 | +0.00 | 0.17 | +0.02 | 0.32 | 0.83 | 0/67 (0.0%) |
| ETH | 67 | -1.45 | 0.72 | -1.37 | 1.02 | 4.00 | 1/67 (1.5%) |
| SOL | 67 | -1.55 | 0.42 | -1.63 | 0.60 | 2.88 | 1/67 (1.5%) |
| XRP | 67 | -1.76 | 0.47 | -1.73 | 0.81 | 3.30 | 4/67 (6.0%) |
| ALL | 268 | -1.33 | 0.84 | -1.18 | 1.01 | 4.00 | 6/268 (2.2%) |

bps = (our_value / expiration_value - 1) * 1e4. 'result disagreements' = settled markets where our own 60s average falls on the other side of the strike from the official result. Settled markets missing values: 0 of 268.

## 2. Strategy scoreboard (settled fills only)

**Verdict rules**
- Unit of analysis: net P&L per 15-minute window (all assets with the same close_ts summed into one number). Only windows in which the strategy has at least one settled fill count.
- 'no settled fills': zero settled fills.
- 'insufficient data': fewer than 100 windows, or fewer than 100 settled fills, or fewer than 5 winning windows, or fewer than 5 losing windows (if one tail has barely been observed the variance is underestimated, e.g. favourites that have not lost yet), or zero variance.
- 'promising (CI excludes 0)': otherwise, if the bootstrap 95% CI of mean P&L per window is entirely above 0 AND clustered t >= 2.
- 'likely negative': otherwise, if the CI is entirely below 0 AND t <= -2.
- 'no evidence of edge': everything else (the CI includes 0: indistinguishable from luck).
- Bootstrap: percentile method, 2000 resamples of whole windows, fixed seed 20261126.
- 'Bonf.' = two-sided p < 0.05/K where K = number of strategy versions with settled fills in this report. A 'promising' row that fails Bonferroni is a candidate, not a finding.

**2a. Is there an edge? P&L per 15-minute window with uncertainty** (67 settled windows in the report window)

| strategy | VERDICT | windows (won/lost) | mean $/window ± SE | t | p (2-sided) | 95% CI mean $/window | 95% CI total $ | 95% CI ROI | Bonf. |
|---|---|---|---|---|---|---|---|---|---|
| ctl_fav_extreme v1 | **insufficient data** | 42 (41/1) | +0.446 ± 0.598 | +0.74 | 0.4607 | [-0.858, +1.206] | [-36.04, +50.65] | [-2.4%, +3.3%] | no |
| ctl_favorite v1 | **insufficient data** | 57 (44/13) | +0.486 ± 0.616 | +0.79 | 0.4338 | [-0.776, +1.608] | [-44.23, +91.65] | [-3.5%, +7.3%] | no |
| ctl_random v1 | **insufficient data** | 67 (32/35) | -1.104 ± 1.173 | -0.94 | 0.3499 | [-3.456, +1.016] | [-231.55, +68.08] | [-17.5%, +5.2%] | no |
| fv_late v1 | **insufficient data** | 31 (5/26) | -5.025 ± 1.839 | -2.73 | 0.0104 | [-8.558, -1.511] | [-265.31, -46.83] | [-109.2%, -19.3%] | no |
| fv_maker v1 | **insufficient data** | 67 (36/31) | -4.133 ± 2.985 | -1.38 | 0.1709 | [-9.737, +1.473] | [-652.36, +98.67] | [-9.8%, +1.5%] | no |
| fv_taker v1 | **insufficient data** | 33 (18/15) | -1.733 ± 1.603 | -1.08 | 0.2878 | [-4.970, +1.236] | [-163.99, +40.80] | [-38.7%, +9.6%] | no |

**2b. Activity and P&L**

| strategy | orders | fill rate | missed rate | open orders | fills | contracts | staked $ | fees $ | gross P&L $ | net P&L $ | ROI on stake |
|---|---|---|---|---|---|---|---|---|---|---|---|
| ctl_fav_extreme v1 | 124 | 58.1% | 41.9% | 0 | 72 | 1,571.09 | 1,523.69 | 3.68 | +22.40 | +18.72 | +1.23% |
| ctl_favorite v1 | 234 | 65.4% | 34.6% | 0 | 153 | 1,431.07 | 1,250.12 | 11.59 | +39.28 | +27.69 | +2.21% |
| ctl_random v1 | 424 | 70.5% | 29.5% | 0 | 298 | 2,832.19 | 1,321.21 | 40.15 | -33.83 | -73.98 | -5.60% |
| fv_late v1 | 138 | 60.1% | 39.9% | 0 | 83 | 1,513.19 | 242.91 | 13.18 | -142.60 | -155.78 | -64.13% |
| fv_maker v1 | 6948 | 27.2% | 0.0% | 0 | 1873 | 12,342.05 | 6,649.01 | 0.00 | -276.88 | -276.88 | -4.16% |
| fv_taker v1 | 134 | 53.7% | 46.3% | 0 | 72 | 832.24 | 424.04 | 11.15 | -46.04 | -57.19 | -13.49% |

**2c. Quality: does the claimed edge materialise?** (edge and P&L in $ per contract, after fees)

| strategy | win rate | breakeven win rate | avg entry price | claimed edge | realized P&L | realized - claimed | max drawdown $ | participation | positive days |
|---|---|---|---|---|---|---|---|---|---|
| ctl_fav_extreme v1 | 98.6% | 97.2% | 0.970 | +0.0000 | +0.0119 | +0.0119 (t=+0.79, n=72) | 23.67 | 62.7% | 2/2 |
| ctl_favorite v1 | 90.2% | 88.2% | 0.874 | +0.0030 | +0.0193 | +0.0163 (t=+0.63, n=153) | 22.17 | 85.1% | 2/2 |
| ctl_random v1 | 46.6% | 48.1% | 0.466 | -0.0229 | -0.0261 | -0.0032 (t=-0.12, n=298) | 124.87 | 100.0% | 0/2 |
| fv_late v1 | 10.8% | 16.9% | 0.161 | +0.0610 | -0.1029 | -0.1640 (t=-4.75, n=83) | 174.51 | 46.3% | 0/2 |
| fv_maker v1 | 48.7% | 53.9% | 0.539 | +0.0179 | -0.0224 | -0.0403 (t=-2.47, n=1873) | 461.46 | 100.0% | 1/2 |
| fv_taker v1 | 47.2% | 52.3% | 0.510 | +0.0266 | -0.0687 | -0.0953 (t=-1.57, n=72) | 67.94 | 49.3% | 0/2 |

A strongly negative 'realized - claimed' t means the model systematically overstates its edge. Win rate is per fill; breakeven is contract-weighted and includes fees.

**Net P&L per UTC day** (is the result one lucky day?)

- ctl_fav_extreme v1: 11-26 +9.96 (35w) / 11-27 +8.76 (7w)
- ctl_favorite v1: 11-26 +17.99 (50w) / 11-27 +9.70 (7w)
- ctl_random v1: 11-26 -6.01 (56w) / 11-27 -67.97 (11w)
- fv_late v1: 11-26 -134.18 (25w) / 11-27 -21.60 (6w)
- fv_maker v1: 11-26 -456.04 (56w) / 11-27 +179.15 (11w)
- fv_taker v1: 11-26 -48.52 (27w) / 11-27 -8.67 (6w)

**Unsettled exposure** (not included in any figure above)

| strategy | fills | markets | contracts | staked $ | fees $ | max loss $ | max gain $ | fills past close | oldest close |
|---|---|---|---|---|---|---|---|---|---|
| ctl_random v1 | 1 | 1 | 10 | 1.10 | 0.07 | 1.17 | 8.83 | 1 | 2026-11-27 02:45Z (19247 min ago) |
| fv_maker v1 | 27 | 4 | 169 | 99.70 | 0.00 | 99.70 | 69.30 | 27 | 2026-11-27 02:45Z (19247 min ago) |

**Integrity checks:** all passed (fills.pnl equals payout - price*qty - fee; fill results match markets).

Definitions: *fill_rate* = (filled + partial) / orders in a terminal state (filled, partial, missed, cancelled); *missed_rate* = missed / orders in a terminal state; *staked* = sum(price * qty) of settled fills, excluding fees; *gross_pnl* = payout - staked; *net_pnl* = gross - fees (sum of fills.pnl); *roi* = net_pnl / staked; *win_rate* = fraction of settled fills on the winning side; *breakeven_win_rate* = (staked + fees) / contracts: contract-weighted win rate needed for net P&L = 0; *edge* = claimed = qty-weighted orders.meta.edge of settled fills; realized = net P&L per contract on the same fills; t tests realized - claimed = 0, clustered by window; *max_drawdown* = largest peak-to-trough fall of cumulative net P&L, stepping one window at a time; *participation* = windows with a settled fill / settled windows in the report window.

## 3. Breakdowns per strategy version

Exploratory only. t is the clustered t-stat of mean P&L per window inside the bucket. Low-n buckets are listed but not tabulated. Do not promote a bucket to a rule without out-of-sample confirmation.

### ctl_fav_extreme v1

only 72 settled fills (need >= 100); breakdowns would be noise and are omitted

### ctl_favorite v1

30 buckets examined for this strategy version: by chance alone about 1.5 of them will show |t| > 2. Buckets with fewer than 30 fills or 20 windows are low-n and are not tabulated.

**By asset**

| bucket | fills | windows | contracts | staked $ | net P&L $ | ROI | win rate | breakeven | avg price | mean $/window ± SE | t |
|---|---|---|---|---|---|---|---|---|---|---|---|
| BTC | 33 | 33 | 330 | 288.24 | -0.85 | -0.3% | 87.9% | 88.1% | 0.873 | -0.026 ± 0.563 | -0.05 |
| ETH | 42 | 42 | 382.68 | 334.83 | +33.11 | +9.9% | 95.2% | 88.3% | 0.875 | +0.788 ± 0.245 | +3.21 |
| SOL | 41 | 41 | 380.04 | 332.44 | +4.52 | +1.4% | 90.2% | 88.3% | 0.875 | +0.110 ± 0.473 | +0.23 |
| XRP | 37 | 37 | 338.35 | 294.62 | -9.10 | -3.1% | 86.5% | 87.9% | 0.871 | -0.246 ± 0.565 | -0.44 |

**By side**

| bucket | fills | windows | contracts | staked $ | net P&L $ | ROI | win rate | breakeven | avg price | mean $/window ± SE | t |
|---|---|---|---|---|---|---|---|---|---|---|---|
| no | 74 | 35 | 696.50 | 609.97 | +39.33 | +6.4% | 93.2% | 88.4% | 0.876 | +1.124 ± 0.597 | +1.88 |
| yes | 79 | 35 | 734.57 | 640.16 | -11.65 | -1.8% | 87.3% | 88.0% | 0.871 | -0.333 ± 0.852 | -0.39 |

**By time to close at decision**

| bucket | fills | windows | contracts | staked $ | net P&L $ | ROI | win rate | breakeven | avg price | mean $/window ± SE | t |
|---|---|---|---|---|---|---|---|---|---|---|---|
| 120-300s | 134 | 57 | 1,253.86 | 1,099.79 | +22.52 | +2.0% | 90.3% | 88.5% | 0.877 | +0.395 ± 0.578 | +0.68 |

Not enough data to say anything about 60-120s (19 fills / 16 windows). Numbers are in the JSON; they are noise.

**By entry price**

| bucket | fills | windows | contracts | staked $ | net P&L $ | ROI | win rate | breakeven | avg price | mean $/window ± SE | t |
|---|---|---|---|---|---|---|---|---|---|---|---|
| 0.80-0.90 | 108 | 50 | 1,025.04 | 873.68 | +0.24 | +0.0% | 86.1% | 86.2% | 0.852 | +0.005 ± 0.699 | +0.01 |
| 0.90-1.00 | 43 | 25 | 386.03 | 360.75 | +23.39 | +6.5% | 100.0% | 93.9% | 0.935 | +0.936 ± 0.108 | +8.67 |

Not enough data to say anything about 0.70-0.80 (2 fills / 2 windows). Numbers are in the JSON; they are noise.

**By hour of day (UTC, fill time)**

Not enough data in ANY bucket of this breakdown: 00 (6 fills / 2 windows), 01 (10 fills / 4 windows), 02 (3 fills / 1 windows), 07 (3 fills / 1 windows), 10 (8 fills / 3 windows), 11 (8 fills / 4 windows), 12 (8 fills / 3 windows), 13 (11 fills / 4 windows), 14 (11 fills / 4 windows), 15 (5 fills / 2 windows), 16 (11 fills / 4 windows), 17 (11 fills / 4 windows), 18 (6 fills / 3 windows), 19 (13 fills / 4 windows), 20 (13 fills / 4 windows), 21 (12 fills / 4 windows), 22 (8 fills / 3 windows), 23 (6 fills / 3 windows). Numbers are in the JSON; they are noise.

**By taker vs maker**

| bucket | fills | windows | contracts | staked $ | net P&L $ | ROI | win rate | breakeven | avg price | mean $/window ± SE | t |
|---|---|---|---|---|---|---|---|---|---|---|---|
| taker | 153 | 57 | 1,431.07 | 1,250.12 | +27.69 | +2.2% | 90.2% | 88.2% | 0.874 | +0.486 ± 0.616 | +0.79 |

### ctl_random v1

40 buckets examined for this strategy version: by chance alone about 2.0 of them will show |t| > 2. Buckets with fewer than 30 fills or 20 windows are low-n and are not tabulated.

**By asset**

| bucket | fills | windows | contracts | staked $ | net P&L $ | ROI | win rate | breakeven | avg price | mean $/window ± SE | t |
|---|---|---|---|---|---|---|---|---|---|---|---|
| BTC | 74 | 52 | 740 | 350.44 | -50.91 | -14.5% | 41.9% | 48.8% | 0.474 | -0.979 ± 0.776 | -1.26 |
| ETH | 71 | 55 | 660.02 | 317.90 | -55.63 | -17.5% | 43.7% | 49.6% | 0.482 | -1.011 ± 0.676 | -1.50 |
| SOL | 79 | 56 | 726.15 | 342.12 | +7.65 | +2.2% | 50.6% | 48.5% | 0.471 | +0.137 ± 0.852 | +0.16 |
| XRP | 74 | 51 | 706.02 | 310.75 | +24.91 | +8.0% | 50.0% | 45.4% | 0.440 | +0.488 ± 0.616 | +0.79 |

**By side**

| bucket | fills | windows | contracts | staked $ | net P&L $ | ROI | win rate | breakeven | avg price | mean $/window ± SE | t |
|---|---|---|---|---|---|---|---|---|---|---|---|
| no | 175 | 63 | 1,680.15 | 782.82 | -93.70 | -12.0% | 44.0% | 48.0% | 0.466 | -1.487 ± 1.357 | -1.10 |
| yes | 123 | 60 | 1,152.04 | 538.39 | +19.72 | +3.7% | 50.4% | 48.1% | 0.467 | +0.329 ± 1.128 | +0.29 |

**By time to close at decision**

| bucket | fills | windows | contracts | staked $ | net P&L $ | ROI | win rate | breakeven | avg price | mean $/window ± SE | t |
|---|---|---|---|---|---|---|---|---|---|---|---|
| 120-300s | 46 | 31 | 459.09 | 194.27 | -19.84 | -10.2% | 39.1% | 43.5% | 0.423 | -0.640 ± 0.901 | -0.71 |
| 300-600s | 115 | 53 | 1,034.36 | 503.08 | +15.50 | +3.1% | 53.9% | 50.0% | 0.486 | +0.292 ± 0.732 | +0.40 |
| 600-900s | 130 | 57 | 1,268.74 | 607.73 | -72.75 | -12.0% | 43.8% | 49.5% | 0.479 | -1.276 ± 0.984 | -1.30 |

Not enough data to say anything about 30-60s (1 fills / 1 windows), 60-120s (6 fills / 5 windows). Numbers are in the JSON; they are noise.

**By entry price**

| bucket | fills | windows | contracts | staked $ | net P&L $ | ROI | win rate | breakeven | avg price | mean $/window ± SE | t |
|---|---|---|---|---|---|---|---|---|---|---|---|
| 0.10-0.20 | 31 | 23 | 301.50 | 44.04 | +13.23 | +30.0% | 19.4% | 15.5% | 0.146 | +0.575 ± 1.102 | +0.52 |
| 0.20-0.30 | 30 | 25 | 300 | 72.59 | -16.62 | -22.9% | 20.0% | 25.5% | 0.242 | -0.665 ± 0.948 | -0.70 |
| 0.30-0.40 | 35 | 25 | 349.65 | 122.68 | +1.61 | +1.3% | 37.1% | 36.7% | 0.351 | +0.065 ± 1.277 | +0.05 |
| 0.40-0.50 | 50 | 33 | 458.89 | 208.10 | -33.56 | -16.1% | 38.0% | 47.2% | 0.453 | -1.017 ± 0.901 | -1.13 |
| 0.50-0.60 | 36 | 28 | 350.26 | 188.42 | +6.03 | +3.2% | 58.3% | 55.6% | 0.538 | +0.215 ± 1.197 | +0.18 |
| 0.60-0.70 | 41 | 26 | 404.91 | 260.36 | -12.15 | -4.7% | 63.4% | 66.0% | 0.643 | -0.467 ± 1.450 | -0.32 |

Not enough data to say anything about 0.00-0.10 (16 fills / 15 windows), 0.70-0.80 (26 fills / 21 windows), 0.80-0.90 (20 fills / 16 windows), 0.90-1.00 (13 fills / 12 windows). Numbers are in the JSON; they are noise.

**By hour of day (UTC, fill time)**

Not enough data in ANY bucket of this breakdown: 00 (19 fills / 4 windows), 01 (20 fills / 4 windows), 02 (9 fills / 2 windows), 07 (3 fills / 1 windows), 10 (18 fills / 4 windows), 11 (18 fills / 4 windows), 12 (13 fills / 4 windows), 13 (22 fills / 4 windows), 14 (24 fills / 4 windows), 15 (11 fills / 4 windows), 16 (13 fills / 4 windows), 17 (15 fills / 4 windows), 18 (18 fills / 4 windows), 19 (21 fills / 4 windows), 20 (25 fills / 4 windows), 21 (17 fills / 4 windows), 22 (14 fills / 4 windows), 23 (18 fills / 4 windows). Numbers are in the JSON; they are noise.

**By taker vs maker**

| bucket | fills | windows | contracts | staked $ | net P&L $ | ROI | win rate | breakeven | avg price | mean $/window ± SE | t |
|---|---|---|---|---|---|---|---|---|---|---|---|
| taker | 298 | 67 | 2,832.19 | 1,321.21 | -73.98 | -5.6% | 46.6% | 48.1% | 0.466 | -1.104 ± 1.173 | -0.94 |

### fv_late v1

only 83 settled fills (need >= 100); breakdowns would be noise and are omitted

### fv_maker v1

37 buckets examined for this strategy version: by chance alone about 1.9 of them will show |t| > 2. Buckets with fewer than 30 fills or 20 windows are low-n and are not tabulated.

**By asset**

| bucket | fills | windows | contracts | staked $ | net P&L $ | ROI | win rate | breakeven | avg price | mean $/window ± SE | t |
|---|---|---|---|---|---|---|---|---|---|---|---|
| BTC | 451 | 67 | 3,070.67 | 1,675.75 | -12.62 | -0.8% | 50.8% | 54.6% | 0.546 | -0.188 ± 1.189 | -0.16 |
| ETH | 475 | 66 | 3,156.95 | 1,650.38 | -50.33 | -3.0% | 45.9% | 52.3% | 0.523 | -0.763 ± 1.129 | -0.68 |
| SOL | 471 | 66 | 3,069.87 | 1,647.98 | -113.16 | -6.9% | 48.8% | 53.7% | 0.537 | -1.715 ± 1.164 | -1.47 |
| XRP | 476 | 67 | 3,044.56 | 1,674.90 | -100.77 | -6.0% | 49.6% | 55.0% | 0.550 | -1.504 ± 1.136 | -1.32 |

**By side**

| bucket | fills | windows | contracts | staked $ | net P&L $ | ROI | win rate | breakeven | avg price | mean $/window ± SE | t |
|---|---|---|---|---|---|---|---|---|---|---|---|
| no | 875 | 67 | 5,518.83 | 2,955.39 | -181.18 | -6.1% | 45.8% | 53.6% | 0.536 | -2.704 ± 4.776 | -0.57 |
| yes | 998 | 67 | 6,823.22 | 3,693.62 | -95.70 | -2.6% | 51.3% | 54.1% | 0.541 | -1.428 ± 4.885 | -0.29 |

**By time to close at decision**

| bucket | fills | windows | contracts | staked $ | net P&L $ | ROI | win rate | breakeven | avg price | mean $/window ± SE | t |
|---|---|---|---|---|---|---|---|---|---|---|---|
| 120-300s | 33 | 24 | 32.04 | 4.88 | -0.84 | -17.3% | 15.2% | 15.2% | 0.152 | -0.035 ± 0.090 | -0.39 |
| 300-600s | 74 | 40 | 172.70 | 67.96 | -9.26 | -13.6% | 18.9% | 39.4% | 0.394 | -0.232 ± 0.170 | -1.36 |
| 600-900s | 1766 | 66 | 12,137.31 | 6,576.16 | -266.77 | -4.1% | 50.6% | 54.2% | 0.542 | -4.042 ± 3.042 | -1.33 |

**By entry price**

| bucket | fills | windows | contracts | staked $ | net P&L $ | ROI | win rate | breakeven | avg price | mean $/window ± SE | t |
|---|---|---|---|---|---|---|---|---|---|---|---|
| 0.10-0.20 | 82 | 48 | 160.05 | 22.58 | +2.46 | +10.9% | 12.2% | 14.1% | 0.141 | +0.051 ± 0.273 | +0.19 |
| 0.20-0.30 | 150 | 53 | 649.29 | 165.80 | -18.11 | -10.9% | 22.7% | 25.5% | 0.255 | -0.342 ± 0.907 | -0.38 |
| 0.30-0.40 | 271 | 61 | 1,610.85 | 566.89 | +93.12 | +16.4% | 40.6% | 35.2% | 0.352 | +1.527 ± 1.848 | +0.83 |
| 0.40-0.50 | 288 | 53 | 1,991.86 | 887.88 | +268.93 | +30.3% | 57.3% | 44.6% | 0.446 | +5.074 ± 2.042 | +2.48 |
| 0.50-0.60 | 396 | 48 | 3,050.05 | 1,661.66 | -223.03 | -13.4% | 46.0% | 54.5% | 0.545 | -4.646 ± 2.377 | -1.95 |
| 0.60-0.70 | 397 | 60 | 2,989.49 | 1,921.20 | -427.71 | -22.3% | 50.6% | 64.3% | 0.643 | -7.128 ± 3.072 | -2.32 |
| 0.70-0.80 | 230 | 39 | 1,552.89 | 1,139.68 | +43.21 | +3.8% | 72.6% | 73.4% | 0.734 | +1.108 ± 2.673 | +0.41 |

Not enough data to say anything about 0.80-0.90 (58 fills / 12 windows), 0.90-1.00 (1 fills / 1 windows). Numbers are in the JSON; they are noise.

**By hour of day (UTC, fill time)**

Not enough data in ANY bucket of this breakdown: 00 (111 fills / 4 windows), 01 (112 fills / 4 windows), 02 (48 fills / 2 windows), 07 (14 fills / 1 windows), 10 (121 fills / 4 windows), 11 (107 fills / 4 windows), 12 (123 fills / 4 windows), 13 (112 fills / 4 windows), 14 (108 fills / 4 windows), 15 (116 fills / 4 windows), 16 (109 fills / 4 windows), 17 (109 fills / 4 windows), 18 (109 fills / 4 windows), 19 (106 fills / 4 windows), 20 (110 fills / 4 windows), 21 (118 fills / 4 windows), 22 (121 fills / 4 windows), 23 (119 fills / 4 windows). Numbers are in the JSON; they are noise.

**By taker vs maker**

| bucket | fills | windows | contracts | staked $ | net P&L $ | ROI | win rate | breakeven | avg price | mean $/window ± SE | t |
|---|---|---|---|---|---|---|---|---|---|---|---|
| maker | 1873 | 67 | 12,342.05 | 6,649.01 | -276.88 | -4.2% | 48.7% | 53.9% | 0.539 | -4.133 ± 2.985 | -1.38 |

### fv_taker v1

only 72 settled fills (need >= 100); breakdowns would be noise and are omitted

## 4. Model calibration (from orders.meta)

One row per order (decision), filled or not, in settled markets. p = model probability that the order's side wins; the benchmark is the YES mid at the same decision, flipped for NO orders. SELECTION EFFECT: these are only the moments a strategy chose to trade, i.e. where model and market disagreed, so neither is being scored on a random sample. Positive 'market - model' Brier difference means the model is better; its t-stat is clustered by window. Reliability z = (freq - p) / SE with SE the larger of the window-clustered empirical SE and the binomial SE implied by the forecasts.

Orders in settled markets: 7,927; with a model probability: 7,927; without: 0; with a market mid: 7,927.

**Scores** (lower is better; the market mid is the benchmark to beat; model vs market use the same decisions)

| strategy | decisions | windows | win freq | Brier model (all) | n with mid | Brier model | Brier market | market - model ± SE | t | log loss model | log loss market | assessment |
|---|---|---|---|---|---|---|---|---|---|---|---|---|
| ALL | 7927 | 67 | 0.465 | 0.2235 | 7927 | 0.2235 | 0.2199 | -0.0036 ± 0.0015 | -2.34 | 0.6373 | 0.6274 | insufficient data (7927 decisions over 67 windows; need 50 and 100) |
| ctl_fav_extreme v1 | 124 | 51 | 0.976 | 0.0242 | 124 | 0.0242 | 0.0238 | -0.0004 ± 0.0004 | -1.08 | 0.1331 | 0.1185 | insufficient data (124 decisions over 51 windows; need 50 and 100) |
| ctl_favorite v1 | 234 | 63 | 0.902 | 0.0931 | 234 | 0.0931 | 0.0890 | -0.0040 ± 0.0023 | -1.79 | 0.3428 | 0.3192 | insufficient data (234 decisions over 63 windows; need 50 and 100) |
| ctl_random v1 | 421 | 67 | 0.461 | 0.2060 | 421 | 0.2060 | 0.1984 | -0.0076 ± 0.0035 | -2.14 | 0.6079 | 0.5808 | insufficient data (421 decisions over 67 windows; need 50 and 100) |
| fv_late v1 | 138 | 34 | 0.145 | 0.1234 | 138 | 0.1234 | 0.0997 | -0.0237 ± 0.0066 | -3.57 | 0.4047 | 0.3396 | insufficient data (138 decisions over 34 windows; need 50 and 100) |
| fv_maker v1 | 6876 | 67 | 0.447 | 0.2353 | 6876 | 0.2353 | 0.2323 | -0.0029 ± 0.0015 | -1.91 | 0.6644 | 0.6572 | insufficient data (6876 decisions over 67 windows; need 50 and 100) |
| fv_taker v1 | 134 | 40 | 0.500 | 0.1895 | 134 | 0.1895 | 0.1845 | -0.0051 ± 0.0050 | -1.01 | 0.5626 | 0.5491 | insufficient data (134 decisions over 40 windows; need 50 and 100) |

**Reliability - ALL** (a calibrated model has 'freq - p' near 0; |z| < 2 is consistent with calibration)

| model p (side wins) | n | windows | mean model p | realised win freq | binomial SE | freq - p | z | mean market mid (side) |
|---|---|---|---|---|---|---|---|---|
| 0.00-0.10 | 55 | 37 | 0.065 | 0.109 | 0.042 | +0.044 | +0.92 | 0.103 |
| 0.10-0.20 | 958 | 64 | 0.153 | 0.230 | 0.014 | +0.077 | +1.00 | 0.169 |
| 0.20-0.30 | 1318 | 65 | 0.252 | 0.241 | 0.012 | -0.011 | -0.21 | 0.268 |
| 0.30-0.40 | 1447 | 66 | 0.352 | 0.465 | 0.013 | +0.113 | +1.73 | 0.366 |
| 0.40-0.50 | 1256 | 62 | 0.446 | 0.573 | 0.014 | +0.128 | +2.98 | 0.451 |
| 0.50-0.60 | 946 | 60 | 0.549 | 0.465 | 0.016 | -0.084 | -2.52 | 0.542 |
| 0.60-0.70 | 831 | 65 | 0.647 | 0.543 | 0.017 | -0.104 | -2.04 | 0.635 |
| 0.70-0.80 | 542 | 58 | 0.744 | 0.688 | 0.020 | -0.056 | -0.86 | 0.725 |
| 0.80-0.90 | 257 | 60 | 0.849 | 0.770 | 0.026 | -0.079 | -1.11 | 0.826 |
| 0.90-1.00 | 317 | 66 | 0.955 | 0.921 | 0.015 | -0.034 | -1.34 | 0.930 |

**Reliability - ctl_fav_extreme v1** (a calibrated model has 'freq - p' near 0; |z| < 2 is consistent with calibration)

| model p (side wins) | n | windows | mean model p | realised win freq | binomial SE | freq - p | z | mean market mid (side) |
|---|---|---|---|---|---|---|---|---|
| 0.90-1.00 | 124 | 51 | 0.978 | 0.976 | 0.014 | -0.002 | -0.16 | 0.972 |

**Reliability - ctl_favorite v1** (a calibrated model has 'freq - p' near 0; |z| < 2 is consistent with calibration)

| model p (side wins) | n | windows | mean model p | realised win freq | binomial SE | freq - p | z | mean market mid (side) |
|---|---|---|---|---|---|---|---|---|
| 0.50-0.60 | 1 | 1 | 0.591 | 1.000 | 0.000 | +0.409 | +0.83 | 0.855 |
| 0.60-0.70 | 2 | 2 | 0.684 | 1.000 | 0.000 | +0.316 | +0.96 | 0.860 |
| 0.70-0.80 | 11 | 10 | 0.769 | 1.000 | 0.000 | +0.231 | +1.82 | 0.850 |
| 0.80-0.90 | 87 | 47 | 0.866 | 0.862 | 0.037 | -0.004 | -0.11 | 0.855 |
| 0.90-1.00 | 133 | 59 | 0.945 | 0.917 | 0.024 | -0.028 | -0.89 | 0.907 |

**Reliability - ctl_random v1** (a calibrated model has 'freq - p' near 0; |z| < 2 is consistent with calibration)

| model p (side wins) | n | windows | mean model p | realised win freq | binomial SE | freq - p | z | mean market mid (side) |
|---|---|---|---|---|---|---|---|---|
| 0.00-0.10 | 45 | 31 | 0.060 | 0.133 | 0.051 | +0.073 | +1.26 | 0.114 |
| 0.10-0.20 | 46 | 32 | 0.146 | 0.152 | 0.053 | +0.006 | +0.11 | 0.194 |
| 0.20-0.30 | 40 | 31 | 0.253 | 0.350 | 0.075 | +0.097 | +1.16 | 0.308 |
| 0.30-0.40 | 38 | 25 | 0.353 | 0.447 | 0.081 | +0.095 | +1.03 | 0.394 |
| 0.40-0.50 | 53 | 32 | 0.448 | 0.377 | 0.067 | -0.071 | -1.04 | 0.459 |
| 0.50-0.60 | 55 | 37 | 0.551 | 0.509 | 0.067 | -0.041 | -0.60 | 0.527 |
| 0.60-0.70 | 42 | 29 | 0.647 | 0.619 | 0.075 | -0.028 | -0.33 | 0.628 |
| 0.70-0.80 | 38 | 31 | 0.746 | 0.684 | 0.075 | -0.062 | -0.80 | 0.695 |
| 0.80-0.90 | 30 | 24 | 0.843 | 0.800 | 0.073 | -0.043 | -0.40 | 0.781 |
| 0.90-1.00 | 34 | 22 | 0.946 | 0.765 | 0.073 | -0.181 | -2.29 | 0.891 |

**Reliability - fv_late v1** (a calibrated model has 'freq - p' near 0; |z| < 2 is consistent with calibration)

| model p (side wins) | n | windows | mean model p | realised win freq | binomial SE | freq - p | z | mean market mid (side) |
|---|---|---|---|---|---|---|---|---|
| 0.00-0.10 | 10 | 10 | 0.088 | 0.000 | 0.000 | -0.088 | -0.98 | 0.053 |
| 0.10-0.20 | 35 | 21 | 0.150 | 0.029 | 0.028 | -0.121 | -2.02 | 0.091 |
| 0.20-0.30 | 29 | 16 | 0.243 | 0.000 | 0.000 | -0.243 | -3.06 | 0.171 |
| 0.30-0.40 | 17 | 13 | 0.352 | 0.118 | 0.078 | -0.234 | -2.02 | 0.278 |
| 0.40-0.50 | 19 | 11 | 0.450 | 0.263 | 0.101 | -0.187 | -1.53 | 0.362 |
| 0.50-0.60 | 17 | 12 | 0.537 | 0.235 | 0.103 | -0.302 | -2.25 | 0.464 |
| 0.60-0.70 | 6 | 6 | 0.638 | 0.500 | 0.204 | -0.138 | -0.63 | 0.575 |
| 0.70-0.80 | 4 | 3 | 0.749 | 1.000 | 0.000 | +0.251 | +1.16 | 0.698 |
| 0.80-0.90 | 1 | 1 | 0.803 | 1.000 | 0.000 | +0.197 | +0.49 | 0.765 |

**Reliability - fv_maker v1** (a calibrated model has 'freq - p' near 0; |z| < 2 is consistent with calibration)

| model p (side wins) | n | windows | mean model p | realised win freq | binomial SE | freq - p | z | mean market mid (side) |
|---|---|---|---|---|---|---|---|---|
| 0.10-0.20 | 869 | 56 | 0.153 | 0.244 | 0.015 | +0.091 | +1.08 | 0.171 |
| 0.20-0.30 | 1238 | 61 | 0.252 | 0.245 | 0.012 | -0.007 | -0.12 | 0.270 |
| 0.30-0.40 | 1382 | 66 | 0.352 | 0.471 | 0.013 | +0.119 | +1.75 | 0.366 |
| 0.40-0.50 | 1169 | 57 | 0.445 | 0.591 | 0.014 | +0.146 | +3.23 | 0.452 |
| 0.50-0.60 | 854 | 55 | 0.549 | 0.466 | 0.017 | -0.083 | -2.26 | 0.546 |
| 0.60-0.70 | 767 | 63 | 0.647 | 0.538 | 0.018 | -0.108 | -1.98 | 0.635 |
| 0.70-0.80 | 453 | 43 | 0.742 | 0.671 | 0.022 | -0.071 | -0.97 | 0.726 |
| 0.80-0.90 | 118 | 16 | 0.842 | 0.695 | 0.042 | -0.147 | -1.00 | 0.824 |
| 0.90-1.00 | 26 | 4 | 0.911 | 0.885 | 0.063 | -0.026 | -0.19 | 0.893 |

**Reliability - fv_taker v1** (a calibrated model has 'freq - p' near 0; |z| < 2 is consistent with calibration)

| model p (side wins) | n | windows | mean model p | realised win freq | binomial SE | freq - p | z | mean market mid (side) |
|---|---|---|---|---|---|---|---|---|
| 0.10-0.20 | 8 | 8 | 0.180 | 0.000 | 0.000 | -0.180 | -1.33 | 0.137 |
| 0.20-0.30 | 11 | 9 | 0.250 | 0.000 | 0.000 | -0.250 | -1.92 | 0.197 |
| 0.30-0.40 | 10 | 8 | 0.350 | 0.300 | 0.145 | -0.050 | -0.33 | 0.300 |
| 0.40-0.50 | 15 | 13 | 0.449 | 0.267 | 0.114 | -0.182 | -1.42 | 0.398 |
| 0.50-0.60 | 19 | 12 | 0.555 | 0.474 | 0.115 | -0.081 | -0.48 | 0.497 |
| 0.60-0.70 | 14 | 8 | 0.652 | 0.500 | 0.134 | -0.152 | -0.85 | 0.604 |
| 0.70-0.80 | 36 | 21 | 0.757 | 0.778 | 0.069 | +0.021 | +0.21 | 0.715 |
| 0.80-0.90 | 21 | 16 | 0.827 | 0.762 | 0.093 | -0.065 | -0.58 | 0.789 |

## 5. Market calibration (independent of our strategies)

**Base rates and persistence of outcomes**

| asset | settled | YES fraction ± SE | z vs 50% | lag-1 autocorr ± SE | pairs | P(YES after YES) | P(YES after NO) |
|---|---|---|---|---|---|---|---|
| BTC | 67 | 0.507 ± 0.061 | +0.12 | -0.046 ± 0.124 | 65 | 0.485 | 0.531 |
| ETH | 67 | 0.507 ± 0.061 | +0.12 | +0.077 ± 0.124 | 65 | 0.545 | 0.469 |
| SOL | 67 | 0.552 ± 0.061 | +0.86 | +0.004 ± 0.124 | 65 | 0.556 | 0.552 |
| XRP | 67 | 0.522 ± 0.061 | +0.37 | +0.013 ± 0.124 | 65 | 0.529 | 0.516 |

Same-window outcome correlation between assets: BTC-ETH +0.52 (n=67), BTC-SOL +0.55 (n=67), BTC-XRP +0.55 (n=67), ETH-SOL +0.61 (n=67), ETH-XRP +0.61 (n=67), SOL-XRP +0.64 (n=67). Mean +0.58.

For each settled market, the tick nearest to close_ts - tau (primary-key lookup). gap = YES frequency - mean mid; z = gap / SE, where SE is the larger of the window-clustered empirical SE and the binomial SE implied by the mids themselves (so a bucket that has seen only one outcome does not get a spuriously huge z). 'needed' = half the average spread + taker fee at that price: a bias smaller than this cannot be harvested by a taker. Ticks further than 5s from the target time are treated as missing.

**Book quality at fixed times to close**

| time to close | markets | sampled | no tick | one-sided book | avg spread | median spread | avg YES bid size | avg YES ask size | Brier of mid | log loss of mid |
|---|---|---|---|---|---|---|---|---|---|---|
| 600s | 268 | 268 | 0 | 0 | 0.0097 | 0.0100 | 2,230.6 | 1,857.5 | 0.2178 | 0.6298 |
| 300s | 268 | 268 | 0 | 0 | 0.0069 | 0.0100 | 1,476.3 | 1,284.4 | 0.1362 | 0.4156 |
| 120s | 268 | 244 | 0 | 24 | 0.0068 | 0.0030 | 2,948.5 | 8,330.5 | 0.0685 | 0.2209 |
| 60s | 268 | 154 | 0 | 114 | 0.0075 | 0.0020 | 15,587.2 | 6,851.5 | 0.0547 | 0.1774 |
| 30s | 268 | 63 | 0 | 205 | 0.0078 | 0.0020 | 1,926.5 | 12,738.3 | 0.0560 | 0.2119 |
| 10s | 268 | 18 | 0 | 250 | 0.0053 | 0.0020 | 4,931.2 | 1,696.3 | 0.0331 | 0.1010 |

**Market YES mid vs realised YES frequency** (favourite/longshot check; |z| > 2 AND |gap| > needed is the bar, and with this many cells a few |z| > 2 are expected by chance)

| time to close | mid bucket | n | windows | mean mid | YES freq | binomial SE | gap | z | avg spread | needed |
|---|---|---|---|---|---|---|---|---|---|---|
| 600s | 0.00-0.05 | 3 | 1 | 0.037 | 0.000 | 0.000 | -0.037 | -0.34 | 0.001 | 0.003 |
| 600s | 0.05-0.10 | 7 | 4 | 0.068 | 0.000 | 0.000 | -0.068 | -0.71 | 0.001 | 0.005 |
| 600s | 0.10-0.20 | 11 | 5 | 0.174 | 0.182 | 0.116 | +0.008 | +0.06 | 0.010 | 0.015 |
| 600s | 0.20-0.30 | 34 | 20 | 0.259 | 0.265 | 0.076 | +0.005 | +0.05 | 0.011 | 0.019 |
| 600s | 0.30-0.40 | 32 | 24 | 0.350 | 0.406 | 0.087 | +0.056 | +0.50 | 0.011 | 0.021 |
| 600s | 0.40-0.50 | 31 | 23 | 0.455 | 0.548 | 0.089 | +0.093 | +0.88 | 0.010 | 0.023 |
| 600s | 0.50-0.60 | 38 | 27 | 0.549 | 0.579 | 0.080 | +0.030 | +0.33 | 0.012 | 0.023 |
| 600s | 0.60-0.70 | 45 | 27 | 0.650 | 0.622 | 0.072 | -0.028 | -0.31 | 0.010 | 0.021 |
| 600s | 0.70-0.80 | 31 | 22 | 0.754 | 0.742 | 0.079 | -0.012 | -0.12 | 0.010 | 0.018 |
| 600s | 0.80-0.90 | 20 | 14 | 0.849 | 0.700 | 0.102 | -0.149 | -1.16 | 0.010 | 0.014 |
| 600s | 0.90-0.95 | 11 | 8 | 0.922 | 0.818 | 0.116 | -0.104 | -0.78 | 0.003 | 0.006 |
| 600s | 0.95-1.00 | 5 | 3 | 0.958 | 0.600 | 0.219 | -0.358 | -1.51 | 0.001 | 0.004 |
| 300s | 0.00-0.05 | 31 | 14 | 0.021 | 0.000 | 0.000 | -0.021 | -0.82 | 0.001 | 0.002 |
| 300s | 0.05-0.10 | 22 | 14 | 0.075 | 0.136 | 0.073 | +0.061 | +0.63 | 0.002 | 0.006 |
| 300s | 0.10-0.20 | 22 | 18 | 0.147 | 0.273 | 0.095 | +0.125 | +1.20 | 0.010 | 0.014 |
| 300s | 0.20-0.30 | 24 | 19 | 0.244 | 0.167 | 0.076 | -0.077 | -0.88 | 0.010 | 0.018 |
| 300s | 0.30-0.40 | 23 | 18 | 0.353 | 0.565 | 0.103 | +0.212 | +1.91 | 0.011 | 0.022 |
| 300s | 0.40-0.50 | 19 | 14 | 0.440 | 0.421 | 0.113 | -0.019 | -0.13 | 0.011 | 0.023 |
| 300s | 0.50-0.60 | 11 | 10 | 0.550 | 0.455 | 0.150 | -0.096 | -0.64 | 0.010 | 0.022 |
| 300s | 0.60-0.70 | 19 | 15 | 0.644 | 0.579 | 0.113 | -0.065 | -0.50 | 0.012 | 0.022 |
| 300s | 0.70-0.80 | 13 | 11 | 0.751 | 0.846 | 0.100 | +0.095 | +0.79 | 0.010 | 0.018 |
| 300s | 0.80-0.90 | 29 | 20 | 0.851 | 0.931 | 0.047 | +0.080 | +1.21 | 0.011 | 0.014 |
| 300s | 0.90-0.95 | 20 | 15 | 0.924 | 0.850 | 0.080 | -0.074 | -0.70 | 0.002 | 0.006 |
| 300s | 0.95-1.00 | 35 | 15 | 0.977 | 1.000 | 0.000 | +0.023 | +0.92 | 0.001 | 0.002 |
| 120s | 0.00-0.05 | 52 | 25 | 0.014 | 0.000 | 0.000 | -0.014 | -0.87 | 0.002 | 0.002 |
| 120s | 0.05-0.10 | 12 | 12 | 0.072 | 0.000 | 0.000 | -0.072 | -0.97 | 0.003 | 0.006 |
| 120s | 0.10-0.20 | 16 | 13 | 0.162 | 0.125 | 0.083 | -0.037 | -0.40 | 0.012 | 0.015 |
| 120s | 0.20-0.30 | 12 | 12 | 0.257 | 0.167 | 0.108 | -0.090 | -0.72 | 0.013 | 0.020 |
| 120s | 0.30-0.40 | 12 | 11 | 0.350 | 0.250 | 0.125 | -0.100 | -0.72 | 0.014 | 0.023 |
| 120s | 0.40-0.50 | 11 | 10 | 0.443 | 0.545 | 0.150 | +0.103 | +0.59 | 0.020 | 0.027 |
| 120s | 0.50-0.60 | 13 | 13 | 0.545 | 0.462 | 0.138 | -0.083 | -0.60 | 0.011 | 0.023 |
| 120s | 0.60-0.70 | 9 | 9 | 0.654 | 0.667 | 0.157 | +0.012 | +0.08 | 0.016 | 0.024 |
| 120s | 0.70-0.80 | 8 | 6 | 0.770 | 0.875 | 0.117 | +0.105 | +0.71 | 0.015 | 0.020 |
| 120s | 0.80-0.90 | 18 | 16 | 0.849 | 0.889 | 0.074 | +0.040 | +0.48 | 0.012 | 0.015 |
| 120s | 0.90-0.95 | 14 | 12 | 0.923 | 1.000 | 0.000 | +0.077 | +1.08 | 0.004 | 0.007 |
| 120s | 0.95-1.00 | 67 | 34 | 0.992 | 1.000 | 0.000 | +0.008 | +0.76 | 0.002 | 0.001 |
| 60s | 0.00-0.05 | 47 | 31 | 0.013 | 0.000 | 0.000 | -0.013 | -0.78 | 0.002 | 0.002 |
| 60s | 0.05-0.10 | 11 | 11 | 0.075 | 0.000 | 0.000 | -0.075 | -0.95 | 0.009 | 0.009 |
| 60s | 0.10-0.20 | 5 | 4 | 0.159 | 0.000 | 0.000 | -0.159 | -0.97 | 0.014 | 0.016 |
| 60s | 0.20-0.30 | 5 | 5 | 0.271 | 0.200 | 0.179 | -0.071 | -0.36 | 0.030 | 0.029 |
| 60s | 0.30-0.40 | 5 | 5 | 0.329 | 0.400 | 0.219 | +0.071 | +0.29 | 0.014 | 0.022 |
| 60s | 0.40-0.50 | 6 | 6 | 0.449 | 0.333 | 0.192 | -0.116 | -0.57 | 0.015 | 0.025 |
| 60s | 0.50-0.60 | 5 | 5 | 0.551 | 0.400 | 0.219 | -0.151 | -0.65 | 0.026 | 0.030 |
| 60s | 0.60-0.70 | 5 | 3 | 0.635 | 1.000 | 0.000 | +0.365 | +1.70 | 0.022 | 0.027 |
| 60s | 0.70-0.80 | 3 | 3 | 0.753 | 0.667 | 0.272 | -0.087 | -0.26 | 0.013 | 0.020 |
| 60s | 0.80-0.90 | 7 | 7 | 0.851 | 0.571 | 0.187 | -0.280 | -1.40 | 0.014 | 0.016 |
| 60s | 0.90-0.95 | 11 | 9 | 0.920 | 1.000 | 0.000 | +0.080 | +0.98 | 0.009 | 0.009 |
| 60s | 0.95-1.00 | 44 | 30 | 0.989 | 1.000 | 0.000 | +0.011 | +0.72 | 0.002 | 0.002 |
| 30s | 0.00-0.05 | 19 | 13 | 0.014 | 0.053 | 0.051 | +0.038 | +0.84 | 0.003 | 0.002 |
| 30s | 0.05-0.10 | 2 | 2 | 0.062 | 0.000 | 0.000 | -0.062 | -0.36 | 0.006 | 0.007 |
| 30s | 0.10-0.20 | 6 | 6 | 0.147 | 0.000 | 0.000 | -0.147 | -1.02 | 0.014 | 0.016 |
| 30s | 0.20-0.30 | 1 | 1 | 0.245 | 0.000 | 0.000 | -0.245 | -0.57 | 0.010 | 0.018 |
| 30s | 0.30-0.40 | 1 | 1 | 0.335 | 0.000 | 0.000 | -0.335 | -0.71 | 0.010 | 0.021 |
| 30s | 0.40-0.50 | 2 | 2 | 0.435 | 0.500 | 0.354 | +0.065 | +0.14 | 0.040 | 0.037 |
| 30s | 0.50-0.60 | 1 | 1 | 0.520 | 1.000 | 0.000 | +0.480 | +0.96 | 0.020 | 0.027 |
| 30s | 0.60-0.70 | 2 | 2 | 0.662 | 0.500 | 0.354 | -0.162 | -0.32 | 0.015 | 0.023 |
| 30s | 0.70-0.80 | 1 | 1 | 0.775 | 1.000 | 0.000 | +0.225 | +0.54 | 0.050 | 0.037 |
| 30s | 0.80-0.90 | 2 | 2 | 0.880 | 1.000 | 0.000 | +0.120 | +0.52 | 0.020 | 0.017 |
| 30s | 0.90-0.95 | 3 | 3 | 0.924 | 1.000 | 0.000 | +0.076 | +0.50 | 0.020 | 0.015 |
| 30s | 0.95-1.00 | 23 | 20 | 0.995 | 0.957 | 0.043 | -0.038 | -0.89 | 0.002 | 0.001 |
| 10s | 0.00-0.05 | 8 | 8 | 0.006 | 0.000 | 0.000 | -0.006 | -0.21 | 0.002 | 0.001 |
| 10s | 0.20-0.30 | 2 | 2 | 0.273 | 0.500 | 0.354 | +0.227 | +0.47 | 0.015 | 0.021 |
| 10s | 0.80-0.90 | 1 | 1 | 0.893 | 1.000 | 0.000 | +0.107 | +0.35 | 0.025 | 0.019 |
| 10s | 0.90-0.95 | 1 | 1 | 0.927 | 1.000 | 0.000 | +0.073 | +0.28 | 0.011 | 0.010 |
| 10s | 0.95-1.00 | 6 | 6 | 0.996 | 1.000 | 0.000 | +0.004 | +0.16 | 0.003 | 0.002 |

## 6. Version history

Every strategy_versions row (all runs). Orders, fills and P&L columns refer to run `live` in this report window.

| strategy | version | kind | first seen | orders | settled fills | net P&L $ | verdict | params | changed vs previous version |
|---|---|---|---|---|---|---|---|---|---|
| ctl_fav_extreme | 1 | favorite_taker | 2026-11-26 07:47Z | 124 | 72 | +18.72 | insufficient data | `{"bankroll":1000.0,"basis_std_floor":0.00015,"cooldown":60.0,"dof":6.0,"max_book_age":3.0,"max_cost_per_market":25.0,"max_entries_per_market":1,"max_spot_age":3.0,"min_sources":2,"min_window_coverage":0.5,"p_clamp":0.005,"price_hi":0.99,"price_lo":0.97,"qty":25.0,"sigma_floor":2e-05,"sigma_required":["300"],"sigma_weights":{"1800":0.3,"300":0.5,"60":0.2},"tau_max":600.0,"tau_min":180.0,"vol_mult":1.0}` | - |
| ctl_favorite | 1 | favorite_taker | 2026-11-26 07:47Z | 234 | 153 | +27.69 | insufficient data | `{"bankroll":1000.0,"basis_std_floor":0.00015,"cooldown":60.0,"dof":6.0,"max_book_age":3.0,"max_cost_per_market":25.0,"max_entries_per_market":1,"max_spot_age":3.0,"min_sources":2,"min_window_coverage":0.5,"p_clamp":0.005,"price_hi":0.97,"price_lo":0.85,"qty":10.0,"sigma_floor":2e-05,"sigma_required":["300"],"sigma_weights":{"1800":0.3,"300":0.5,"60":0.2},"tau_max":300.0,"tau_min":60.0,"vol_mult":1.0}` | - |
| ctl_random | 1 | random_taker | 2026-11-26 07:47Z | 424 | 298 | -73.98 | insufficient data | `{"bankroll":1000.0,"basis_std_floor":0.00015,"dof":6.0,"entries_per_market":2,"max_book_age":3.0,"max_cost_per_market":25.0,"max_spot_age":3.0,"min_sources":2,"min_window_coverage":0.5,"p_clamp":0.005,"price_max":0.95,"price_min":0.05,"qty":10.0,"seed":1,"sigma_floor":2e-05,"sigma_required":["300"],"sigma_weights":{"1800":0.3,"300":0.5,"60":0.2},"tau_max":870.0,"tau_min":30.0,"vol_mult":1.0}` | - |
| fv_late | 1 | fv_taker | 2026-11-26 07:47Z | 138 | 83 | -155.78 | insufficient data | `{"bankroll":1000.0,"basis_std_floor":0.0002,"cooldown":10.0,"dof":6.0,"kelly_fraction":0.1,"market_weight":0.7,"max_book_age":2.0,"max_cost_per_market":25.0,"max_qty":25.0,"max_spot_age":2.0,"min_edge":0.02,"min_qty":1.0,"min_sources":3,"min_window_coverage":0.5,"p_clamp":0.005,"price_max":0.95,"price_min":0.05,"sigma_floor":2e-05,"sigma_required":["300"],"sigma_weights":{"1800":0.1,"300":0.4,"60":0.5},"slippage":0.0,"tau_max":75.0,"tau_min":5.0,"vol_mult":1.0}` | - |
| fv_maker | 1 | fv_maker | 2026-11-26 07:47Z | 6948 | 1873 | -276.88 | insufficient data | `{"bankroll":1000.0,"basis_std_floor":0.00015,"dof":6.0,"improve":false,"inv_skew":0.005,"margin":0.01,"market_weight":0.75,"max_book_age":3.0,"max_cost_per_market":25.0,"max_inventory":30.0,"max_spot_age":3.0,"min_sources":2,"min_window_coverage":0.5,"p_clamp":0.005,"price_max":0.9,"price_min":0.1,"quote_qty":10.0,"requote_band":0.01,"sigma_floor":2e-05,"sigma_required":["300"],"sigma_weights":{"1800":0.3,"300":0.5,"60":0.2},"tau_max":840.0,"tau_min":120.0,"vol_mult":1.0}` | - |
| fv_taker | 1 | fv_taker | 2026-11-26 07:47Z | 134 | 72 | -57.19 | insufficient data | `{"bankroll":1000.0,"basis_std_floor":0.00015,"cooldown":30.0,"dof":6.0,"kelly_fraction":0.1,"market_weight":0.75,"max_book_age":3.0,"max_cost_per_market":25.0,"max_qty":25.0,"max_spot_age":3.0,"min_edge":0.02,"min_qty":1.0,"min_sources":2,"min_window_coverage":0.5,"p_clamp":0.005,"price_max":0.9,"price_min":0.1,"sigma_floor":2e-05,"sigma_required":["300"],"sigma_weights":{"1800":0.3,"300":0.5,"60":0.2},"slippage":0.0,"tau_max":840.0,"tau_min":60.0,"vol_mult":1.0}` | - |

## 7. Caveats (always read)

- Shadow fills are simulated, not real. Taker fills assume the displayed book was really there after the configured latency; maker fills depend on a queue-position model and are OPTIMISTIC (no adverse-selection penalty beyond the model, no hidden queue). Treat maker P&L as an upper bound.
- The four assets are strongly correlated: one 15-minute window is roughly ONE independent bet, not four. All uncertainty figures here are per window for that reason; never recompute them per fill. Measured mean pairwise correlation of same-window outcomes in this report: +0.58.
- MULTIPLE COMPARISONS: 6 strategy version(s) are compared here. If none had any edge, about 0.15 would still be labelled 'promising' by chance (2.5% each), and the best of 6 always looks better than it is. Require two-sided p < 0.0083 (Bonferroni) before believing one, and prefer confirmation on windows collected AFTER the idea was formed. The breakdown tables add 107 more sub-group comparisons; picking the best bucket and re-tuning to it is the textbook way to overfit. Every new version or parameter tried raises the bar further.
- A short sample of binary bets can look excellent by luck alone, especially when buying favourites (many small wins, rare large losses). Windows, not dollars, are the measure of how much is known.
- Model-calibration tables only cover moments at which a strategy chose to trade (selection effect).
- Basis statistics measure our composite against Kalshi's official settlement value; a market whose strike is within that error of spot is not predictable from our feed.

