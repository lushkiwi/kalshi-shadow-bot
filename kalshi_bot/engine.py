"""Engine: routes events to the shadow broker and the strategies. Synchronous, no I/O of its own.

Order of work for a Tick: the broker first settles what earlier decisions did against this
tick (fills are never made on the book a decision saw), then each strategy sees the tick with
its current Position and its intents go to the broker. For a Settlement: broker, then strategies.
A strategy that raises is logged and counted; it never stops the others or the engine.
"""
from __future__ import annotations

import logging
from typing import Any

from .core import Event, Settlement, Strategy, Tick

log = logging.getLogger(__name__)

BROKER = "_broker"   # key under which broker failures are counted in `errors`


class Engine:
    def __init__(self, strategies: list[Strategy], broker: Any) -> None:
        self.strategies = list(strategies)
        self.broker = broker
        self.errors: dict[str, int] = {s.name: 0 for s in self.strategies}
        self.errors[BROKER] = 0
        self.intents: dict[str, int] = {s.name: 0 for s in self.strategies}
        self.n_ticks = 0
        self.n_settlements = 0
        for s in self.strategies:
            broker.register(s)

    def handle(self, event: Event) -> None:
        if isinstance(event, Tick):
            self._on_tick(event)
        elif isinstance(event, Settlement):
            self._on_settle(event)
        else:
            raise TypeError(f"unknown event type {type(event).__name__}")

    def _on_tick(self, tick: Tick) -> None:
        self.n_ticks += 1
        broker = self.broker
        try:
            broker.on_tick(tick)
        except Exception:
            self._fail(BROKER, "on_tick", tick.market.ticker)
        ticker = tick.market.ticker
        for s in self.strategies:
            try:
                intents = s.on_tick(tick, broker.position(s.name, ticker))
                if intents:
                    self.intents[s.name] += len(intents)
                broker.submit(s, tick, intents or [])
            except Exception:
                self._fail(s.name, "on_tick", ticker)
                try:
                    broker.submit(s, tick, [])     # a failing strategy must not leave quotes resting
                except Exception:
                    self._fail(BROKER, "submit", ticker)

    def _on_settle(self, s: Settlement) -> None:
        self.n_settlements += 1
        try:
            self.broker.on_settle(s)
        except Exception:
            self._fail(BROKER, "on_settle", s.market.ticker)
        for strat in self.strategies:
            try:
                strat.on_settle(s)
            except Exception:
                self._fail(strat.name, "on_settle", s.market.ticker)

    def _fail(self, who: str, where: str, ticker: str) -> None:
        self.errors[who] = self.errors.get(who, 0) + 1
        n = self.errors[who]
        # Full traceback for the first few and then every 1000th, so a strategy failing on
        # every tick cannot flood the log.
        if n <= 5 or n % 1000 == 0:
            log.exception("%s failed in %s for %s (error #%d)", who, where, ticker, n)

    def error_counts(self) -> dict[str, int]:
        """Errors per strategy name (and under '_broker'), since start."""
        return dict(self.errors)

    def flush(self) -> None:
        self.broker.flush()
