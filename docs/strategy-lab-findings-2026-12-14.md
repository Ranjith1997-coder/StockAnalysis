# Strategy lab findings — 2026-12-14

Window: 2026-11-25 .. 2026-12-11 (11 sessions). In-sample: before 2026-12-07.
Out-of-sample: 2026-12-07 onward. One lot per trade, no gates, touch fills,
statutory costs. 24,528 completed grid trades across 29 usable symbol/days.

Excluded (captured expiry older than the session): SENSEX 2026-11-27,
NIFTY 2026-12-02, NIFTY 2026-12-09, SENSEX 2026-12-11.

## Headline

No unconditional premium-selling family had a positive average R. Iron
condors were the worst; the live week (2026-12-07..12-14, -Rs 2,423) is
consistent with that. A conditional BANKNIFTY mean-reversion rule is the only
region that survives parameter and day checks, and its sample is small.

| family | trades | avg R | win rate | net P&L (all configs) |
|---|---|---|---|---|
| put spread | 8,406 | -0.02 | 57% | -Rs 12.3L |
| call spread | 8,712 | -0.03 | 52% | -Rs 14.6L |
| iron condor | 7,410 | -0.05 | 44% | -Rs 20.7L |

Net P&L columns sum many overlapping configurations and are not a portfolio.

## Positive regions

Config-trades, so sample sizes are inflated by overlapping parameter cells.
Use them to find regions, not to size a position.

| region | trades | avg R | win rate | net P&L |
|---|---|---|---|---|
| BANKNIFTY call spread, fade up move | 360 | +0.087 | 78% | +Rs 3.34L |
| BANKNIFTY put spread, fade down move | 270 | +0.038 | 64% | +Rs 0.52L |
| NIFTY put spread, with up trend | 864 | +0.011 | 72% | +Rs 0.88L |
| NIFTY put spread, fade down move | 576 | +0.012 | 62% | +Rs 0.51L |
| SENSEX (all regions) | - | <= 0 | - | none |

The BANKNIFTY up-fade result is positive at 09:45, 11:00 and 13:00 entries and
at every target tested; short distance 1.0 straddle is the exception (-0.15R,
18 trades). Underlying check: after BANKNIFTY is up >=0.15% by 09:45, the
09:45-to-close move was negative on 4 of 5 sessions (mean -0.25%).

## Candidate: BANKNIFTY mean-reversion call spread

Rule (one lot, paper only):

- At 09:45, if BANKNIFTY spot >= day open x 1.0015:
- Sell the call at the nearest listed strike >= spot + 0.5 x ATM straddle.
- Buy the call 0.25 x straddle further out (nearest liquid strike).
- Target: close at 35% of the entry credit remaining (65% captured).
- Stop: close if the debit reaches 2x the entry credit (loss >= 1x credit).
- Time exit: 14:00 preferred; 15:15 is similar.
- Skip the day if either leg lacks a two-sided quote.

Observed (09:45 entry, exit 14:00):

| date | move at 09:45 | P&L | R | exit |
|---|---|---|---|---|
| 2026-11-25 | +0.45% | +Rs 3,110 | +0.25 | target |
| 2026-11-27 | +0.83% | +Rs 3,579 | +0.38 | target |
| 2026-12-08 | +0.58% | +Rs 1,963 | +0.17 | time |
| 2026-12-09 | +0.50% | +Rs 3,631 | +0.31 | target |
| 2026-12-11 | +0.22% | -Rs 2,234 | -0.19 | time |

Totals: 5 trades, 4 wins, +Rs 10,049, average +0.183R, profit factor 4.5,
worst trade -Rs 2,234, average max loss Rs 11,324/lot, average credit
Rs 156.5/unit (Rs 5,478/lot, ~31% of width). In-sample 2/2 +Rs 6,689;
out-of-sample 2/3 +Rs 3,360.

Sensitivity:

- Exit 15:15 instead of 14:00: +Rs 9,089, 4/5 wins.
- Trigger 0.10% instead of 0.15%: 6 trades, +Rs 9,422, 5/6 wins.
- Trigger 0.30%: 4 trades, +Rs 11,653, 4/4 wins. This threshold excludes the
  only losing day (12-11, +0.22%) and is therefore not evidence; do not tune
  the threshold to the sample.
- Entry time: 09:30 +Rs 8,487 (5/6), 10:00 +Rs 7,696 (4/5), 10:30 +Rs 10,130
  (4/4), 11:00 +Rs 2,958 (3/3). The window is positive; the trigger sets
  differ by entry time, so these are not independent confirmations.
- Stop 0.5x credit: only +Rs 3,243 (it stops out the 11-25 winner). Keep the
  stop at 1x credit or wider; the 12-11 loss was a time exit, not a stop.

The tail is a trend day that keeps rallying after an early up move. The
structure caps the loss, but 12-11-type days are the reason not to lever this
before forward validation.

## NIFTY complement (fragile)

NIFTY put spread, with up trend, 09:45, short 0.5 x straddle, wing 0.5,
target 65%, stop 1x, exit 15:15: 5 trades, 4 wins, +Rs 1,524, average +0.057R.
Excluding 12-11 it is -Rs 676; the edge is one strong trend day. Treat as an
observation, not a strategy.

SENSEX produced no positive region; no SENSEX trade is recommended.

## Recommendation

1. Do not scale the current iron-condor programme on this evidence; its
   negative lab expectancy matches the live losses.
2. Paper-trade the BANKNIFTY rule for at least 4-6 weeks, one lot, with the
   max-loss cap, alongside the existing engine. Record every skip and fill.
3. Re-run the lab when 20+ clean sessions exist, and only promote a rule after
   it is positive out-of-sample at a threshold chosen before the run.
4. Avoid naked or ratio structures and avoid increasing lots to manufacture
   returns; the observed edge is ~0.18R per trade, not a high-return regime.

## Loop

The lab is repeatable with `make strategy-lab ARGS="..."`; see
`docs/strategy-lab.md`. Next iterations: recorded-gate replay (Task C),
PINN-disabled replay for the suppression verdict, debit-spread families,
gap/VIX regime filters, and forward paper tracking of the BANKNIFTY rule.

## Parity note (2026-12-16)

`tools/shadow/s_a_runner.py` replayed the frozen S-A config through the
lab code and matched `run_20261214c/trades.csv` exactly: 5 trades,
+₹9,088.5 net (11-25, 11-27, 12-08, 12-09, 12-11). The earlier "+₹10,049"
figure in this note was not reproducible from the saved run; the verified
figure is ₹9,088.5. Promotion evidence uses forward rows only.
