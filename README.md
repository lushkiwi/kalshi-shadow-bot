# Kalshi 15-minute crypto shadow bot

**Question:** does any trading strategy have a real edge on Kalshi's 15-minute crypto
"price up in the next 15 minutes?" markets (BTC, ETH, SOL, XRP)?

**Answer so far: no evidence of one.** The bot recorded live markets for about 19 hours and
paper-traded six strategies against them. At the stop it had simulated 2,579 fills across
67 fifteen-minute windows, and the net result was **−$517.42**. The only strategies in profit
were two of the deliberately simple *control* strategies, and their gains are well within
the range of luck.

> **Shadow only.** This project never placed a real order. It has no code that can place one,
> and it used only Kalshi's public, unauthenticated market data. Every order and fill below is
> simulated. Nothing here is financial advice.

## How it works

```
Kalshi REST (1 Hz order books, trades, settlements) ─┐
                                                     ├─► Tick ─► strategies ─► shadow broker ─► SQLite
Coinbase / Kraken / Bitstamp / Gemini WebSockets ────┘          (3 model,     (latency, depth,     │
   (median mid ≈ the CF Benchmarks settlement index)            3 controls)   queue, fees, limits) │
                                                                                                    ▼
                                                                replay ◄── recorded ticks ──► report
```

- **Live feeds** (`kalshi_bot/feeds/`). Polls Kalshi's public REST API once a second for all four
  series, with a client-side token bucket that stays under the rate limit. A spot composite
  (the median of four exchanges' best bid/ask mids) stands in for the index the contracts settle
  on, and its error against the official settlement value is measured, not assumed (about 0 to
  2 basis points).
- **Fair-value model** (`kalshi_bot/model.py`). The probability that the final 60-second average
  of the index ends at or above the strike. It uses Brownian diffusion plus the variance of the
  averaging window, adds basis noise in quadrature, and uses a variance-matched Student-t for fat
  tails. Model strategies blend this with the market mid, because the historical study found the
  market is the better forecaster.
- **Shadow broker** (`kalshi_bot/broker.py`). Built to be honest about a slow bot. A taker
  decision fills only against a later book, at least `latency` seconds after the decision. It
  walks the depth, takes at most a fixed share of the size on display, and gets one attempt.
  Maker quotes fill from public prints through a queue-position model, and quotes that are
  being cancelled stay exposed while the cancel is in flight. The broker applies Kalshi's fee
  formula and enforces per-market and bankroll limits. Replay re-runs any configuration over the
  recorded ticks and reproduces the live fills in almost every market.
- **Strategies** (`kalshi_bot/strategies/`, configured in `config.toml`):

  | Strategy | What it tests |
  |---|---|
  | `fv_taker` | Buys when model fair value beats the ask by 2c after fees, over the whole window. |
  | `fv_late` | The same, in the final 75 seconds, where the 60-second averaging rule applies. |
  | `fv_maker` | Resting bids at fair value minus 1c (makers pay no fee). Tests whether capturing the spread survives adverse selection. |
  | `ctl_random` | A coin-flip taker. It has no edge by construction, so it measures the cost of trading. |
  | `ctl_favorite` | Buys the favourite at 85–97c with 1–5 minutes left. |
  | `ctl_fav_extreme` | Buys the favourite at 97–99c with 3–10 minutes left. This was the one positive-looking cell in the historical study, registered in advance as an out-of-sample test. |

- **Evaluation** (`kalshi_bot/report.py`). All four assets usually move the same way, so the unit
  of evidence is the 15-minute window, not the fill. Confidence intervals come from a bootstrap
  over whole windows. A Bonferroni correction allows for testing several strategies at once. A
  strategy gets a verdict only after 100 windows.

## Before writing the bot: a historical study

[`research/historical_study.md`](research/historical_study.md) covers about 70 days of public
history (6,484 windows per asset). It found that the market is one tick wide and well
calibrated, and that it absorbs spot moves within a second. A taker pays about 2.25c per
contract (fee plus half a tick), and no taker rule tested on history beat that. The study left
two places where an edge could still live: resting (maker) orders and the final 60 seconds.
Neither can be tested on public history, so the bot was built to test them.

## Result

The bot ran from 2026-11-26 07:47 to 2026-11-27 02:35 UTC. It recorded 241,640 ticks (one per
second per asset, with a gap for Kalshi's weekly maintenance) over 67 settled windows and
268 markets. It was then stopped, by choice, before any strategy reached the 100 windows needed
for a verdict.

| Strategy | Settled fills | Windows | Net P&L | 95% CI of total |
|---|---:|---:|---:|---|
| `ctl_favorite` | 153 | 57 | **+$27.69** | −$44 to +$92 |
| `ctl_fav_extreme` | 72 | 42 | **+$18.72** | −$36 to +$51 |
| `fv_taker` | 72 | 33 | −$57.19 | −$164 to +$41 |
| `ctl_random` | 298 | 67 | −$73.98 | −$232 to +$68 |
| `fv_late` | 83 | 31 | −$155.78 | −$265 to −$47 |
| `fv_maker` | 1,873 | 67 | −$276.88 | −$652 to +$99 |
| **Total** | **2,551** (+28 unsettled) | 67 | **−$517.42** | |

In total, $11,592 went into simulated orders (stakes plus fees, including 28 fills in markets
that were still open at the stop). The full report is in [`reports/final.md`](reports/final.md),
and each review is written up in the experiment log, [`JOURNAL.md`](JOURNAL.md).

What the evidence says:
- **The fill model behaves as predicted.** The coin-flip control lost about 2c per contract
  at the moment of each fill, which matches the historical estimate of the cost of trading.
- **The maker strategy gets picked off.** At the first review, 78% of its contracts were
  filled when the market moved through its quote during the roughly 2 seconds that a 1 Hz
  bot's quote stays stale.
- **The model is badly overconfident on late long shots.** `fv_late` claimed an edge of 6c per
  contract and actually lost 10c (realized minus claimed: t = −4.75).
- **Only the "dumb" favourite controls made money,** and both of their confidence intervals
  include zero. `ctl_fav_extreme` lost in only 1 of 42 windows, and that pattern is exactly how
  a favourite-buying strategy looks before its rare large loss arrives. These results are not
  evidence of an edge.

## Running it

```sh
python3.12 -m venv .venv && .venv/bin/pip install -r requirements.txt
.venv/bin/python -m pytest -q                      # 147 tests, no network
.venv/bin/python -m kalshi_bot run                 # record live public data and shadow-trade
.venv/bin/python -m kalshi_bot status              # health check
.venv/bin/python -m kalshi_bot replay --label base --since 7d
.venv/bin/python -m kalshi_bot.report --stdout     # evaluation report
```

`run` polls Kalshi's public API and four exchange WebSockets, and writes about 270 MB a day to
`data/kalshi.db`. `scripts/botctl.sh` installs it as a macOS launchd agent. The recorded
database is not part of this repository.

## Layout

```
kalshi_bot/core.py         shared types, the Strategy protocol, fees
kalshi_bot/feeds/          Kalshi REST, exchange WebSockets, live and replay sources, recorder
kalshi_bot/model.py        fair-value model
kalshi_bot/strategies/     fv_taker, fv_maker, controls
kalshi_bot/broker.py       shadow fills, limits, settlement P&L
kalshi_bot/report*.py      evaluation report and statistics
research/                  the pre-launch historical study and its scripts
scripts/                   launchd control, fill markout analysis
JOURNAL.md                 the experiment log
CLAUDE.md                  the runbook used for the daily reviews (run with Claude Code)
```
