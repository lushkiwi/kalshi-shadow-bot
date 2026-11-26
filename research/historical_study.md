# Kalshi 15-minute crypto markets: is there an edge for a slow retail bot?

Historical study from public, unauthenticated data. Written 2026-11-26. Everything here is reproducible from the scripts in this
directory (see "Reproducing"); full tables are in `research/results/*.md`, of which this document quotes the parts that matter.

## Bottom line

**No taker edge was found, and the evidence that there is none at 1-second/REST latency is fairly strong.** Over 70 days
(2026-09-19 to 2026-11-26, 6,484 windows x 4 assets) the quoted market is one tick wide (1c in the middle, 0.1c in the tails for BTC), its mid is
calibrated at 10/5/2/1 minutes before close (within about 2 points wherever the bucket is large enough to tell, and within about 2 standard errors elsewhere), it forecasts better than the obvious diffusion model
whether that model is fed Coinbase 1-minute bars or Binance 1-second prices (out-of-sample log loss 0.4467 market vs 0.4522 model; when the two disagree the data put
0.13 +/- 0.06 of the weight on the model), and Kalshi trade prices absorb a spot move within the same second. A taker pays 0.07*p*(1-p) (1.75c at 50c) plus half a tick,
a hurdle of about 2.25c at mid prices, and no mispricing I found is that large: trading model-vs-market disagreements of 2-8c loses 0.2-1.0c per contract even with
zero-latency fills and about 10c at the worst quote of the following minute. The effects that are statistically real are too small for a taker: a lag-1 reversal in outcomes
(autocorrelation -0.034 +/- 0.006, worth about 1.7 points), longshots at <=10c overpriced by about 0.5c, and late favourites at 0.90-0.97 with <=2 minutes left overpriced by 1-3c.
The only positive-looking cell, buying 97-99c favourites with 3-10 minutes left, is +0.25c +/- 0.15c per contract on a one-entry-per-market basis (t = 1.7, found by searching) - a hypothesis, not a result.
What the public data cannot properly test, and therefore the only places left where an edge could plausibly live, are (a) resting orders: there is no maker fee on these series, so a maker avoids the taker hurdle, but in a sample of 3.2 million prints makers as a group earned only +0.5c +/- 0.3c (BTC) and +0.1c +/- 0.2c (ETH) per contract to settlement,
so the average maker margin is thin and a slow maker should expect less than the average; whether a particular quoting rule beats that needs order-book and fill data I do not have; and
(b) the sub-minute game in the final 60 seconds, where a slow bot should assume it is the one being picked off.

## 1. Fact checks

Sources are Kalshi's own docs and public API unless stated. The docs quotes were collected by a research sub-agent; I re-fetched and confirmed the rate-limit, fee-rounding and WebSocket pages myself, and
confirmed rate-limit behaviour from response headers. Items marked NOT CONFIRMED are exactly that.

| Question | Answer | Source | Confidence |
|---|---|---|---|
| Taker fee formula | `fee = round up(0.07 x C x P x (1-P))`, C contracts, P price in dollars. 1 contract at 50c = 1.75c; at 98c = 0.137c. | Fee schedule PDF, archived copy dated 2026-06-12, "Last updated and effective: Feb 5, 2026": https://web.archive.org/web/20260612075630/https://kalshi.com/docs/kalshi-fee-schedule.pdf (kalshi.com blocks automated fetches of the live PDF) | High for the formula; the live PDF as of today was NOT retrieved |
| Rounding with fractional contracts / sub-cent prices | The PDF says "rounds to the next cent". The API docs describe a newer mechanism: fees are computed per fill to $0.000001, then a "rounding fee" aligns the balance change to the member's balance precision, and a per-order **fee accumulator** rebates accumulated over-rounding "so that the total fee converges to what a single equivalent fill would cost". "Direct member balances are aligned to $0.0001 (0.01c)"; "Non-direct member balances are aligned to $0.01 (1c)". Net fee = trade fee + rounding fee - rebate. | https://docs.kalshi.com/getting_started/fee_rounding.md | High that this is what the docs say. NOT CONFIRMED: which document governs today, and that an account opened directly at Kalshi is a "direct member" (inference). Verify from `fee_cost` on a few real fills. |
| `fee_type` / `fee_multiplier` | "quadratic" = general fee table (taker only). "quadratic_with_maker_fees" adds maker fees. "FeeMultiplier is a floating point multiplier applied to the fee calculations." All four 15M series: `quadratic`, multiplier 1. | https://docs.kalshi.com/openapi.yaml ; `GET /series/KXBTC15M` | High on quotes; exact multiplier arithmetic NOT CONFIRMED |
| Do makers pay on these series? | **No.** "Trading fees are not charged for orders ... left as resting orders on the orderbook unless they are included in our 'Maker Fees' section." The 15M crypto series are `quadratic`, not `quadratic_with_maker_fees`; `/series/fee_changes?series_ticker=KXBTC15M` is empty. Where maker fees exist: `round up(0.0175 x C x P x (1-P))`, charged only on execution. | Fee schedule (archived) + series endpoint | High |
| Rate limits | Token buckets, separate read/write budgets, most requests cost 10 tokens. Read/write tokens per second: Basic 200/100, Advanced 300/300, Expert 600/600, Premier 1,200/1,200, Paragon 2,400/2,400, Prime 4,800/4,800, Prestige 12,000/9,600. Basic and Advanced read buckets hold 3 seconds of budget; the Basic write bucket holds 1 second. Basic = signup. Advanced = call the upgrade endpoint once one of your last 100 orders was placed via API. Expert and above = share of exchange volume (0.075% and up), reviewed daily. | https://docs.kalshi.com/getting_started/rate_limits.md | High |
| Unauthenticated limit | Docs give no number: "Unauthenticated public requests are subject to separate limits"; "Public endpoints charge your IP address's budget first, even on signed requests". **Observed today** from response headers: `x-ratelimit-limit: 600`, refill 200 tokens/s (remaining 258 with reset 1.71 s), i.e. the same shape as Basic read. Costs seen: order book 10, candlesticks 50, trades 50; `/markets` list calls returned no rate-limit headers. So about 20 order-book polls per second per IP in total. | Headers on `api.elections.kalshi.com` | Observed, not documented; could change |
| WebSocket auth | **Required even for public channels**: "Authentication is required to establish the connection ... Some channels carry only public market data, but the connection itself still requires authentication." Signed string for the handshake: `timestamp + "GET" + "/trade-api/ws/v2"`. Docs now list `external-api-ws.kalshi.com` (and `external-api.kalshi.com` for REST) as the primary hosts; `api.elections.kalshi.com` still works. | https://docs.kalshi.com/websockets/websocket-connection.md , https://docs.kalshi.com/getting_started/quick_start_websockets.md | High |
| Key type | Either: "Two key types are supported: Ed25519 (recommended) ... RSA (2048-bit) - RSA-PSS with SHA-256" (MGF1-SHA256, salt length = digest length). "The PEM header does not identify the key type." | https://docs.kalshi.com/getting_started/api_keys.md | High |
| What else is needed besides the private key | The **Key ID**, sent as `KALSHI-ACCESS-KEY`, plus `KALSHI-ACCESS-TIMESTAMP` (ms, within 30 s of Kalshi's clock) and `KALSHI-ACCESS-SIGNATURE` = base64 signature of `timestamp + METHOD + path` (path from `/trade-api/v2`, without query string). A private key file alone cannot authenticate. | same | High |
| Can the Key ID be recovered? | NOT CONFIRMED. Docs only say the private key cannot be shown again. Keys are listed under API Keys at https://kalshi.com/account/profile and by `GET /api_keys` (which itself needs auth). Most likely the profile page shows the ID of existing keys; if not, generate a new key pair. | - | Low |
| Automated trading rules | API trading is permitted and governed by a Developer Agreement ("By continuing to use or access Kalshi's API, you are agreeing to be bound to our Developer Agreement") - text NOT retrieved. Rulebook (only an old v1.15, Jan 2025, was retrievable) prohibits spoofing, wash trades, money passes, pre-arranged trades. Self-trade prevention modes exist on orders (`taker_at_cross`, `maker`). Series-level prohibition: employees of the source agency and holders of material non-public information. Position accountability level $25,000 per strike per member (an accountability level, not a hard cap). | https://docs.kalshi.com/welcome ; https://assets.kalshi.com/contract_terms/CRYPTO.pdf ; rulebook copy at https://cdn.robinhood.com/assets/robinhood/legal/KalshiEX_LLC_Rulebook.pdf | Medium (current rulebook and Developer Agreement not read) |
| Liquidity programmes | A Liquidity Provider Program lists "Crypto 15min markets" but is for members with a Market Maker Agreement. `/incentive_programs?series_ticker=KXBTC15M&status=active` is empty today. So assume you compete with contracted market makers who are paid to quote. | https://help.kalshi.com/en/articles/15410219-liquidity-provider-program.md | High |
| Settlement | Confirmed: simple average of the CF Benchmarks RTI over the 60 seconds before expiry, rounded to 2 decimals for BTC; YES if "at least" the strike (`strike_type: greater_or_equal`), so an exact tie is YES. "If no data is available or incomplete ... affected strikes resolve to No." In the data the strike equals the previous market's `expiration_value` in 100.00% of consecutive windows. | Contract terms PDF above; market `rules_primary` | High |
| Historical data | `/historical/cutoff` today: markets and trades older than 2026-09-26 are in the historical tier (`/historical/markets`, `/historical/trades`, `/historical/markets/{ticker}/candlesticks`). 15M markets with a strike exist back to 2026-01-13 (tickers back to 2025-12-10 but without `floor_strike`). 1-minute candles: `GET /series/{s}/markets/{t}/candlesticks`, and a batch `GET /markets/candlesticks` (limit: tickers x minutes-in-range <= 10,000), which in practice only returns markets from about the last 70 days; older ones need one `/historical/...` call per market. | Observed + https://docs.kalshi.com/getting_started/historical_data.md | High |

Other things observed in the data: no markets exist for a 2-hour block on Thursdays around 08:00-10:00 UTC (weekly maintenance), and four rows on 2026-04-13 have a mis-scaled `floor_strike` (dropped).

## 2. Base rates (all settled markets with a strike, 2026-01-13 to 2026-11-26)

| Asset | n | Fraction YES (se) | Lag-1 autocorr of outcome | Lag-2 | P(YES \| prev YES) | P(YES \| prev NO) | Median \|settle/strike-1\| | Within 1 bp | Within 2 bp | Exact ties |
|---|---|---|---|---|---|---|---|---|---|---|
| BTC | 29,905 | 0.4952 (0.0029) | -0.034 | -0.024 | 0.478 | 0.512 | 9.4 bp | 6.7% | 13.0% | 0 |
| ETH | 29,904 | 0.4971 (0.0029) | -0.038 | -0.033 | 0.478 | 0.516 | 11.9 bp | 4.8% | 9.9% | 36 |
| SOL | 29,870 | 0.4960 (0.0029) | -0.034 | -0.019 | 0.479 | 0.513 | 14.6 bp | 4.0% | 7.9% | 11 |
| XRP | 27,119 | 0.5009 (0.0030) | -0.024 | -0.020 | 0.489 | 0.513 | 13.6 bp | 5.1% | 8.6% | 478 |

Standard error of each autocorrelation is 0.006.

- **Fraction YES** is indistinguishable from 50% (largest |z| = 1.7). In the last 60 days BTC is 0.483 +/- 0.007, which is just a falling market.
- **Outcomes mean-revert at lag 1 and 2.** This is the one clearly significant base-rate effect (z between -4 and -6.5 per asset, same sign in both halves of the history for every asset), but it has weakened:
  BTC lag-1 is -0.047 in the first half and -0.021 in the second (se 0.008), -0.025 +/- 0.013 in the last 60 days. Part of it is mechanical: the strike is itself a noisy 60-second average, and noise in it pushes consecutive returns in opposite directions.
  It is worth about 1.7 points of probability, less than the 2.25c taker hurdle. Whether the market prices it is tested in section 5.
- **Decided by a hair:** 6.7% of BTC windows settle within 1 bp of the strike and 13% within 2 bp. XRP's settlement value has a coarse grid (about 0.5 bp), so 1.8% of XRP windows are exact ties, which resolve YES.
- **Hour of day:** BTC hourly YES fractions range 0.472-0.536 (chi-square 37.9 on 23 df, p about 0.03). A rule fitted on the first half of history (bet the majority direction of each UTC hour) hits 50.9% (se 0.4%) out of sample for BTC, 50.5% ETH, 49.5% SOL, 49.8% XRP. Not robust. By slot within the hour (pooled): :00 50.0%, :15 49.7%, :30 48.7%, :45 50.4%; the :30 dip is about z = -2 after allowing for cross-asset correlation, one of four slots.
- **Cross-asset:** outcome correlation in the same window is BTC-ETH 0.68, BTC-SOL 0.61, BTC-XRP 0.56, ETH-SOL 0.63 (27,112 common windows). All four go the same way in 64% of windows (12.5% if independent). Positions in different assets in the same window are close to one bet.
- **Volume:** median BTC window traded 3.8 million contracts in the last 30 days (0.83 million over the whole history); ETH 0.23 million, XRP 0.14 million, SOL 0.11 million.

## 3. Market calibration and spreads (2026-09-19 to 2026-11-26, 6,484 windows per asset, 1-minute candles)

Quote = close of the 1-minute candle's yes bid / yes ask. EV columns: buy at that ask (YES) or at 1 - bid (NO), pay 0.07*p*(1-p), hold to settlement. Standard errors clustered by 15-minute window. All four assets pooled, **5 minutes before close**:

| Mid bucket | n | Mean mid | Realised YES (se) | z | EV buy YES, net (se) | EV buy NO, net (se) |
|---|---|---|---|---|---|---|
| 0.00-0.03 | 2,593 | 0.016 | 0.012 (0.003) | -1.4 | -0.6c (0.3) | +0.2c (0.3) |
| 0.03-0.07 | 2,072 | 0.049 | 0.048 (0.006) | -0.1 | -0.5c (0.6) | -0.4c (0.6) |
| 0.07-0.15 | 2,355 | 0.107 | 0.099 (0.007) | -1.0 | -1.8c (0.7) | -0.3c (0.7) |
| 0.15-0.25 | 2,149 | 0.197 | 0.185 (0.010) | -1.3 | -2.9c (1.0) | -0.5c (1.0) |
| 0.25-0.35 | 1,711 | 0.296 | 0.299 (0.012) | +0.3 | -1.8c (1.2) | -2.4c (1.2) |
| 0.35-0.45 | 1,414 | 0.399 | 0.385 (0.014) | -1.0 | -3.8c (1.4) | -0.9c (1.4) |
| 0.45-0.55 | 1,448 | 0.498 | 0.488 (0.015) | -0.7 | -3.3c (1.4) | -1.4c (1.4) |
| 0.55-0.65 | 1,436 | 0.600 | 0.577 (0.014) | -1.7 | -4.7c (1.4) | +0.0c (1.4) |
| 0.65-0.75 | 1,660 | 0.700 | 0.686 (0.013) | -1.1 | -3.5c (1.3) | -0.7c (1.3) |
| 0.75-0.85 | 2,035 | 0.802 | 0.783 (0.010) | -1.8 | -3.6c (1.0) | +0.2c (1.0) |
| 0.85-0.93 | 2,368 | 0.893 | 0.885 (0.008) | -1.1 | -1.9c (0.8) | -0.2c (0.8) |
| 0.93-0.97 | 1,931 | 0.952 | 0.958 (0.005) | +1.0 | +0.1c (0.5) | -1.0c (0.5) |
| 0.97-1.00 | 2,764 | 0.985 | 0.993 (0.002) | +4.9 | +0.7c (0.2) | -1.0c (0.2) |

The same table at 10, 2 and 1 minutes, and for BTC alone, is in `results/quotes.md`. Reading across all 104 bucket cells (13 buckets x 4 horizons x BTC/pooled):

- **The mid is well calibrated.** Almost every bucket is within 2 standard errors; realised YES runs about 1 point below the mid through the middle of the range in this sample because the period's base rate was 48-49% YES, not because of a shape error. No middle bucket offers a positive taker EV on either side beyond noise.
- **Favourite/longshot bias exists only at the extremes and is small.** Longshots are a little overpriced and extreme favourites a little underpriced. Buying whichever side is the favourite at its ask, net of fee, pooled:

| Favourite's ask | 10 min left | 5 min left | 3 min left | 2 min left | 1 min left |
|---|---|---|---|---|---|
| 0.50-0.70 | -2.8c (t -5.2) | -2.1c (-3.0) | -2.2c (-2.6) | -2.0c (-2.1) | +0.5c (0.3) |
| 0.70-0.85 | -2.6c (-4.3) | -2.4c (-3.8) | -3.9c (-5.2) | -2.4c (-2.9) | -2.6c (-2.2) |
| 0.85-0.93 | -0.4c (-0.7) | -1.0c (-1.9) | -1.6c (-2.8) | -2.8c (-4.2) | -0.7c (-0.8) |
| 0.93-0.97 | +0.7c (0.9) | -0.3c (-0.7) | +0.5c (1.2) | -0.8c (-1.7) | -1.7c (-2.4) |
| 0.97-0.99 | +1.7c (3.0), n=182 | +0.6c (2.7), n=3,798 | +0.1c (0.6) | +0.3c (1.2) | +0.0c (0.1) |
| 0.99-1.00 | - | +0.1c (0.2) | +0.15c (2.5) | +0.07c (1.4) | -0.01c (-0.4) |

  Favourites in the 0.50-0.93 range lose roughly the fee plus half the spread, as a calibrated market implies. The 0.97-0.99 row is the only positive one; it is examined, and deflated, in section 5.

**Spreads** (ask - bid at candle close):

| Asset | 14 min left | 10 | 5 | 2 | 1 | Mean when mid in 0.10-0.90 (5 min / 1 min) | Mean when mid outside 0.10-0.90 |
|---|---|---|---|---|---|---|---|
| BTC median | 1.0c | 1.0c | 1.0c | 0.1c | 0.1c | 1.00c / 1.12c | 0.10-0.12c |
| ETH median | 1.0c | 1.0c | 1.0c | 0.2c | 0.1c | 1.17c / 2.04c | 0.2c |
| SOL median | 1.0c | 1.0c | 1.0c | 0.2c | 0.1c | 1.37c / 2.15c | 0.25c |
| XRP median | 1.0c | 1.0c | 1.0c | 0.2c | 0.1c | 1.37c / 2.33c | 0.27c |

BTC is one tick wide essentially always (the fall in the median late in the window is just prices moving into the sub-cent tick zone). The alts are one tick wide early and 2 ticks wide in contested final minutes. Candles do not report size at the touch.

**Taker hurdle** (fee + half the typical BTC spread): 2.25c at 0.50, 1.6c at 0.20/0.80, 1.1c at 0.10/0.90, 0.38c at 0.95, 0.19c at 0.98, 0.12c at 0.99.

## 4. Simple model versus the market

Model: `P(up) = Phi( ln(S*basis/K) / (scale * sigma * sqrt((tau-60)+20)) )`. S is the last Coinbase 1-minute close stamped at or before the decision minute; sigma is trailing realised volatility;
basis corrects Coinbase for its offset to the index using the strike (the official value) against Coinbase's price for the same minute. No lookahead anywhere: the decision at minute m uses the Kalshi quote at the close of candle m and spot data up to m, and fills come from candle m+1.
Tuned on the first half of the sample only (72 configurations: 3 basis choices x 4 volatility lookbacks x 6 volatility scales, by log loss): median basis over the last 8 windows, 60-minute lookback, scale 0.9. Second half (2026-10-23 onward, 3,242 windows) is out of sample.

**Forecast quality, all decision minutes 1-14, four assets pooled**

| Half | Rows | Log loss: model | Log loss: Kalshi mid | Brier: model | Brier: Kalshi mid |
|---|---|---|---|---|---|
| In-sample | 181,440 | 0.4388 | 0.4318 | 0.1455 | 0.1437 |
| Out-of-sample | 181,552 | 0.4522 | 0.4467 | 0.1513 | 0.1498 |

The market mid beats the model for every asset in both halves.

**Who is right when they disagree?** Regression of (outcome - mid) on (model - mid); slope 0 means the market is fully right, 1 means the model is.

| Minutes left | In-sample slope (se) | Out-of-sample slope (se) |
|---|---|---|
| 11-14 | 0.20 (0.10) | 0.00 (0.11) |
| 6-10 | 0.14 (0.07) | 0.14 (0.09) |
| 2-5 | 0.05 (0.06) | 0.18 (0.06) |
| 1 | 0.04 (0.05) | 0.17 (0.06) |
| All | 0.11 (0.05) | 0.13 (0.06) |

The model carries a little information the mid does not (about 13% weight), nowhere near enough: with a typical disagreement of 3 points that is 0.4 points of edge against a 2.25c hurdle. In out-of-sample disagreement buckets the realised frequency sits on the market's number, not the model's
(for example model 0.49 vs mid 0.39: realised 0.390 +/- 0.015, n=4,740; model 0.45 vs mid 0.62: realised 0.583 +/- 0.023, n=1,945).

**Simulated P&L per contract, net of taker fee, out-of-sample half** (trade when model and quote disagree by more than X; decision minutes 1-13; t-statistics use window-clustered standard errors)

| X | Signals | Fill at the quote, zero latency | One tick worse | Quote 60 s later | Worst quote of the following minute |
|---|---|---|---|---|---|
| 2c | 79,397 | -0.96c (t -2.4) | -1.96c (-4.8) | -1.01c (-2.7) | -9.7c (-25) |
| 4c | 41,227 | -0.79c (-1.5) | -1.80c (-3.4) | -0.92c (-1.9) | -10.2c (-20) |
| 6c | 20,421 | -0.74c (-1.1) | -1.75c (-2.6) | -0.89c (-1.4) | -10.9c (-17) |
| 8c | 10,088 | -0.16c (-0.2) | -1.17c (-1.3) | -0.40c (-0.5) | -11.1c (-13) |
| 12c | 2,640 | +1.92c (1.2) | +0.91c (0.6) | +1.16c (0.8) | -11.0c (-7) |
| 18c | 485 | -3.30c (-1.2) | -4.32c (-1.5) | -3.75c (-1.6) | -18.6c (-7) |

In-sample the zero-latency column is -0.81c, -0.90c, -0.66c, -0.32c, -1.93c, -5.47c. There is no threshold at which the strategy is positive in both halves; the +1.9c at X=12c out of sample is -1.9c in sample.
The "worst quote" column is deliberately brutal (a binary's price moves about 10c in a minute, and this assumes you always get the worst of it); the truth for a 1-second bot is between the first and last columns and I cannot place it with 1-minute bars.
By asset at X=6c out of sample (zero latency): BTC -0.6c, ETH -2.2c, SOL -0.6c, XRP +0.6c, each +/- 1.1c.

**Robustness with a faster feed.** Replacing the Coinbase 1-minute close with the Binance 1-second price at the decision instant (2026-10-26 to 2026-11-25, 2,939 windows x 4 assets, no re-tuning) makes the model no better:
log loss 0.4528 vs 0.4451 for the mid; slope -0.03 +/- 0.06; zero-latency P&L -2.0c to -2.7c per contract at X = 3c to 10c (se 0.5-1.3c). With one minute left the mid's log loss is 0.110 and the Binance model's 0.123. Fresher spot data is not the missing ingredient; the market already has it.

**Limits of this test.** One-minute bars cannot see (i) the final 60 seconds, in which the average locks in second by second, (ii) sub-minute latency races, or (iii) how much size is available at the quote. The zero-latency column assumes you trade at a quote that a one-second-late order may no longer find.

## 5. Structural ideas

Ten ideas were tested on the quote panel, eight specified before looking (1-8) and two suggested by the results (9-10, marked post-hoc); together with the calibration scan (104 bucket cells, 36 favourite cells), 72 model configurations and 24 threshold/fill combinations, and the base-rate cuts in section 2 (24 hours, 4 slots, 3 lags), that is on the order of 280 things looked at.
At that count several |t| values near 3 are expected by chance. Values are per contract net of taker fee unless stated; first half / second half of the 70-day sample.

| # | Idea | First half | Second half | Verdict |
|---|---|---|---|---|
| 1 | Fade the previous window's outcome at minute 1 (taker) | -1.7c (t -2.7), n=12,936 | -0.8c (t -1.2) | Loses. Gross and at the mid the fade earns +0.5c (t 0.8) and +1.4c (t 2.3): the reversal is only partly priced, but it is smaller than the cost of taking. |
| 2 | Momentum in the Kalshi mid (does last minute's change predict outcome - mid?) | slope +0.022 (t 2.5) | +0.004 (t 0.5) | Null |
| 3 | Spot momentum over the first 5 minutes not priced at 10 minutes left | +0.003 (t 0.6) | -0.011 (t -2.1) | Null (sign flips) |
| 4 | Alt quotes lag BTC's quote | slope -0.076 (t -4.0) | -0.059 (t -2.9) | Rejected, opposite sign: alt quotes are pulled too far toward BTC's. See 10. |
| 5 | Buy late favourites priced 0.90-0.99, 2 min left / 1 min left | -0.9c (t -2.4) / -0.0c (t -0.1) | -1.1c (t -2.7) / -1.7c (t -3.1) | Loses. Do not chase late favourites below about 0.97. |
| 6 | Buy longshots priced <=0.10 with 5 minutes left | -0.9c (t -2.9); win rate 3.5% vs ask 4.1% | -0.7c (t -2.2); 3.5% vs 3.9% | Loses; longshots are overpriced by about 0.5c before the fee |
| 7 | Opening quote biased (outcome - mid at minute 1) | +0.3c (t 0.4) | -1.2c (t -1.6) | Null |
| 8 | Calibration slope differs in US hours (13-21 UTC) vs other hours, 5 min left | 1.004 / 1.024 (t vs 1: 0.3 / 2.3) | 0.995 / 0.986 (-0.3 / -1.3) | Null |
| 9 | POST-HOC: buy favourites priced 0.97-0.99 with 3-10 minutes left | +0.48c (t 2.6), n=10,047 stacked minutes | +0.41c (t 2.1), n=8,839 | Hypothesis only; see below |
| 10 | POST-HOC: when an alt's quote differs from BTC's by more than 25c, back the alt's own direction | +1.5c (t 1.9), n=14,562 | +0.3c (t 0.3) | Not established |

**Idea 9 deflated.** Stacking every qualifying minute overstates the evidence. Taking one entry per market (the first minute, 3-10 minutes before close, at which the favourite's ask is in 0.97-0.99):
10,736 markets in 4,588 windows, win rate 98.28% against a break-even of 98.14% (ask 0.9788 plus fee), 185 losses. Net EV +0.25c per contract (se 0.15c, t = 1.7); +0.27c in the first half and +0.24c in the second; BTC +0.33c, ETH +0.07c, SOL +0.38c, XRP +0.23c (each se about 0.25c).
Filled 60 seconds late it is +0.18c (se 0.14c); at the worst quote of the following minute it is -0.77c. Daily P&L t-statistic 1.4 over 69 days, 28 losing days. Neighbouring bands are consistent with a smooth effect rather than one lucky cell
(0.95-0.97: +0.29c, t 1.1; 0.97-0.98: +0.57c, t 3.0; 0.98-0.99: +0.35c, t 2.7; 0.99-0.995: +0.15c, t 0.8, all on the stacked basis), and it is the mirror image of idea 6. It is a payoff of about 0.25c on 98c at risk with a 1.7% chance of losing the 98c, losses cluster across assets, and resolving a 0.25c edge to t = 3 needs roughly 35,000 markets (about 7 months of all four assets). Treat it as the best available hypothesis, not as an edge.

**How fast is the market?** From the trade-print sample (section 7), regressing second-by-second changes in the Kalshi print price on Binance 1-second returns at leads and lags:
for BTC (40 windows, 20,605 seconds) the whole response (1.3c of YES price per 1 bp of spot, when the price is between 0.15 and 0.85) arrives in the **same second** as the Binance move, slightly overshoots, and Kalshi prints even move a little in the second *before* Binance (coefficient t = 12), which means the quoters watch venues that lead Binance. For ETH (139 windows) 87% arrives in the same second and the rest in the next.
A bot that sees spot one second late and takes another second to act is trading on information the book has already absorbed.

**How much is knowable in the final minute?** Using Binance 1-second data and projecting the final average as (seconds already seen + remaining seconds at the current price):

| Seconds into the 60-second averaging window | 0 | 10 | 20 | 30 | 40 | 50 | 58 |
|---|---|---|---|---|---|---|---|
| BTC: sign of projection vs strike is right | 94.5% | 96.1% | 96.7% | 97.3% | 97.7% | 97.9% | 98.0% |
| BTC: windows where the model is beyond 1% / 99% | 64% | 70% | 75% | 80% | 82% | 83% | 83% |

It never exceeds 98% because of tracking error against the official index (section 6). For comparison the Kalshi mid is already at or beyond 0.01/0.99 in 70% of windows, and 0.03/0.97 in 78%, at second 0. The market is at least as decided as the model before the averaging window even opens.

## 6. Tracking error against the official settlement value

Own estimate E of the official 60-second average A, in bps of price. "After basis removal" subtracts the median of ln(A/E) over the previous 8 settled windows (available to a live bot). "Side agreement" is how often the estimate lands on the same side of the strike as the official value.

| Estimate | Windows | Error sd after basis removal | Abs error: median / 90th / 99th pct | sd of window-return error | Side agreement, all windows | ...settle within 1 bp of strike | 1-2 bp | 2-5 bp | over 5 bp |
|---|---|---|---|---|---|---|---|---|---|
| BTC: Coinbase trade tape sampled each second, 60 s mean | 31 (9 quiet overnight hours) | 0.47 | 0.34 / 0.65 / max 1.05 | 0.50 | 31 of 31 | too few | too few | 100% | 100% |
| BTC: Coinbase 1-minute candle, (O+H+L+C)/4 | 6,943 | 1.26 | 0.61 / 1.78 / 4.0 | 1.61 | 97.7% | 75% | 96% | 99.3% | 100% |
| BTC: Coinbase last trade before close (no averaging) | 6,943 | 3.12 | 1.40 / 4.6 / 10.6 | 4.15 | 95.2% | 67% | 83% | 95% | 99.7% |
| BTC: Binance 1-second closes, 60 s mean | 2,939 | 1.26 | 0.62 / 1.80 / 4.6 | 0.92 | 98.0% | 74% | 92% | 99.5% | 100% |
| BTC: Binance last tick (no averaging) | 2,939 | 3.83 | 1.63 / 5.7 / 12.5 | 4.97 | 95.4% | 73% | 78% | 92% | 99.4% |
| ETH: Binance 1-second, 60 s mean | 2,939 | 1.27 | 0.66 / 1.92 / 4.1 | 1.10 | 98.3% | 66% | 94% | 99.7% | 100% |
| SOL: Binance 1-second, 60 s mean | 2,939 | 1.42 | 0.72 / 2.14 / 4.7 | 1.11 | 98.3% | 66% | 88% | 98.3% | 100% |
| XRP: Binance 1-second, 60 s mean | 2,939 | 1.52 | 0.89 / 2.32 / 4.3 | 1.31 | 98.0% | 67% | 86% | 98.0% | 100% |

- **Averaging matters most.** A 60-second mean of Binance 1-second prices is within about 1.3 bps (one sd) of the official BTC value after re-basing; using the last tick instead triples the error.
  A proper 1-second average of the Coinbase tape did better still, 0.5 bp sd with no re-basing needed, but that is only 31 windows from nine quiet overnight hours (the full tape is expensive to pull), so read it as "about half a bp in calm conditions", not as a tail estimate.
- **Overall side agreement is about 98%, but it is the wrong 2%.** When the window settles within 1 bp of the strike (6.7% of BTC windows) a single-exchange estimate has the side right only about three times in four; between 1 and 2 bp it is 92-97%; beyond 5 bp it is effectively always right.
  So in roughly one window in fifty a bot using a Binance or 1-minute-bar estimate does not know which side it is on at the moment of expiry, and those are the windows where late prices are still away from 0 and 1.
  With a 0.5 bp estimator the unknowable zone shrinks to windows settling within about half a bp of the strike, which is 3.2% of BTC windows (1.5% within a quarter bp).
- Binance (USDT quote) carries a basis of -11 to -14 bps to the index that drifts by a few bps (sd 3-4 bps unadjusted), so it must be re-based continuously; Coinbase's basis is under 1 bp. Shifting the Binance window one second earlier fits slightly better (return-error sd 0.89 vs 0.92 bps), consistent with Binance leading the index by about a second.
- The index is a composite of several exchanges that, as far as I know, does not include Binance (CF Benchmarks' methodology was not re-read for this study); a multi-venue estimate from its actual constituents should do better than these single-venue numbers. I did not build one.

## 7. Trade-print sample: who earns the spread?

Every public print for a random sample of windows: 40 BTC windows from the last 30 days (1.81 million prints, 153 million contracts) and 266 ETH windows from the last 60 days (1.41 million prints, 57 million contracts).
Each print names the taker's side, so the taker's P&L to settlement is known, and the maker's is the opposite with no fee. Contract-weighted, standard errors clustered by window:

| | Windows | Taker, before fee (se) | Average taker fee | Taker, after fee (se) | Maker (se) |
|---|---|---|---|---|---|
| BTC, all prints | 40 | -0.52c (0.33) | 0.77c | -1.29c (0.31) | +0.52c (0.33) |
| ETH, all prints | 266 | -0.14c (0.22) | 0.73c | -0.86c (0.22) | +0.14c (0.22) |
| BTC, more than 10 min left | 40 | -2.2c (1.5) | 1.49c | -3.7c (1.4) | +2.2c (1.5) |
| BTC, 5-10 min left | 40 | +0.7c (0.8) | 1.03c | -0.4c (0.8) | -0.7c (0.8) |
| BTC, 1-5 min left | 40 | -0.3c (0.5) | 0.44c | -0.8c (0.5) | +0.3c (0.5) |
| BTC, final 60 s | 40 | -0.10c (0.09) | 0.10c | -0.20c (0.10) | +0.10c (0.09) |
| ETH, more than 10 min left | 266 | -0.6c (0.7) | 1.44c | -2.0c (0.7) | +0.6c (0.7) |
| ETH, final 60 s | 266 | -0.19c (0.19) | 0.16c | -0.36c (0.20) | +0.19c (0.19) |

- **Takers as a group lose about the fee** (-0.9c to -1.3c per contract, t = -4), which is what a calibrated market implies.
- **Makers as a group earn 0.1-0.5c per contract, not distinguishable from zero**, in a market whose quoted half-spread is 0.5c at mid prices. Most of the spread is handed back to adverse selection, and this is the average over all makers, including the fastest and the contracted ones. A slower maker should expect worse than the average. The fee, at about 0.75c per contract traded, is the largest and only reliable transfer in this market, and it goes to the exchange.
- There is a hint that makers do better in the first five minutes of a window (+2.2c +/- 1.5c BTC, +0.6c +/- 0.7c ETH); it is not significant.
- **Pace:** a BTC window has a median of 41,000 prints (about 45 per second) and 3.9 million contracts, median print 11 contracts; 14% of contracts trade in the final 60 seconds. ETH: 5,200 prints and 0.2 million contracts per window, 18% in the final 60 seconds. One second of latency in BTC is roughly 45 trades.
- Caveats: 40 BTC windows is small, P&L within a window is dominated by that window's outcome (hence the wide errors early in the window), and a split by price paid is not reliable at this sample size (in `results/trades.md` for completeness).

## What the data cannot tell us

- **Depth and queue position.** Candles give best bid/ask without size; I cannot say how many contracts are available at the quotes used above, nor where a resting order would sit in the queue.
- **Anything inside a minute.** The final 60 seconds, where the average locks in and prices jump, is visible only through trade prints, which show trades and not quotes. All fill assumptions at "zero latency" are optimistic for a 1-second bot by an amount I cannot measure.
- **Maker economics.** Resting orders pay no fee, so a maker starts 2.25c ahead of a taker at mid prices, but who gets filled and when (adverse selection by faster participants and by contracted market makers) needs order-book snapshots and actual or carefully simulated fills.
- **The index itself.** BRTI ticks are not public; Coinbase and Binance are proxies.
- **Other regimes.** Quote data cover 70 days (2026-09-19 to 2026-11-26), a falling, moderately volatile market with volumes about 4x the yearly median. Base rates cover 10.5 months. Fee or tick-size changes earlier in the year were not checked.
- **Documents not read:** the live fee schedule PDF, the Developer Agreement, the current rulebook.

## Recommendations for the shadow bot

1. **Make its first job data collection.** Poll the order book (several levels, both sides) for all four series at 1 Hz (4 x 10 tokens/s of the 200 tokens/s IP budget) and the public trades feed, and record a per-second spot feed from the index's constituent exchanges (check CF Benchmarks' current list; I did not verify it today - Coinbase, Kraken, Bitstamp and Gemini are the ones I would expect) plus Binance as a leading indicator, all with local receive timestamps. That fills every gap listed above. WebSocket data needs an authenticated connection, which needs the Key ID that goes with the private key.
2. **Do not shadow-trade model-versus-market as a taker.** It is the best-tested idea here and it loses at every threshold. Keep the model only as a fair-value input.
3. **Test passive quoting first.** Shadow a resting order at the best bid/ask (skewed by fair value and by the lag-1 reversal, which is worth about 1 point at the open), count a fill only when a later opposite-side taker print trades through or at the price after the displayed size ahead has traded, and record mark-outs at 1 s, 5 s, 30 s and at settlement. The question is whether fills are profitable after adverse selection with a zero fee; pull quotes before the final minute.
4. **Log the extreme-favourite trade without believing it.** Whenever a side is offered at 0.97-0.99 with 3-10 minutes left, record the ask, the size available, the ask one second later, and the outcome. Pre-register the rule as written here so the next 5,000-10,000 markets are a clean out-of-sample test.
5. **Build and score a settlement estimator.** Reproduce the 60-second average from constituent exchanges and compare it with `expiration_value` every window; target well under 1 bp. Flag windows projected to finish within 2 bp of the strike as unknowable and never hold size into them on the strength of the estimate.
6. **Things to avoid:** buying favourites at 0.90-0.97 with two minutes or less left (-1c to -3c), buying longshots at 10c or less (-0.7c to -0.9c), fading the previous outcome as a taker (-0.8c to -1.7c), and treating BTC/ETH/SOL/XRP positions in the same window as diversified.
7. **Verify fees with a handful of 1-contract fills** once authenticated: check `fee_cost` against 0.07*p*(1-p) and see whether rounding is to the cent or to 0.01c for this account. At 1 contract and cent rounding the fee at 50c is 2c, not 1.75c.

## Reproducing

```
cd research
../.venv/bin/python fetch_markets.py                         # all settled markets, 4 series (about 100 calls)
../.venv/bin/python fetch_candles.py 2026-09-19 2026-11-27   # Kalshi 1-minute candles via the batch endpoint
../.venv/bin/python fetch_spot.py coinbase 2026-09-14 2026-11-27
../.venv/bin/python fetch_spot.py binance 2026-10-26 2026-11-26
../.venv/bin/python fetch_spot.py cbtrades 9 BTC-USD         # full Coinbase tape, last 9 h (not cached per page)
../.venv/bin/python fetch_trades.py 40 30 KXETH15M,KXBTC15M  # Kalshi prints, 40 random windows (seed 7)
../.venv/bin/python fetch_trades.py 250 60 KXETH15M 11       # more ETH windows (seed 11); 266 distinct ETH windows in total
../.venv/bin/python build_panel.py
../.venv/bin/python analyze_base.py     > results/base.md
../.venv/bin/python analyze_quotes.py   > results/quotes.md
../.venv/bin/python analyze_fav.py      > results/fav.md
../.venv/bin/python analyze_binance.py  > results/binance.md
../.venv/bin/python analyze_tracking.py > results/tracking.md
../.venv/bin/python analyze_trades.py   > results/trades.md
../.venv/bin/python analyze_leadlag.py  > results/leadlag.md
```

All HTTP responses except the newest pages and the two trade tapes are cached under `research/cache/`, so reruns of the analysis make no network calls. Requires numpy and pandas (installed into `.venv`). No authenticated request was made and no key file was read.
