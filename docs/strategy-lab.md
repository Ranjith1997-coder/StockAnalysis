# Strategy lab

Independent research harness for screening option structures on the chain
snapshots written by `services/market_data/chain_recorder.py`. It is **not**
the paper-trading engine: it ignores SPAN, PINN and the live gates so that
strategy families can be compared on a level footing.

## What it simulates

- Families: iron condor, put spread, call spread.
- Short strikes are placed at a fraction of the ATM straddle; wings add a
  second straddle fraction. Only strikes with a two-sided quote at the entry
  snapshot are eligible, so every fill is executable at the touch.
- Entries at 09:45, 11:00 or 13:00; exit on target, stop or 15:15 square-off
  (square-off is configurable in code, not in the grid).
- Fills: sell at bid, buy at ask. Closing fills use the last quote at or before
  the snapshot. Statutory costs are the paper-trading model (STT, exchange,
  SEBI, stamp, GST, ₹20/order); one lot per trade.
- Optional trend conditioning, measured as spot versus the 09:15 open:
  - `with_trend`: put spreads only after an up move, call spreads only after a
    down move; condors only in a flat tape.
  - `fade`: the reverse for single-side spreads; condors only in a flat tape.
- Grid: 3 families x 4 short distances x 3 wing widths x 3 entries x 3 targets
  x 2 stops x 3 trend modes = 1,944 configurations per symbol/day.

## Data gates

A symbol/day is excluded when the captured expiry is older than the session
(the chain did not roll after expiry), when there are fewer than 500 snapshots,
or when the median ATM straddle / spot is outside 0.1%-10%. The first and third
gates reject the day after expiry when Sensibull still serves the expired
series; those sessions are unusable for new structures.

## Run

```bash
make strategy-lab ARGS="--dates 2026-11-25,2026-11-26,...,2026-12-11 \
  --split 2026-12-07 --out data/backtest_results/strategy_lab/run_20261214"
```

Outputs `trades.csv`, `summary.csv`, `per_symbol.csv` and `report.md` in the
output directory. In-sample is every date before `--split`; out-of-sample is
`>= split`.

## Limits

- One lot, no margin or capital budget, no portfolio-level limits.
- One entry per configuration per day; overlapping configurations are
  independent experiments, not a portfolio.
- 30-second snapshots and touch fills are approximations; target/stop timing
  is only as precise as the snapshot grid.
- The grid is a screen, not a discovery proof. With 5-10 sessions, exact cells
  are noise; look for parameter regions and day-level consistency.
