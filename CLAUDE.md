# Kalshi 15-minute crypto shadow bot

Paper-trades Kalshi's "price up in next 15 mins?" markets (BTC, ETH, SOL, XRP) against live
data to find out whether any strategy has a real edge. **Shadow only.** No code here places
orders, and none may be added without the owner asking for it in person.

## Hard rules
- Never send an order or any authenticated request to Kalshi. Never read, print, move or
  commit `crypto_bot.txt` (a private key; it is git-ignored and unused).
- Never delete or rewrite `data/kalshi.db`. It is the only copy of the recorded history.
- `run = 'live'` orders and fills are the experiment's record. Never edit or delete them.
- Subagents: Sonnet for simple work, Opus for complex work, never Fable. Prefer doing small
  things inline.

## Layout
- `kalshi_bot/core.py` — shared types (Tick, Book, Spot, OrderIntent, Strategy protocol, fees). The contract.
- `kalshi_bot/feeds/` — Kalshi public REST polling, exchange WebSocket spot composite, `LiveSource`, `ReplaySource`.
- `kalshi_bot/model.py` — P(final 60s average >= strike) with basis noise and fat tails.
- `kalshi_bot/strategies/` — `fv_taker`, `fv_maker`, controls. Registered in `strategies/__init__.py`.
- `kalshi_bot/broker.py` — shadow fills (latency, depth walk, maker queue), limits, settlement P&L.
- `kalshi_bot/report.py` — evaluation report. `kalshi_bot/__main__.py` — CLI.
- `config.toml` — everything tunable. `[[strategy]]` blocks define the running shadow strategies.
- `research/historical_study.md` — the pre-launch study of ~70 days of history. Read its bottom line.
- `JOURNAL.md` — the experiment log. Every review appends to it.
- `data/kalshi.db` — live recording + live shadow orders. `data/replay.db` — replay output. Both git-ignored.

## Commands
```
.venv/bin/python -m kalshi_bot status                      # health; exit 0 healthy, 2 stale, 1 no data
.venv/bin/python -m kalshi_bot.report --since 24h          # writes reports/latest.md and .json
.venv/bin/python -m kalshi_bot.report --stdout             # whole history to the terminal
.venv/bin/python -m kalshi_bot replay --label base --since 7d                       # current config over recorded ticks
.venv/bin/python -m kalshi_bot --config /path/candidate.toml replay --label cand --since 7d
.venv/bin/python -m kalshi_bot.report --db data/replay.db --compare replay:base replay:cand
.venv/bin/python -m pytest -q                              # must pass before any restart
scripts/botctl.sh status|start|stop|restart|logs           # the launchd service
```
Kalshi closes for weekly maintenance on Thursdays, about 08:00-10:00 UTC. No markets exist
then, the markets that closed at 08:00 settle late, and the bot idles (`status` says so and
stays healthy; the `kalshi` heartbeat shows not-ok). That gap is expected, not a fault.

The bot runs as the launchd agent `com.kalshi.shadowbot` (see `scripts/botctl.sh`); logs are in
`logs/bot.log`. It only records while this Mac is awake.

## What is known so far (from the study, before any shadow data)
- The market is one tick wide on BTC and well calibrated; prices absorb spot moves within a second.
- Taker cost is about 2.25c per contract at 50c (fee 0.07*p*(1-p) plus half a tick). No taker
  rule tested on history beat it. Expect taker strategies to lose roughly that.
- When the model and the market disagree, history puts about 13% weight on the model.
- Makers pay no fee. Makers as a group earned about +0.1 to +0.5c per contract in a small sample.
  A slow maker should expect less. This and the final 60 seconds are the only places an edge
  could plausibly live, and neither can be tested on public history: that is what this bot is for.
- All four assets move together (same direction in 64% of windows), so the unit of evidence is
  the 15-minute window, not the fill.

## Review runbook (the scheduled review follows this)
The aim of a review is a correct picture of what the evidence shows, and a change only when the
evidence supports one. Most reviews should end with "no change".

1. **Health first.** `scripts/botctl.sh status` and `python -m kalshi_bot status`. If the bot is
   down or stale, read `logs/bot.log`, fix the cause, run the tests, restart, and note it in the
   journal. A crash loop or a feed that is down is the review's first job.
2. **Report.** `python -m kalshi_bot.report --since 24h` and one over the whole history. Read
   `JOURNAL.md` (last few entries) before forming a view, so that open hypotheses are checked
   rather than reinvented.
3. **Judge by the report's verdict column**, which clusters by 15-minute window. Rules:
   - "insufficient data": change nothing about that strategy for performance reasons.
   - A strategy is not good because its P&L is positive, nor bad because it is negative, unless
     the confidence interval excludes zero. With N strategy versions under test, expect about
     N/20 false "promising" verdicts; use the Bonferroni column.
   - Compare model strategies against the controls: `ctl_random` measures the cost of trading
     under the shadow fill model. A model strategy that does not beat it has no edge.
   - Bugs are different from performance. Fix bugs (errors in the log, impossible fills, a
     strategy that never trades because of a mis-set gate, calibration that is wildly off for a
     mechanical reason) whenever found.
4. **Changing a strategy.** State the hypothesis in the journal before testing it. Test with
   `replay` on recorded ticks: baseline and candidate over the same span, compare with
   `--compare`. Tune on the older part of the data and confirm on the most recent part that was
   not used for tuning. Adopt only if the held-out part agrees. Then bump the strategy's
   `version` in `config.toml` (never reuse a version with different params or logic), or add
   it as a new `[[strategy]]` beside the old one when the old one's record is worth continuing.
   At most two strategy changes per review, and keep at most eight strategies enabled.
5. **Retire** a strategy (set `enabled = false`) only when its verdict is "likely negative", or
   to make room. Never retire the controls.
6. **Ship.** `python -m pytest -q` must pass. Commit with a message saying what changed and why.
   `scripts/botctl.sh restart`, then confirm `python -m kalshi_bot status` is healthy a minute
   later and the log shows the new versions.
7. **Journal.** Append a dated entry to `JOURNAL.md`: health, the scoreboard in two or three
   lines, what was concluded, what was changed (with versions), and what the next review should
   check. Commit it.
8. **Report to the owner** in the thread: what the evidence shows so far in plain words, what
   changed, and anything that needs their decision. Raise it with them, without acting, if: a
   strategy stays "promising" across two weeks and survives Bonferroni (the question of trying
   it with real money is theirs alone); the disk is filling (`data/` over 20 GB); or the
   evidence says the whole idea should be dropped.

## Known limits of the shadow fills
Taker fills use the next recorded book at least `latency` seconds after the decision, capped by
`participation`. Maker fills come from public prints plus a queue model; they are the least
trustworthy number here and are optimistic in ways that cannot be measured without real orders.
Data arrives by 1 Hz REST polling because the Kalshi WebSocket needs an API key ID we do not have.
