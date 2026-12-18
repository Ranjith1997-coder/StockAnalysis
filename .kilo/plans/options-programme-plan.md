# Index-options programme plan (living document)

Status: **Phase 0 implemented, G0 session pending** · Owner: Ranjith · Last updated: 2026-12-16

This is the working plan for evolving the index-options side of StockAnalysis
from a heuristic signal generator into a measured, risk-controlled decision
engine. Update the **Status** and **Progress log** as work lands. Task-level
implementation specs live in
[`options-indicators-roadmap.md`](./options-indicators-roadmap.md); this file
is the sequencing, gates and decisions.

Legend: ⬜ not started · 🟨 in progress · ✅ done · ⏸ blocked · ❌ dropped

---

## Guiding principles

1. **Measure before adding.** No strategy ships before M2 can show its
   out-of-sample hit rate, expectancy and drawdown.
2. **Paper only** until 8–12 weeks of paper results match the backtest.
3. **One task per PR**, tests included; full suite green before deploy.
4. **Thresholds are named constants**, tuned only on walk-forward
   out-of-sample data — never inline magic numbers.
5. **No paid data** until M1 shows a concrete gap that it would close.
6. **Order book and tick data have a hard ceiling** at retail latency:
   confirmation and execution only, never market making.

---

## Milestone 0 — Ship what is done (0.5 d) 🟨

**Status (2026-11-22):** 0.1 ✅ pushed; CI created and green (it caught two real
logger-format bugs, now guarded by `tests/test_logging_format.py`, and pinned
ruff for CI/local parity). 0.2 ✅ deployed `7ec9294` — all 11 services active,
heartbeats healthy. 0.3 ⬜ Monday session verification.

| # | Item | Output | Acceptance |
|---|---|---|---|
| 0.1 | Push fix commits `b55e04b` `988b379` `a5362c1` `5b93edf` + plans | master synced | full suite green |
| 0.2 | `make deploy`; restart market-data, analysis-engine, paper-trading | services on new commit | all 12 services active |
| 0.3 | Observe one trading session | session log review | composite cards render; paper fills use bid/ask; charges correct; daily counters reset 09:15 |

Blocking decision: deploy now or hold for diff review?

---

## Milestone 1 — Foundations (≈4 d) ⬜

| ID | Item | Files | Output | Acceptance | Effort |
|---|---|---|---|---|---|
| I6 | Option math: expected move (1d / to expiry), P(ITM)≈\|Δ\|, P(touch), POP, DTE annualisation | `lib/fno/option_math.py` (new) | pure functions | 10+ unit cases vs BS | 1 d |
| I15 | Liquidity filter: spread %, OI floor, tradable strikes | `lib/fno/option_math.py` | `is_tradable(leg)` | thin/crossed quote tests | 0.5 d |
| I1 | True IV Rank (252 d) + VIX regime (LOW/NORMAL/HIGH/PANIC/RISING) | `IVAnalyser.py`, `options_agg` | `IV_RANK_TRUE`, `VIX_REGIME` | synthetic IV history tests | 1 d |
| I10 | Market regime: ADX, efficiency ratio, ATR%, VWAP + GEX + VIX → TREND/RANGE/MIXED | `RegimeAnalyser.py` (new) | `MARKET_REGIME` | trend/range fixtures | 1 d |
| I14 | Event calendar (RBI, Budget, FOMC, CPI, expiry, rebalance) | `common/event_calendar.py`, `configs/events.json` | `EVENT_RISK` | date-window tests | 0.5 d |

**Gate M1:** review emitted regime values on one live session.

---

## Milestone 2 — Measurement (≈5 d) 🟨 · **capture implemented**

**Status (2026-11-24):** capture deployed and recording; **options backtester
and signal-outcome logger implemented** (`tools/options_backtest/`, see
`docs/options-backtest.md`). Live-vs-replay validation: an E2E-recorded day
replays to the same exit reason and P&L within ₹1 (exact in the demo:
STOP_LOSS −₹2,839). Once a real trading day is captured, the hit-rate gate can
be produced. Remaining in M2: GIFT Nifty subscription, live trade/analysis
export, EOD summary.

| ID | Item | Output | Acceptance | Effort |
|---|---|---|---|---|
| M1 | Intraday chain recorder, 60 s snapshots → parquet | `data/options_history/{SYM}/{date}.parquet` | 375 snapshots/day/index, <50 MB, restart-safe | 1.5 d |
| O0 | Publish + record futures L5 depth | `data/options_history/depth/...` | depth rows present, no CPU regression | 1 d |
| M2 | Options backtester + signal outcome logger (same cost model as paper) | `tools/options_backtest/` | ✅ live-vs-replay equality + CLI report (`make backtest`) | done |

**Gate M2:** report of current-signal hit rates before any strategy work.

---

## Milestone 3 — Volatility, skew, flow (≈4 d) 🟨 · **I1, I3, I6 done**

**Done (2026-11-24):** `docs/options-indicators-block2.md` — IV_CONTEXT
(local IV percentile + VIX regime + IV−VIX), TERM_STRUCTURE (two-expiry slope,
contango/backwardation, event week), EXPECTED_MOVE and POP_LADDER with
expected-move band and POP-based suggestions; capture columns for replay; POP
gate off by default. Found and fixed: the worker never loaded `data:options_agg`.

| ID | Item | Output | Effort |
|---|---|---|---|
| I2 | VRP: ATM IV − realised vol (Garman–Klass 20 d; close-to-close 10/20 d) | `VRP` | 1 d |
| I3 | Term structure (nearest 3 expiries) → CONTANGO/BACKWARDATION/FLAT | `IV_TERM_STRUCTURE` | 0.5 d |
| I4 | 25Δ risk reversal + butterfly, 20-day z-score | `SKEW_25D` | 1 d |
| I5 | Per-strike OI build-up + fresh writing strikes (needs `open_ltp`) | `OPTION_OI_BUILDUP` | 1 d |
| I9 | Straddle scorecard (opening vs current, realised move, day type) | `STRADDLE_SCORECARD` | 0.5 d |
| I7 | Volume + turnover PCR vs OI-PCR divergence | `PCR_FLOW` | 0.5 d |

**Gate M3:** each indicator must show out-of-sample edge in M2 or stay
context-only.

---

## Milestone 4 — Strategy v1 + portfolio risk (≈4 d) ⬜

| ID | Item | Detail | Acceptance |
|---|---|---|---|
| S1 | Delta iron condor | RANGE + IVR>50 + VRP>0 + VIX not rising + no high event + liquid. Short ±16Δ, long ±5Δ. Exit 50 % credit / short Δ>30 / max-loss stop / DTE≤1 | backtest 2 y + paper |
| R1 | Portfolio risk rules | net delta & vega limits; 1 % risk/trade; ≤6 % total open max loss; no opposing structures per index | rejection-path tests |
| S9 | Trend-day stand-down | block new short vol in TREND or move/straddle>1.0; tighten open stops | entry-block tests |

**Gate:** 4–6 weeks paper before evaluation.

---

## Milestone 5 — Strategy v2 (≈6 d) ⬜

| ID | Strategy | Key gate |
|---|---|---|
| S3 | Directional debit spreads | TREND + ORB/buildup + OI bias |
| S2 | Expected-move strangle with rolling | RANGE + IVR>50 |
| S5 | Expiry-day iron fly | DTE 0 + positive GEX + near pin |
| S4 | Calendar spread | backwardation ≥2 pts or event |
| S6/S7 | Event long straddle / post-event short vol | event + IVR |
| S8 | Jade lizard / broken-wing fly | PUT_RICH skew + mild bullish |

One at a time: backtest → paper → review.

---

## Milestone 6 — Order book & execution (≈7 d) ⏸ decision

| ID | Item | Detail | Acceptance |
|---|---|---|---|
| O1 | Book imbalance + microprice (futures) | EMA-smoothed, emit on sustained \|OBI\|>0.3 | measured lift in M2 |
| O2 | Order-flow imbalance (Cont–Kukanov–Stoikov) | OFI 1 m/5 m, z-scored | predicts 5-min return on recorded data |
| O3 | Options aggressor classification | Lee–Ready; premium bought/sold per strike | separates writing from covering |
| O4 | Depth walls + liquidity vacuums | alerts only | no auto-trading |
| O5 | Execution engine | walk-the-book fills, mid→touch limits, freeze slicing, liquid leg last | paper fills within X bps |

Blocking decision: now or after Strategy v1 is validated?

---

## Milestone 7 — Institutional analytics (≈12 d) ⬜

Recommended first: **X1 SSVI surface**, **X4 HAR-RV/GARCH forecast**,
**X6 Greeks P&L attribution**, **X8 meta-labelling filter**.
Then X2 vanna/charm, X5 stress/CVaR, X9 Kelly sizing, X7 seasonality,
X11 FII positioning, X13 data-quality kill switch.
Needs new data: X3 dispersion (index weights), X10 gap model (GIFT Nifty),
X12 news.

---

## Milestone 8 — Live execution (optional) ❌ until paper validates

Defined-risk only, manual confirmation, hard kill switch that flattens,
fill reconciliation, separate audit log. Requires broker access, capital
and explicit risk limits from the owner.

---

## Cross-cutting delivery rules

- One task per PR; task spec from `options-indicators-roadmap.md`.
- Synthetic-fixture unit tests; full suite green (currently 1894).
- New Redis keys documented in the task and README.
- Deploy after tests only; paper-only.
- Backtest before any strategy affects sizing.

---

## Open decisions

| # | Decision | Options | Recommendation | Status |
|---|---|---|---|---|
| D1 | Deploy Milestone 0 now? | yes / review diffs first | Push, let CI run, then deploy today (Sunday, market closed) and verify Monday | ✅ deployed 2026-11-22; Monday session verification pending (M0.3) |
| D2 | Paper capital & risk defaults | ₹10 L, 1 %/trade, 6 % open max loss | ₹10 L; 1 % risk/trade by **max loss**; 5 % total open max loss; max 6 positions, max 2 per index | ⬜ |
| D3 | Index priority | NIFTY+BANKNIFTY → SENSEX | Agree; add SENSEX after a BSE Bhavcopy fetcher exists | ⬜ |
| D4 | Order-book work timing | now / after Strategy v1 | Record depth early (O0 in M2); build O1–O5 only after S1 is validated | ⬜ |
| D5 | Buy expired-contract intraday history? | no (build own) / yes (vendor) | No — accumulate via M1; revisit after ~3 months of data | ⬜ |
| D6 | GIFT Nifty source | broker/vendor / free | **Kite NSEIX "GIFT NIFTY" index tick — `instrument_token` 1140, verified in the public instrument dump** (exchange `NSEIX`, type `EQ`, segment `INDICES`). Free with the existing broker connection: resolve the token from `instruments()` at startup, subscribe on the index feed, publish `data:tick:GIFTNIFTY` | ⬜ |
| D7 | Live execution target | paper-only / within 3 months | Paper-only for ≥3 months; revisit after Milestone 5 + 8–12 weeks paper | ⬜ |

Cross-cutting: fix the server's power reliability (battery/UPS) **before** any
live execution — the box currently has no runtime protection.

---

## Risks

| Risk | Mitigation |
|---|---|
| Current thresholds unvalidated | M2 tunes out-of-sample; constants only |
| Overfitting to 2026 | walk-forward; report OOS only |
| Expiry-day / survivorship bias | full Bhavcopy incl. expired series |
| Order-book expectations too high | 5-level retail snapshots: confirmation only |
| Data quality (stale/locked/crossed) | X13 kill switch; M1 raw audit trail |
| Scope creep | milestone gates |
| Paper ≠ live | O5 fill model; min size before scaling |

---

## Progress log

- 2026-12-18 (late) — **D4 delta-hedged straddle barometer**: `tools/research/dh_barometer.py`.
  154 NIFTY 14→7 DTE weekly short-straddle weeks, daily synthetic-forward delta hedge,
  no costs: mean P&L 2024 −3.9, 2025 +13.2, 2026 **−19.3** index pts. Spearman IC
  ln(MFIV14/MA14_RV)→return: all 0.016 (p .85), 2025 0.037, 2026 0.027 -> **FAILS**
  threshold IC≥0.12; confirms the 2026 break even delta-hedged and that raw VRP level
  does not time weekly returns. Report `docs/research/2026-12-18-dh-barometer.md`.
  Point to ask critique: proceed to H-005 (skew/trend/event-driven composite) or apply
  global stop rule to EOD VRP research?
- 2026-12-18 (late) — **MFIV D2/D3 diagnostics**: `tools/research/mfiv_diagnostics.py`.
  D2 variance points (vol²·10⁴): NIFTY 2026 skew premium (MFIV30−ATM30²) **+23.2**
  (threshold +18) lifting 2026 total VRP −50.7 → **−22.9** (55% toward zero; not
  below −30 fail line); 2025 total +30.0. BANKNIFTY 2026 skew +15.2, total −89.4
  (fails); SENSEX 2026 skew −7.1, total −67.9 (2024 SENSEX skew −117.6 looks
  unreliable/early data). D3 overnight variance share (sum rv_on/sum rv_total):
  NIFTY 0.289→0.457→**0.522** (2024/25/26), BANKNIFTY 0.272→0.377→0.469,
  SENSEX 0.338→0.464→0.542 — overnight jumps now >half of NIFTY/SENSEX variance
  (≥0.38 ✓, but ratio to 2025 is 1.14–1.24, below 1.35). Next: D4 DH-straddle
  barometer + H-004 sensitivity.
- 2026-12-18 (late) — **MFIV D1 fixed per critique**: major-step walk (100/500-pt),
  far-wing sync relaxation (contracts>=2, |close-settle|<=12%), Jiang-Tian tail
  completion, monthly-only CM30_VIX (min_front 3d), SENSEX >16d gates.
  **D1 NIFTY (n=676): r=0.989, median|diff|=0.21, RMS=0.52, bias −0.26, worst −2.12**
  (2024 −0.34 / 2025 −0.18 / 2026 −0.28) — passes r/median/bias; NIFTY CM30 coverage
  92.5%, SENSEX CM14 roll-day coverage 64.1% (target ≥90%) still to fix.
  2025-05-08 now MFIV 20.02 vs VIX 21.01. Next: SENSEX CM14 coverage.
- 2026-12-18 (late) — MFIV D1 iteration: found Tier-2/3 fallbacks were applied to
  2024-26 data (thin expiries invented low CM30 on stress days); restricted to
  pre-2021. D1 NIFTY improved r 0.939→0.964, median 0.83→0.60, bias −1.08→−0.76,
  worst −7.1→−6.1; 2025 r 0.976 bias −0.55, 2026 r 0.962 bias −1.14. Still short
  of targets; SENSEX CM30 coverage now 3% (needs expiry-bracketing analysis).
  Next: stress-day truncation / CLOSE-vs-mid; may ask critic for MFIV under CLOSE.
- 2026-12-18 (late) — **MFIV engine + D1 diagnostic**: `tools/research/mfiv.py`
  (Tier 1–3 gates, parity forward w/ future cross-check, K0 strip, CM7/14/30)
  built; 731 days MFIV history saved (`derived/eod_mfiv_history.parquet`;
  cm30 coverage NIFTY 99.7%, BANKNIFTY 78%, SENSEX 11.7% — SENSEX needs study).
  **D1 NIFTY vs India VIX (n=729): r=0.939, median|diff|=0.83 vol pts, RMS 1.49,
  bias −1.08 pts → FAILS the pre-set tolerance (r≥0.975, ≤0.60, −0.15..−0.45).**
  Likely causes: volume/OI wing truncation (tail puts cut early), two-dead-stop
  rule, CLOSE vs VIX mid, CM30 bracketing/min-front. Diagnose before H-005.
- 2026-12-18 (night) — **Critique follow-up round 2**: BSE SENSEX UDIFF ingestion
  (`options_bse`, plain `.CSV` URL + headers; 2024-07-08..2026-12-18 backfill in
  progress; 2025-08-27 parse warning to refetch) and **SENSEX daily OHLC** from
  `^BSESN` merged into `indices` (611 days; corr 1.000, median abs diff 0.0 vs
  bhavcopy underlying). Participant OI 2019-2026 complete (1,965 days). Legacy NSE
  2019-2023 complete (1,230 more days). Next: STT PDF/charges schedule, legacy lot
  ladder, MFIV + D1-D4 diagnostics.
- 2026-12-18 (late) — **Critique follow-up round 1**: legacy NSE bhavcopy URL fixed
  (`foDDMMMYYYYbhav.csv.zip`; OPTION_TYP column) and validated on 2019/2021 files —
  **2019–2023 backfill running** (~284/1260 legacy days at time of writing; warehouse
  now 1015 days). Added date isolation to `load_dataset` and study CLIs after the
  partial legacy data polluted a rerun (reports restored; panels pinned to 2024-01-01+).
  Fixed Diebold–Mariano HAC lag (h−1=20) + Harvey–Leybourne–Newbold factor; H-002
  DM p-values now 0.45/0.59 (was 0.23/0.40) — conclusions unchanged. Next: MFIV strip,
  participant OI, BSE SENSEX, H-005/H-006 weekly horizon; sensitivity with 0.15% STT
  pending circular verification.
- 2026-12-18 (night) — **H-004 forward shadow ledger** (`tools/research/h004_shadow.py`):
  refactored `sh2_structure` into `select_entry`/`close_entry` (backtest parity verified:
  SH2 5 trades +₹3,134, ALL 7 −₹8,023); shadow computes signals from live-style HAR-X + IV
  (no forward target needed, so the latest EOD dates count), watermark 2026-11-18,
  non-overlap ≥21 sessions, 21-session exits. `research-shadow.service` now runs S-A runner
  and H-004 shadow at 17:15. No signals 11-19..12-18 (VRP_t negative) — ledger empty, rule
  standing aside as intended. 20 research tests.
- 2026-12-18 (night) — **H-004 structure validation of NIFTY SH2**: `tools/research/sh2_structure.py`
  (non-overlapping iron condor ±1σ/±1.25σ, nearest 30–45d expiry, 0.5% slippage per leg/side
  + statutory costs, 1R sizing, 21-session exit) + report `docs/research/2026-12-18-sh2-structure-test.md`.
  First run with ±1.5σ wings produced 0 fundable trades (max loss ~₹20.6k/lot > 1.25R) — amended to
  ±1.25σ before P&L. Result: SH2 5 trades (2025: 2, 2026: 3), 80% win, mean +₹3,134 / +0.31R,
  pooled 90% CI [+₹913, +₹4,974]; 2026 CI includes 0; baseline ALL 7 trades −₹8,023 / −0.80R.
  Not promotable (n too small): rule frozen for a forward EOD shadow ledger (≥30 trades).
  H-005 draft: SVI skew (RR25/BF25) and event-variance features from EOD multi-expiry chains.
- 2026-12-18 (night) — **H-003 two-sided regime gates (rejected / one candidate)**: script
  `tools/research/vrp_regime.py`, report `docs/research/2026-12-18-vrp-validation-v3.md`.
  BANKNIFTY: all short gates negative in 2026 (-3.3 to -6.0 pt); long gates inconsistent.
  NIFTY: SH2 (`vrp_z>0` & 20-day return ≥ 0) +4.29 pt 2025 (n=29) and +2.37 pt 2026 (n=39),
  91% hit, overall +3.19 pt (n=68); SH1 similar. Overlapping windows, small n, one index —
  not tradable yet. H-004 draft: non-overlap monthly cohorts, block bootstrap, costs and
  defined-risk structure test for NIFTY SH2.
- 2026-12-18 (late) — **H-002 built and rejected**: OHLC Garman-Klass + overnight variance,
  log-HAR and HAR-X (implied variance regressor) walk-forward forecasts; regime gates
  (iv_pct<0.8, CM60>CM30 contango, combinations). Caught and fixed a methodology bug:
  GK intraday-only excludes overnight jumps (first version showed spurious +2–5 pt edge);
  with overnight included: HAR-log QLIKE 0.295/0.293 vs MA21 0.380/0.310 (DM p 0.23/0.79),
  IC 0.21/0.04, z>0 gate 2025 +3.86/+1.38 pt → 2026 −0.18/−4.18 pt. No gate was positive in
  2026 on both indices. Report `docs/research/2026-12-18-vrp-validation-v2.md`; registry
  updated (H-002 killed, H-003 draft: two-sided vol regime using VIX pct, rv5/rv21, 20d return).
- 2026-12-18 (night) — **Research H-001 built and rejected**: `tools/research/eod_iv.py`
  (parity forward, Black-76 ATM IV, CM 7/14/30/60; 731 days → medians NIFTY 13.54 /
  BANKNIFTY 15.47), `vol_forecast.py` (HAR-RV walk-forward, QLIKE/DM), `vrp_study.py`
  (VRP_t = CM30 IV − HAR-21 forecast vs ex-post seller edge). Result: HAR not better than
  MA21; VRP→ex-post IC 0.16/0.03; z>0 gate ex-post +0.50/−2.65 pt vs z<=0 +1.20/+0.51
  (inverted for BANKNIFTY). 2025 seller edge +2.3/+2.5 pt, 2026 −0.5/−2.6 pt. No monotone
  quintiles. Registered in `research/registry.yaml`; report `docs/research/2026-12-18-vrp-validation.md`.
  Next (H-002 draft): range-based/log-RV HAR-X with IV, then regime-conditioned VRP gate.
- 2026-12-18 (late) — **F&O stock universe refresh fixed**:
  `scripts/stock_derivative_list.py` now derives the option-supported stock
  universe directly from the live Zerodha instruments dump (NFO/BFO option
  underlyings with an NSE equity token), resolves `data/final_derivatives_list.json`
  from the repo root (previously read/wrote the cwd — `make update-derivatives`
  could not refresh the file services use), requires a real equity token and
  preserves other lists with an atomic write. Live refresh: 211 → 218 stocks
  (+15 added, −8 no longer option-supported). 6 new tests; make test-layers 2900.
  Index-option trading/research was never affected (uses LIVE_OPTIONS_INDICES).
- 2026-12-18 (evening) — **DAT-5 EOD warehouse v1**: `tools/eod_warehouse`
  (`parsers.py` UDIFF + legacy F&O bhavcopy and NSE ind_close incl. India VIX;
  `sources.py` archive URLs/downloaders; `store.py` Parquet per day + manifest;
  `backfill.py` idempotent weekday backfill CLI `python -m tools.eod_warehouse`).
  Live smoke 2026-12-14..17: 24,104 index-option rows (NIFTY, BANKNIFTY,
  FINNIFTY, MIDCPNIFTY, NIFTYNXT50) + 24 index rows (incl. INDIAVIX); full
  backfill 2024-01-01..2026-12-17 started locally (`data/eod_warehouse/`).
  UDIFF archive reachable from 2024-01; pre-2024 legacy paths 404 in this
  environment (retry alternate source later). Next: BSE/SENSEX derivatives
  bhavcopy and participant-wise OI sources (DAT-5b); then run on server/sync.
- 2026-12-18 (during session) — Pre-deploy validation + Phase 1 start.
  **Replay 12-17 recorded signals with the recalibrated policy**: 3 entries
  (NIFTY +₹368, BANKNIFTY −₹361, SENSEX +₹37; live was 5 entries / −₹224) and
  zero `stale_quote`/`insufficient_depth` blocks (was 2 entries with 57
  insufficient_depth before) — the gates now accept the same morning trades
  that live took. **Archive drill on the real 12-17 capture**: 776 files,
  445,744 rows, 14.4 MB `.tar.xz`, SHA-256 verified, source removed, restore
  byte-identical (G0 item 7 exercised). **DAT-1**: `scripts/refdata_snapshot.py`
  saves the F&O instruments dump (48,461 rows for 2026-12-18) with per-expiry
  lot sizes; `data/refdata/` git-ignored. **WS3 probe**: `scripts/ws3_probe.py`
  opens a bare third KiteTicker (no subscriptions) — to be run after close;
  tests cover accepted/refused paths. DAT-5 EOD warehouse is the next task.
- 2026-12-18 — **Watchdog enforce acted live** (two WS2 stalls 10:14/10:15,
  reconnects at 10:14:38 and 10:16:09, recovered in 15 s each) and the
  in-session instrument-refresh fix held (only a pre-open refresh at 09:03).
  First quote-gate calibration pass: `stale_quote` rejected resting wing books
  that had not ticked for 129–1330 s (BANKNIFTY 65200CE, SENSEX 81500PE) and
  `insufficient_depth` rejected every BANKNIFTY/SENSEX retry (top size 30 <
  order qty 60; top 20 < 80). Fixes: entry freshness is now socket liveness
  (`socket_feed_healthy`) + 120 s per-leg sanity; R-sized orders are capped to
  displayed top-of-book depth (`depth_capped`, reject only < 1 lot);
  fallback lots corrected to live values (NIFTY 65, BANKNIFTY 30, SENSEX 20/25
  per expiry); replaced sockets are retired so late callbacks cannot reset the
  new socket's state (WS2 reconnect race); `depth_capped` recorded on
  decisions/ledger.
- 2026-12-17 — **Overview header simplified + live after-hours world/commodity quotes**:
  removed Market Pulse scrubber (cycle dropdown, ◀▶, Live, date); header
  shows LIVE · updated / Market closed · final snapshot; `lib/market_hours.py`
  venue sessions (India, NYSE/NASDAQ, LSE, XETRA, Euronext, TSE, HKEX, SSE,
  KRX, COMEX/NYMEX 24x5 with break, FX 24x5); data-gateway fetches light
  world+commodity+FX quotes every 5 min outside Indian hours into ephemeral
  Redis `data:live_quotes` (TTL 20 min, no DB/files) and each cycle;
  `GET /api/v1/market/live-global` (15 s cache, direct yfinance fallback,
  stale pulse fallback) adds open/closed + local time per venue; Overview
  World & Commodities card now polls it every 30 s with Open/Closed pills;
  EOD pulse snapshot guarded against duplicate c0 on restart. Tests:
  `test_market_hours_live.py` (6).
- 2026-12-17 — **Overview Market Pulse implemented (O1–O3)**:
  `lib/pulse.py` (data/pulse.db snapshots + data:pulse:latest + pulse:new);
  orchestrator `_build_pulse_snapshot` records every intraday 5-min cycle
  (indices with expiry/dte/dq, top/bottom 5 with ltp/chg, breadth,
  commodities, global by region, paper) and EOD; the 4 routine 5-min alerts
  are no longer sent; APIs `/api/v1/pulse/latest|day|snapshots/{id}` +
  `pulse_meta` in overview; Overview page rebuilt around Market Pulse (hero
  scrubber Live/◀▶/cycle select/date, merged index tiles with sparklines+DQ,
  breadth bar, Top 5 / Bottom 5 with rank-change & mover drawer, World+FX &
  Commodities card, compact services pills), Latest decisions and Data & Ops
  cards removed from Overview. Tests `test_pulse.py` (2).
- 2026-12-17 — **Alert-text cleanup (phase 1 + safe phase-2 wins)**:
  removed dead `common.scoring.format_score_message` (+ tests); extracted
  `lib/notification/text.py` (`sanitize_html`, `html_to_discord`) and replaced
  duplicates in `Notification.py` and `notification-service`; orchestrator
  `_send_trend_notification` now tags alert kind/priority and passes structured
  `meta` (score/heuristic setup/direction) so dashboard chips no longer rely
  on body parsing; post-market summary alerts link to Day Info (`page:"daily"`
  allowed in link parser + UI navigation); cleaned unused scoring imports in
  `Analyser.py`. Heavier HTML card/report builders (`generate_analysis_message`,
  orchestrator report emoji tables, `post_market_analysis/summary.py`,
  paper formatters) intentionally kept as dashboard body source; replacing
  them with compact plain summaries is the next optional cleanup.
- 2026-12-17 — **Alerting + Day Info revamp (R1–R4) implemented**:
  (R1) alerts: new `session` kind (never Telegram), structured meta
  (score/setup/direction; DB migration), grouped/stock/activity/session
  queries + APIs; orchestrator "Intraday analysis started" / "EOD started" /
  "Post-market report ready" as session alerts; paper meta;
  (R2) Alerts tab revamp: Intraday|Positional toggle, By stock cards
  (sparkline, score delta, setup chips, drawer with score timeline chart,
  alerts, related trades), Timeline, Activity 15-min heatmap, session timeline
  strip, richer cards; (R3) `lib/daily_info.py` persists post-market outputs
  (FII/DII, participant OI, sectors, index returns) + options-at-close into
  `data/daily_info/{date}.json`, hook in EOD pipeline, `/api/v1/daily` APIs;
  (R4) Day Info tab: date-divided sections with FII/DII 5-day bars,
  participant OI table, sectors, index returns, options internals, raw data.
  Tests: `test_alerts_revamp.py` (5); React bundle rebuilt.
- 2026-12-17 — **UI-2 implemented**: `lib/config_store.py` (versioned weights
  docs, drafts, validation incl. reserved-zero keys/threshold ordering, shadow,
  activate/rollback, acks, YAML mirror); `common/scoring.py` applies active
  weights/thresholds with 5 s cache, evaluates shadow, stamps weights_version;
  analysis worker serializes breakdown/version/shadow and acks; paper decision
  traces stamp config_versions.weights; UI API `/api/v1/config/weights` +
  drafts/preview/activate/rollback/shadow/versions with audit; **Weights tab**
  (draft editor grouped by category, thresholds, preview report, shadow,
  activate with typed confirm + market-hours rule, versions/rollback, acks);
  Signals tab shows weights version, shadow score and score breakdown.
  Tests: `test_config_store.py` (5), `test_ui_weights_api.py` (1) + scoring
  suite; docs/config-store.md.
- 2026-12-17 — **UI-1 completed**: backend `GET /api/v1/market/{symbol}/intraday`
  (captured context series with IST tz), `GET /api/v1/signals/latest` (latest
  analysis:results per index+mode with score/priority/categories/setup
  criteria), ops state timers (systemd JSON); frontend: Market intraday
  spot/futures chart (TradingView Lightweight Charts), IV smile + OI profile
  (ECharts), Signals tab, Risk tab (exposure vs reference limits), Ops tab
  (timers, capture/archive/shadow/backup, services+versions). Bundle includes
  chart libs (1.6 MB JS / 521 KB gzip). Tests
  `test_ui_signals_market_ops.py` (6); make test-layers 2837 passed. Lab run
  artefacts synced to server for Research tab.
- 2026-12-17 — **AL-2 enabled on the server**: `ALERT_TELEGRAM_MODE=critical`
  in `.env` (all services restarted so producer fallback also honours it).
  Telegram now receives only system CRITICAL/HIGH + action_required alerts
  (paper exits only if the `telegram.paper_exits` toggle is on); intraday,
  positional, live-options and routine paper alerts are dashboard-only.
  Verified with a synthetic CRITICAL (forwarded + sent) and a routine intraday
  alert (stored, telegram_forward=false). `.env.template` + runbook updated.
- 2026-12-17 — **AL-1 alerts hub + dashboard inbox implemented** (`docs/alerts-design.md`):
  `lib/alerts.py` (HTML→text, classifier kind/priority, routing policy
  all|critical|off, SQLite `data/alerts.db` WAL with dedupe/dup_count,
  preferences, queries); `notification-service` persists every job, publishes
  `alerts:new`, and forwards to Telegram per `telegram_forward` (ALERT_TELEGRAM_MODE
  default `all` for validation; `critical` = only system CRITICAL/HIGH /
  action_required / optional paper exits); `Notification.py` adds `notify_alert`
  + structured kwargs and blocks routine direct-HTTP fallback when mode != all;
  watchdog, orchestrator crash/stale_data and paper entry/exit tagged; UI:
  `/api/v1/alerts` list/summary/read/read-all/ack, `/alerts/preferences`,
  `/alerts/test-escalation`, overview `alert_summary`; new Alerts tab (filters,
  date groups, read/ack, open deep links, Telegram status pill, dup badges,
  alert settings), top-bar bell badge + toast. Tests: `test_alerts.py` (11),
  `test_ui_alerts_api.py` (3), notification/observability pass.
- 2026-12-17 (evening) — **Offline replay review of PR6–PR8**. Fixed two
  replay gaps: `ReplayContext` now publishes `recv_ts` and, when captured,
  `bid_qty1/ask_qty1/last_trade_time`; `Backtester` used a hard-coded 75-lot
  for every symbol (SENSEX=20, BANKNIFTY=35 ignored → SENSEX
  `risk_unit_exceeded`, BANKNIFTY `insufficient_depth` in replay) — now
  `resolve_lot_sizes` falls back to conventions. 2026-12-08 with legacy
  flags: 3 entries, −₹5,967; with mid marks + R sizing (strict gate off,
  old capture has no top-size): same 3 entries, −₹5,777; strict gate on an
  old capture rejects everything `insufficient_depth` as expected (columns
  added 12-16). 2026-12-17 recorded-signal replay reproduces all 193 live
  signals and runs the new gates, but 2 entries vs 5 live — `insufficient_depth`
  57 from 30s snapshot top-size vs live tick-level size, which then cascades
  into cooldown/duplicate counts. Exact execution parity needs tick-level
  replay (DAT-4 raw tick log), not 30 s snapshots.
- 2026-12-17 — **G0 session 1 (SENSEX expiry)**: core green — NIFTY chain
  2026-12-22 fresh, keyed chains present, mid marks on every leg, R sizing live
  (NIFTY 2 lots 0.94R, BANKNIFTY 1 lot 0.27R, SENSEX 1 lot 0.36–0.38R),
  PINN shadow `would_veto=5`, `no_quote`/`stale_quote` gates fired, watchdog
  enforce, SENSEX rolled to 2026-12-24 at 15:36. 5 entries, 2W/3L,
  day −₹224.13 (cumulative −₹3,729.22). Issues found and fixed: (1) WS1
  reconnect 09:46 tried 630 tokens (>500) because PR2 registered next futures
  for all F&O stocks → indices only, `5c7077e`, WS1 427 post-deploy, smoke
  `ws1_subs` added; (2) tick processor restarts 09:17/09:47 followed WS
  closes and the watchdog recovered in 15 s; (3) `stale_options_agg` bursts
  (09:40, 10:31, 10:47) traced to the contract roller refreshing the
  130k-row instrument dump inside market-data every 15 min, stalling the GIL
  10–16 s → refresh only pre-open/post-close, DTE cached per day;
  (4) SENSEX ICs collected ₹127–137 credit against ₹3.7k max loss (0.035R;
  both "wins" net losers) → evidence for the Phase 4 EV gate / credit-width
  floor; (5) ledger schema migrated (risk/mark/settlement fields, entry_spot,
  leg `current_source`); WS capacity design written:
  [`docs/ws-capacity-design.md`](../../docs/ws-capacity-design.md) — two
  sockets at ~85 % of their 480 budget, a third WS is justified only for the
  next-expiry chain (term structure/calendars, Phase 2), gated on proving the
  enctoken allows three concurrent tickers (else D8 official API).
- 2026-12-17 — **UI one-shot bundle implemented (pending after-close deploy)**:
  (A) paper-trading `pause`/`resume` commands + `paper:entry_gate` check
  (`entries_paused` rejection with trace); UI `POST /api/v1/actions/entry-gate`,
  `/actions/close`, `/actions/flatten` with typed confirmations + CSRF + audit,
  top-bar pause/resume and Positions close/flatten controls; (B) Market page +
  `GET /api/v1/market/{symbol}/snapshot` (chain ladder from keyed hash with
  bid/ask/spread/age/OI+ΔOI/IV/greeks, snapshot metrics, 5 s refresh);
  (C) trade history table + CSV in Positions (`GET /api/v1/trades`);
  (D) Decisions filters (strategy, reason dropdown, clickable rejection chips,
  Today, 15 s auto-refresh); (E) Research page — S-A shadow ledger with
  forward-vs-insample split and gate progress (`/api/v1/research/shadow`),
  strategy-lab run list (`/api/v1/research/lab`). Backend tests
  `test_ui_actions_market.py` (5) + paper pause tests; React bundle rebuilt.
- 2026-12-17 — **Decision detail (DD-1 + DD-2) implemented** (`docs/decision-detail-design.md`):
  `services/paper_trading/trace.py` (stages/checks/observed-vs-threshold);
  `paper_decisions` gains `decision_id`, `detail_json`, `config_versions`;
  `EntrySignal` carries setup `criteria` (conditions_met/detail/triggers) from
  the analyser; gate/filters/PINN/builder record per-check trace with values
  (quote age/spread/depth, sizing R math, fills/costs, structure/expiry);
  entries and every rejection store a trace; UI `GET /api/v1/decisions/{date}/{id}`
  and Decisions table rows expand inline into the 8-stage criteria pipeline +
  context cards (signal, market, leg quotes, sizing math, PINN, execution),
  legacy rows show a pre-trace fallback. Backend: 7 new trace tests + API/read
  model tests; React bundle rebuilt (`services/ui/static`). Deploy (paper-trading
  + ui restart) after 15:30 IST.
- 2026-12-17 — UI-0 deployed on the server: `stockanalysis-ui` linked/enabled,
  bound to the Tailscale IP `100.92.21.31:8787` (no public exposure), login
  verified with live data (3 indices DQ OK; 3 open positions; rejections incl.
  new `no_quote`/`stale_options_agg`). UI service versioned like every other
  service via `services/common/version.py`: `service:registry:ui` and
  `/healthz` carry `version=1.0.0+<commit>`, `commit`, `dirty`. Fixed pip
  conflict on server: `typing_extensions` bumped 4.14.1 -> 4.16.0 (pydantic
  2.14 needs >=4.16). Core registry name fixed (`auth-service`, `orchestrator`).
  Trading services were not restarted mid-session (still running 7b0798e).
- 2026-12-16 — **UI-0 implemented**: new `services/ui` FastAPI backend (scrypt login +
  HMAC session/CSRF, login throttle; read models for overview/positions/trades/
  decisions/rejections/config/audit/ops/logs with token scrub + unit allowlist;
  SSE `/api/v1/stream`; validated paper-config PUT via `paper:config` +
  `paper:commands` with JSONL + Redis audit), React+TS+Vite+Tailwind frontend in
  `web/` built to `services/ui/static/` (Overview, Positions, Decisions, Config,
  Audit, Logs), `configs/stockanalysis-ui.service` (127.0.0.1:8787, MemoryMax
  300M), deploy RESTART_SERVICES + smoke `ui:healthz` check + pins in
  requirements.txt. Pending: server enablement (UI_PASSWORD_HASH /
  UI_SESSION_SECRET, `systemctl link`, `tailscale serve`). D20–D24 recommendations
  accepted (draft+preview+shadow+activation weights policy, React, Tailscale,
  UI-0 after G0, pause/flatten in UI-1).
- 2026-12-16 — Operator **UI design** written: [`docs/ui-design.md`](../../docs/ui-design.md).
  Verdict: design now, build in slices after G0 — UI-0 (ops/positions/decisions/
  paper config, 3–5 d), UI-1 (market ladder, signals, research), UI-2 (versioned
  config store + weights editor with preview/shadow/activate/audit; depends on
  `lib/config_store.py` and config-version stamping), UI-3 (Phase 2–5 panels).
  Stack: FastAPI + React SPA on Tailnet-only, new `stockanalysis-ui` unit.
  Weight editing deliberately gated (draft → preview → shadow → activate
  outside session, password re-entry, audit) because composite weights are a
  control arm until STR-7; open decisions D20–D24.
- 2026-12-16 — **Phase 0 (integrity) implemented and deployed** as `ada16e7..d1893e4`
  (+ PR11 smoke/docs). PR1 conventions/charges + dte/iv_units; PR2 expire-aware
  `InstrumentMaster` + next futures; PR3 expiry-keyed chains + builder/engine
  guards; PR4 `ContractRoller`; PR5 `lib/fno/quotes.py` + capture quote columns;
  PR6 mid marks, liquidation stops, 2-cycle confirmation, entry quote gates;
  PR7 R sizing (1R = 1% max loss, 1.25R flagged exception) + PINN shadow;
  PR8 official-close settlement + exercise STT; PR9 verified archive-before-delete
  + timers; PR10 backup script/timer, heartbeat, runbook, STR-0 shadow runner
  (parity: 5 trades, +₹9,088.5, exactly matches `run_20261214c`; the +₹10,049
  note was unreproducible and corrected); PR11 enforce in unit, retention
  alignment, decision-record fields, paper heartbeat, smoke `chain_expiry`
  check, docs. Ops: deployed 16:54 IST; timers `research-archive` (ran 17:00),
  `research-backup` (needs `BACKUP_TARGET`), `research-shadow` (17:15, seeded
  with 5 rows) enabled; watchdog `enforce`. Today's finding on the old build:
  NIFTY still on expired 2026-12-15 (capture unusable; lab auto-excludes
  `stale_expiry`). Smoke 30/30 off-hours. G0 gate awaits the first full
  session (NIFTY 2026-12-22 chain, new rejection reasons, SENSEX official-close
  settlement + STT, SENSEX pre-roll to 2026-12-24 at 15:36).
- 2026-12-15 — Full sequential code review and institutional-grade plan
  written: [`docs/institutional-roadmap.md`](../../docs/institutional-roadmap.md).
  21 findings, including P0s: no daily expiry roll in market-data (stale-expiry
  days), expiry-less `data:options_live` keys used for pricing and MTM, capture
  pruned after 180 days, LTP marks with no per-leg quote age. It replaces the
  sequencing of Milestones 3–8 with Phase 0 integrity → data platform →
  own pricing/surface (forward, Black-76 IV, business-time τ, SVI/SSVI) →
  forecasts (HAR-RV, VRP, trend-day probability, FHS distribution) → EV-based
  decision engine → Greek/scenario/ES risk → execution. It adds promotion
  gates (DSR/PBO, shadow, paper) and model governance. New owner decisions
  D8–D14 (D8: official Kite Connect API).
- 2026-12-15 — WS liveness watchdog implemented (not deployed): per-socket
  tick timestamps, pure policy (`lib/zerodha/ws_watchdog.py`), watchdog thread
  in market-data, `_ws_lock` + `force_reconnect_ws1/ws2/both`, processor
  restart cooldown, registry fields, smoke `ws_ticks` check. Default mode
  `observe`; flip `WS_WATCHDOG_MODE=enforce` after one clean session. Tests:
  17 policy, 7 manager, 6 integration, 4 smoke-check; full PR layer suite
  green. Found and fixed the shared-`on_ticks` masking bug and the premature
  `is_enctoken_updated` flag.
- 2026-12-14 — Week (Dec 7-11, complete captures) measured: 13 trades,
  4 wins (31%), **−₹3,967** — NIFTY IC −2,548 (6 trades), BANKNIFTY
  CREDIT_SPREAD −1,302 (3, zero wins), SENSEX IC −117 (4). Gate decisions:
  pinn_suppressed 270 (all BANKNIFTY; z range −0.16..+0.12), duplicate 275,
  insufficient_capital 103 (SENSEX 53, NIFTY 50), stale_agg 33. Live stall
  today: ticks frozen at ~10:22 while ws1/ws2 still report connected
  (tick_count static, last_equity_tick 30+ min); no WS liveness watchdog.
  Day marked contaminated. No code commits since Dec 4. Next: WS watchdog,
  then evaluate PINN suppression with the recorded-gate replay before any
  new indicator.
- 2026-12-04 — **Outage:** the box lost power at 10:24 and rebooted at
  11:40 (battery 0 %, "Not charging", no UPS; no clean-shutdown journal
  lines). 83-minute gap in capture/analysis/paper; `open_oi` reset on the
  11:41 restart, so the day is marked contaminated in the backtester. Redis
  RDB preserved the two open positions; all 11 units auto-started; smoke
  33/33 after boot. New decision capture worked as designed: 29 decisions
  with reasons/margins (duplicate 12, pinn_suppressed 9, stale_sensibull 3,
  stale_agg 2, outside window 1) and the first entry with a recorded
  margin_per_lot (₹34,328). Hardening: UPS + external heartbeat watchdog +
  scheduled backups are now demonstrably necessary.
- 2026-12-02 (evening) — Live-vs-replay gap, Step 1+2 done. Entry
  rejections are attributed (`entry_rejected` + `paper:rejections:<date>`),
  which found the PINN ITM bug (invalid skew-fade strikes; fixed with an OTM
  filter). Analysis results are now recorded
  (`data/analysis_history/{SYMBOL}/{DATE}/*.parquet`, 30-day retention) and
  the backtester replays them with `--signal-source recorded` (auto prefers
  recorded). Attribution is now exact; recompute remains the counterfactual
  mode. Next: validate on a full live day (2026-12-03), then Step 3
  (record raw Sensibull payloads) and Block 3's liquidity gate.
- 2026-11-30 (evening) — Backtester refuses contaminated days
  (`tools/options_backtest/data_quality.py`; 2026-11-30 listed) and reports
  capture completeness. Paper trading closes any open position with
  `max_loss <= 0` as INVALID_STRUCTURE (startup, after-hours and every MTM
  pass). `analysis:results` maxlen raised 500 -> 5000 so a day's counters are
  recoverable from Redis. Full suite 2,615; E2E 9 scenarios.
- 2026-11-30 — Full-data day. Automation ran unattended (Sun/Mon timers);
  Block 2 live (IV_CONTEXT, VIX_REGIME, TERM_STRUCTURE, EXPECTED_MOVE,
  POP_LADDER on all indices); futures captured (15,492 rows/symbol).
  **Incident:** paper sold a BANKNIFTY 66,800/66,600 put spread for a 754-pt
  credit (spot 64,039, max payoff 200) from stale LTP fills + a deep-ITM PINN
  strike; today's +₹15,962 was not real. Fixed: bid/ask fills, OTM guards,
  credit-vs-width guard, E2E oracle, plus a mode-aware intraday square-off
  (two positions had survived the close on the DTE gate). market-data was
  OOM-restarting every ~18 min at 400 MB; cap raised to 1 GB live (0 restarts
  since). Capture today is partial (10:57 onward) because of those restarts.
  Fixed-code replay of the captured window: 186 cycles, 3 condors, 0 wins,
  −₹3,955, no phantom; the day is excluded from measurement (contaminated).
- 2026-11-26 — Deployed `8974140` (Block 2, futures, stale-Sensibull gate,
  smoke fixes). Smoke 28/28. First real backtest on the captured day
  (2026-11-26, 3 indices): 228 analysis cycles, 123 signals, 2 entries,
  1 TARGET + 1 open, net +₹100, MFE +286 / MAE −935. Two replay bugs fixed
  on the way: older captures were rejected for missing Block-2 columns, and
  jittered capture timestamps skipped 95 % of analysis cycles (modulo
  scheduling → monotonic). Blocked: Sensibull OAuth now stops on Kite's
  JS-only consent page (form POST returns 405); needs one manual approval
  before data can refresh.

- 2026-11-24 — M3 Block 2: IV rank/VIX regime (I1), term structure (I3),
  expected move + POP ladder + strike suggestion (I6); capture stores
  `atm_iv_percentile/atm_iv_near/atm_iv_next/next_expiry/term_slope`;
  `PAPER_MIN_POP` gate shipped disabled. Fixed a production gap where the
  analysis worker never loaded `data:options_agg` (aggregate-based analysers
  saw nothing).

- 2026-11-24 — M2 backtester: `tools/options_backtest/` (loader, ReplayRedis,
  context rebuild, simulate, outcomes, CLI). Replays captured Parquet through
  `process_job` → `parse_analysis_result` → `build_position` →
  `evaluate_position`. `make backtest`. Tests: live-vs-replay equality,
  target/stop behaviour, CLI, loader errors. Also fixed: candle triple-pattern
  analysers crashed on 1–2 row price history (found by the replay).

| Date | Milestone | Note |
|---|---|---|
| 2026-11-22 | M0 | Plan created; tooling (skills/commands/CI/backups) added |
| 2026-11-22 | M0 | CI green after fixing 2 logger-format bugs; fixed options/paper/analysis/data layers deployed (`7ec9294`); 11/11 services active. PINN: only an accepted BANKNIFTY model (2026-10-01) is loaded; recent nightly runs reject both symbols (NIFTY 4.77 %, BANKNIFTY 5.38 % wings) |
| 2026-11-22 | — | **History rewritten** to purge 254 MB of runtime artefacts accidentally committed; `.git` 86 MB → 7.8 MB, zero data blobs remain. All commit SHAs before this entry changed. Backup: `/Users/rkumark/StockAnalysis-pre-filter-20261122_1659.bundle` |
| 2026-11-23 | — | Live-session findings (not deployed per request): WS2 exceeded the 500-instrument cap (542 subs) so strike re-centring was silently failing; VWAP analyser threw IndexError on 118 stocks; data-gateway heartbeat TTL (120 s) was shorter than its 310 s cycle so it vanished from /version. P0/P1/P2 fixed and tested (`1908`); applied at the next restart. Sensibull 5xx backoff deferred. PINN is dark on expiry days by design (tau=0) and has no NIFTY/SENSEX model. |
| 2026-11-22 | M0 | Versioning repaired: `dirty` ignores untracked data artefacts; `/version` covers all 11 services; deploy restarts every long-running service (auth included — it was wrongly treated as a oneshot); monolith heartbeat fixed (it used `time.time()` where `time` is `datetime.time`, so it had never been written) and now runs on a 60 s thread. All 11 report `1.0.0+c218df7`, clean |

---

## Related documents

- [`docs/institutional-roadmap.md`](../../docs/institutional-roadmap.md) — institutional-grade assessment, findings and phased plan (supersedes the M3–M8 sequencing above)
- [`docs/phase0-integrity-design.md`](../../docs/phase0-integrity-design.md) — Phase 0 complete design (contracts, task specs, PR plan, G0 gate, rollback)
- [`docs/ws-capacity-design.md`](../../docs/ws-capacity-design.md) — WS token budgets, 500 cap, third-socket design
- [`docs/ui-design.md`](../../docs/ui-design.md) — operator UI design (architecture, screens, config/weights model, API, UI-0..UI-3 slices)
- [`options-indicators-roadmap.md`](./options-indicators-roadmap.md) — task-level specs (I/M/O/S/X items)
- `docs/pinn-volatility-engine.md` — PINN model status and experiment log
- `docs/PAPER_TRADING_DESIGN.md` — paper trading design
- `docs/testing-strategy.md` — test layers, task specs (T0–T8), E2E market simulator
- `docs/options-data-capture.md` — intraday capture schemas and usage
