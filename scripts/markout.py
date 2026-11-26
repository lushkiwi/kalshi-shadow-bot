#!/usr/bin/env python3
"""Markout of shadow fills: the side's mid some seconds after each fill, minus the price paid
and the fee. Read-only; standard library only.

Settlement P&L is one coin flip per window, so it needs hundreds of windows to say anything.
Markout asks a narrower question with far less noise: was the fill a good price at the time?
A fill model with no edge and no cost gives 0; a taker should show about minus (half-spread +
fee); a maker that is picked off shows a negative number already at 0 seconds.

    .venv/bin/python scripts/markout.py                 # live run, whole history
    .venv/bin/python scripts/markout.py --since 24      # fills in the last 24 hours
    .venv/bin/python scripts/markout.py --db data/replay.db --run replay:base

Errors are standard errors over 15-minute windows (the unit of evidence), in cents per
contract. Fills whose horizon falls past the close, or onto a one-sided book, are left out of
that horizon, so the late-window strategies have thin and selected samples at long horizons.
"""
from __future__ import annotations

import argparse
import bisect
import json
import sqlite3
import statistics
import time
from collections import defaultdict

HORIZONS = (0, 10, 60, 300)


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--db", default="data/kalshi.db")
    ap.add_argument("--run", default="live")
    ap.add_argument("--since", type=float, default=None, help="only fills from the last N hours")
    args = ap.parse_args()

    db = sqlite3.connect(f"file:{args.db}?mode=ro", uri=True)
    db.row_factory = sqlite3.Row
    since = 0.0 if args.since is None else time.time() - args.since * 3600.0

    mids: dict[str, list[tuple[float, float | None]]] = {}

    def mid_at(ticker: str, ts: float) -> float | None:
        """YES mid of the first tick at or after `ts` (within 5s), None if missing or one-sided."""
        if ticker not in mids:
            out = []
            for r in db.execute("SELECT ts, yes_bids, no_bids FROM ticks WHERE ticker = ? ORDER BY ts",
                                (ticker,)):
                yb, nb = json.loads(r["yes_bids"]), json.loads(r["no_bids"])
                out.append((r["ts"], (yb[0][0] + 1.0 - nb[0][0]) / 2.0 if yb and nb else None))
            mids[ticker] = out
        tk = mids[ticker]
        i = bisect.bisect_left(tk, (ts,))
        return None if i >= len(tk) or tk[i][0] - ts > 5.0 else tk[i][1]

    fills = db.execute(
        "SELECT f.strategy, f.version, f.ts, f.ticker, f.side, f.kind, f.price, f.qty, f.fee, f.pnl, "
        "m.close_ts, o.ts AS order_ts, o.meta FROM fills f JOIN markets m ON m.ticker = f.ticker "
        "JOIN orders o ON o.id = f.order_id WHERE f.run = ? AND f.ts >= ? ORDER BY f.strategy, f.version",
        (args.run, since)).fetchall()
    groups: dict[tuple[str, str], list[sqlite3.Row]] = defaultdict(list)
    for f in fills:
        groups[(f["strategy"], f["version"])].append(f)

    print(f"run {args.run!r}, {len(fills)} fills; cents per contract after fees, +/- SE over windows")
    print(f"{'strategy':<20}{'fills':>6}{'contracts':>10}"
          + "".join(f"{f'{h}s':>16}" for h in HORIZONS) + f"{'settled':>10}")
    for (name, version), rows in sorted(groups.items()):
        cells = []
        for h in HORIZONS:
            by_window: dict[float, list[float]] = defaultdict(lambda: [0.0, 0.0])
            for f in rows:
                if f["ts"] + h >= f["close_ts"] - 1.0:
                    continue
                mid = mid_at(f["ticker"], f["ts"] + h)
                if mid is None:
                    continue
                side_mid = mid if f["side"] == "yes" else 1.0 - mid
                w = by_window[f["close_ts"]]
                w[0] += (side_mid - f["price"]) * f["qty"] - f["fee"]
                w[1] += f["qty"]
            qty = sum(w[1] for w in by_window.values())
            per = [w[0] for w in by_window.values()]
            if len(per) < 2 or qty <= 0:
                cells.append(f"{'-':>16}")
                continue
            se = statistics.stdev(per) * len(per) ** 0.5 / qty
            cells.append(f"{f'{sum(per) / qty * 100:+.2f} +/- {se * 100:.2f}':>16}")
        done = [f for f in rows if f["pnl"] is not None]
        q_done = sum(f["qty"] for f in done)
        settled = f"{sum(f['pnl'] for f in done) / q_done * 100:+.2f}" if q_done else "-"
        qty_all = sum(f["qty"] for f in rows)
        print(f"{name + ' v' + version:<20}{len(rows):>6}{qty_all:>10.0f}{''.join(cells)}{settled:>10}")
        makers = [f for f in rows if f["kind"] == "maker"]
        if makers:
            q = sum(f["qty"] for f in makers)
            crossed = sum(f["qty"] for f in makers if json.loads(f["meta"]).get("cross_filled"))
            waits = sorted(f["ts"] - f["order_ts"] for f in makers)
            print(f"{'':<20}maker fills: {crossed / q:.0%} of contracts on quotes filled by the "
                  f"crossed-book rule; median {waits[len(waits) // 2]:.1f}s from quote to fill")


if __name__ == "__main__":
    main()
