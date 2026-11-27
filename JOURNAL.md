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

**Launch notes (same night).**
- The bot started at 07:47 UTC, 13 minutes before Kalshi's weekly maintenance (Thursdays about
  08:00-10:00 UTC). It recorded one partial window with 21 shadow fills, then idled as designed.
  Those four markets had not settled when this was written. The first review must confirm that
  the bot resumed ticking at 10:00 UTC by itself and that those fills received a result and P&L.
  This is the first time the live path has crossed a maintenance gap, so check it rather than assume.
- Fixed before launch: maker quotes cancelled a few seconds before a late-delivered print were
  missing that fill (flattering the maker). See commit "Broker: let late-delivered prints fill
  quotes cancelled after the print".
- Early basis readings from the feed test (two or three settlements per asset): BTC about 0 bp,
  ETH about -2.7 bp, SOL about -1.5 bp, XRP about -1.0 bp, each stable to a few tenths. The bias
  correction needs 5 settlements before it switches on; check it has.
- The database grows about 260 MB per day.

## 2026-11-26 — first daily review (15:15 UTC, 7.5 hours after launch)

**Health.** Healthy, no crash since launch. 78,600 ticks, exactly 1 per second per asset; the
only gap is the maintenance window (07:59:59-10:00:00 UTC). The launch-night questions:
- The bot resumed by itself at 10:00:00 UTC. The four markets that closed at 08:00 settled at
  10:06 and the 21 pre-maintenance fills got a result and P&L. Nothing is unsettled.
- Basis against the official value, 22 settlements per asset (median, bp): BTC -0.0, ETH -2.0,
  SOL -1.4, XRP -1.6; std 0.4-0.8. The bias correction switched on at the 5th settlement (11:00 UTC).
- Settlement is recorded a median 11 s after close. The database grows about 270 MB per day.
- Log: four warnings in total (Kalshi 500s during maintenance, one Bitstamp reconnect).

**Scoreboard (22 windows, 88 markets).** Every strategy is "insufficient data"; 100 windows are
needed before any verdict.

| Strategy | Fills | Net P&L | 95% CI of total | Markout at fill, c/contract |
|---|---|---|---|---|
| `ctl_random` | 99 | -$0.61 | -$97 to +$94 | -2.06 +/- 0.22 |
| `ctl_favorite` | 49 | +$11.29 | -$26 to +$44 | -1.30 +/- 0.14 |
| `ctl_fav_extreme` | 23 | -$12.28 | -$63 to +$16 | -0.31 +/- 0.06 |
| `fv_taker` | 22 | -$23.65 | -$79 to +$25 | -1.85 +/- 0.58 |
| `fv_late` | 21 | +$4.50 | -$64 to +$90 | -1.70 +/- 0.21 |
| `fv_maker` | 611 | -$229.94 | -$431 to -$50 (t -2.2, p 0.04, fails Bonferroni) | -1.37 +/- 0.10 |

Markout = the side's mid at the fill minus price and fee (new: `scripts/markout.py`, read-only).
It is the low-noise answer to "was this a good price", where settlement P&L is one coin flip per
window.

**What this shows.**
- `ctl_random` costs 2.06c per contract at the fill, as the study predicted (2-2.5c). Its
  settlement P&L of about zero is luck. The taker fill model behaves as intended.
- `fv_maker` is being picked off, which answers the launch question. 78% of its contracts come
  from the crossed-book rule (the market moved through the quote), the median fill is 2.0 s after
  the quote was placed, and the fill is 1.4c worse than the mid at that moment, still about
  -1.6c +/- 0.8 a minute later. Early in a window fair value moves about a tick per second, and a
  quote here is exposed for about 2 s. Of the -$230, about -$65 is this adverse selection and the
  rest is the direction of 22 windows (noise). 84% of its fills land in its first minute of
  quoting (13-14 minutes to close), where it spends the whole $25, so it says nothing yet about
  the rest of the window.
- The takers and the two favourite controls have too few fills to say anything.

**Properties of the fill model worth knowing (not changed).**
- Effective taker latency is 1.9 s, not the configured 1.0 s: with 1 Hz books the first book
  that is at least 1.0 s newer than the decision is two polls later. Pessimistic, and the
  reason 25-57% of taker orders miss.
- Replay reproduces live fills market by market for every strategy, with two exceptions: the
  launch window (live was restarted three times in it) and the first BTC market after
  maintenance, where replay knows the strike a few seconds before live did. The second can
  recur in the first market after any gap; one market a week per asset, so it is ignored.

**Bug fixed.** The launch-night change that lets a late print fill a cancelled quote released
that quote's budget too early: a newer quote could take it and both could fill. `fv_maker`
exceeded its $25 cap in 7 of 90 markets ($9.62 in total, worst $29.40). Maker fills are now cut
back to the cap, oldest fill first (commit "Broker: a late print on a cancelled quote can no
longer breach the market cap", with a test). Replay of the day: over-cap markets 8 -> 0, takers
unchanged, `fv_maker` 4,072 -> 4,050 contracts. Too small to justify a new version; `fv_maker`
stays v1 and the seven recorded over-cap markets stay as they are. Bot restarted 15:24 UTC.

**Changes.** No strategy change. All six remain version 1.

**Hypothesis, stated before any test (do not test until there are 100+ windows).**
H1: `fv_maker` v1 loses because a 1c margin is smaller than the move it is exposed to while its
quote is stale. A margin of 2-3c would give far fewer fills with a markout near zero or better.
Test by replay with `margin = 0.02` and `0.03` beside the baseline; tune on the older two thirds
of windows, confirm on the newest third; judge by window-clustered P&L and by 60 s markout.
If no margin gets the 60 s markout above zero, a 1 Hz maker has no edge here and that is the finding.

**For the next review.**
- Confirm no market exceeds its cap since 15:24 UTC:
  `SELECT strategy, ticker, SUM(price*qty+fee) c FROM fills WHERE run='live' GROUP BY 1,2 HAVING c > 25.0001`
  should list only the seven `fv_maker` markets closing between 11:15 and 15:15 UTC on 2026-11-26.
- Run `scripts/markout.py` again. Does `ctl_random` stay near -2c, and `fv_maker` near -1.4c?
- With about 96 windows a day, the verdict column starts to mean something from 2026-11-27.
  H1 can be tested then, not before.

## 2026-11-26 — note between reviews (21:05 UTC, 45 windows)

Not a review; one observation for the next one to check. No change made.

`fv_late` v1 has lost $94.52 on $167.83 staked (53 fills, 20 windows). It buys the long shot
near the strike in the last 75 s: average price 4-20c, spot 1.3-2.7 bp from the strike. For the
side it buys the model says 36-60% (by asset: BTC 0.39, ETH 0.60, SOL 0.36, XRP 0.50), the
market says 8-20%, and the side won 10%, 11%, 2% and 0% of contracts. The market is right and
the model is far too uncertain here. Fills are selected for disagreement, so some gap is
expected, but not this much.

Treat as a possible mechanical fault before treating it as performance (runbook step 3):
check the in-window branch of `prob_yes` (running mean, remaining variance at tau < 60), the
sign and size of the basis bias correction (ETH/SOL/XRP are -1.5 to -1.9 bp, BTC is 0, and ETH
is the worst), and the basis-noise term, which at std 0.4-0.8 bp is as large as the distance
to the strike. A calibration table of `p_model` vs outcome for all ticks with tau < 60 (not
only fills) would separate "model is wrong" from "fills are selected".

## 2026-11-27 — stopped by the owner (02:35 UTC)

The owner asked for the bot to be stopped (fan noise on this Mac). The launchd agent is removed
(`scripts/botctl.sh uninstall`) and the daily review task is paused. **Do not restart the bot
unless the owner asks.** Recording ends at 2026-11-27 02:34:57 UTC; anything after that is a
deliberate gap, not a fault.

State at the stop: 67 settled windows, 268 markets, 2,579 live fills, $11,592 staked, net
-$517.42. By strategy: `fv_maker` -$276.88, `fv_late` -$155.78, `ctl_random` -$73.98,
`fv_taker` -$57.19, `ctl_favorite` +$27.69, `ctl_fav_extreme` +$18.72. The 28 fills in the
market open at the stop have no result; they will settle if the bot runs again within 7 days.
The `fv_late` note above is still open. To resume: `scripts/botctl.sh start`, then re-enable
the review task.
