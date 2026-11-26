# Experiment journal

Newest entry last. Each review appends: health, scoreboard in a few lines, conclusions, changes
(with strategy versions), and what the next review should check.

## 2026-11-26 — launch

**Setup.** Shadow bot recording BTC/ETH/SOL/XRP 15-minute markets at 1 Hz (Kalshi public REST +
Coinbase/Kraken/Bitstamp/Gemini WebSocket composite). Six shadow strategies, all version 1,
$1,000 notional bankroll each, at most $25 at risk per market:

| Strategy | What it tests |
|---|---|
| `fv_taker` | Model fair value vs the ask over the whole window (75% weight on the market mid, 2c edge after fees). |
| `fv_late` | The same in the final 75 seconds, where the 60-second averaging rule applies. |
| `fv_maker` | Resting bids at fair value minus 1c, no fee. Tests whether spread capture survives adverse selection. |
| `ctl_random` | Coin-flip taker. Its loss per contract is the cost of trading under the shadow fill model. |
| `ctl_favorite` | Buys the favourite at 0.85-0.97 with 1-5 minutes left. |
| `ctl_fav_extreme` | Buys the favourite at 0.97-0.99 with 3-10 minutes left: the one positive-looking cell in the historical study (+0.25c +/- 0.15c), pre-registered here as an out-of-sample test. |

**Prior expectations** (from `research/historical_study.md`, written before any shadow data):
- `ctl_random` should lose about 2-2.5c per contract. If it loses much less, the fill model is too generous.
- `fv_taker` should trade rarely and not beat `ctl_random` by a significant margin.
- `fv_maker` is the open question. Makers as a group earned +0.1 to +0.5c per contract in a small
  historical sample; a slow maker should get less, and the shadow maker fills are optimistic.
- `fv_late` is untested territory; history at 1-minute resolution could not see it.
- `ctl_fav_extreme` needs on the order of 35,000 markets to confirm or refute at its estimated size,
  so months, not days.

**For the first review to check.**
- Is the recorder healthy: about 1 tick per second per asset, basis (our 60s average vs the official
  value) within a couple of bps, settlements recorded within seconds of close?
- Does `ctl_random` lose roughly what the study predicts?
- Is `fv_maker` filled mostly just before the market moves against it (adverse selection)? Compare
  its P&L per contract with the mid one minute after each fill if that is cheap to compute.
- Do not tune anything yet; the first days are for checking the plumbing.
