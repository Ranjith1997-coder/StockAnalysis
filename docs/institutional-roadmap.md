# Index options: institutional-grade assessment and plan

Status: **proposal for owner review** · Prepared 2026-12-15 from a full sequential
read of the code base · Scope: NIFTY, BANKNIFTY and SENSEX options on the existing
StockAnalysis platform (paper trading; live only after the gates in §13).

Relation to existing plans: the task specs in
[`options-indicators-roadmap.md`](../.kilo/plans/options-indicators-roadmap.md) stay
valid where they are not superseded (mapping in Appendix B). This document replaces
the **sequencing** of Milestones 3–8 in
[`options-programme-plan.md`](../.kilo/plans/options-programme-plan.md) and adds
the missing layers: pricing core, forecasting, decision engine, risk, validation
statistics and model governance.

Task IDs: `INT` integrity · `DAT` data · `VOL` pricing and surface · `FCT`
forecasting · `FEA` features and indicators · `STR` strategy and decision · `RSK`
risk · `EXE` execution · `OPS` infrastructure · `VAL` research validity · `GOV`
model governance. Effort: **S** ≤ 1 day, **M** 2–3 days, **L** 4–6 days (one
developer, agent-assisted). Owner decisions continue the existing numbering
(D8–D14, §15).

---

## 1. Executive summary

### 1.1 Verdict

The **platform layer is sound** for a one-operator system: the service split,
the Redis contracts, 30-second chain capture with futures L5 depth, recorded
signal replay, the contaminated-day registry, decision capture with rejection
reasons, bid/ask entry fills, structural guards, a statutory cost model, the
strategy lab, the WebSocket watchdog and 2,687 passing tests.

The **trading layer is not institutional**. Entries come from a vote over binary
heuristics with hand-set thresholds. They are priced off vendor IV and
last-traded prices, on the nearest expiry only, with calendar-day time. Risk is
controlled at account level (margin %, daily loss) rather than exposure level
(Greeks, scenarios). Every source of evidence gives the same result:

| Evidence | Result |
|---|---|
| Strategy lab, 11 sessions, 24,528 grid trades, 1,944 configs | unconditional put spreads −0.02R, call spreads −0.03R, iron condors −0.05R |
| Live paper, week 2026-12-07..11 | 13 trades, 4 wins, −₹3,967 (iron condors −₹2,548) |
| Only robust region found | BANKNIFTY up-move fade call spreads, +0.087R over 360 overlapping config-trades; frozen candidate rule 5 trades, +₹10,049 |
| PINN confirmation gate | 270 BANKNIFTY entries suppressed in one week on z between −0.16 and +0.12 (noise) |

### 1.2 Root causes

1. **Nothing in the entry path estimates expected value.** What pays an option
   seller is implied minus subsequently realised variance over the holding
   horizon, minus the tail. Today no model forecasts realised variance, prices
   the tail, or compares the two against the cost of the trade.
2. **Inconsistent inputs.** Vendor IV, LTP, an ATM strike nearest to spot and
   calendar-day τ add noise to every derived number: straddle, expected move,
   POP, GEX and the PINN z-score.
3. **Selection without statistics.** 1,944 configurations were tried on 11
   sessions, and thresholds were tuned on a few days. Nothing corrects for
   multiple testing, so the best-looking region is partly luck by construction.
4. **Risk is measured as margin, not as loss.** There are no Greek or scenario
   limits. NIFTY and SENSEX count as separate risks even though they are almost
   the same factor.
5. **Plumbing defects corrupt the measurement without any error.** Stale-expiry
   chains, option keys without an expiry, LTP-based marks and deletion of the
   only intraday history all distort results silently (§2).

### 1.3 The plan in one table

| Phase | Theme | Outcome | Calendar (indicative) |
|---|---|---|---|
| 0 | Integrity | Measurement and P&L can be trusted | weeks 1–2 |
| 1 | Data platform | Contract master, multi-expiry chains, quote quality, archive, 10-year EOD warehouse | weeks 2–6 |
| 2 | Pricing core | Own forward, IV, business-time clock, SVI/SSVI surface, smile-consistent Greeks | weeks 5–10 |
| 3 | Forecasts and features | Realised measures, HAR-RV, VRP, regime/trend-day probability, return distribution; validated feature set | weeks 8–14 |
| 4 | Decision engine | Expected-value structure selection, exit policies, shadow book | weeks 12–18 |
| 5 | Risk | Greek, scenario and ES limits, P&L attribution, kill switches | weeks 14–20 |
| 6 | Execution and live readiness | OMS, TCA, reconciliation, compliance, hosted infrastructure | only after paper evidence (≥ week 24) |
| — | Validation and governance | Research registry, DSR/PBO, promotion gates, model cards | continuous |

Calendar time is driven by **data accrual and forward tests**, not coding. Start
those first.

### 1.4 Start this week (long poles)

1. **INT-1..INT-4**: expiry roll, expiry-keyed chains, archive instead of
   prune, mid marks with quote quality. Without them every later number is
   suspect.
2. **DAT-5**: start the 10-year EOD backfill (NSE/BSE bhavcopy, India VIX,
   participant OI). It unlocks VRP, regime, skew-history and delta-hedged-P&L
   research without waiting months for intraday capture.
3. **STR-0**: run the frozen BANKNIFTY candidate rule as an end-of-day shadow
   on each new capture day (lab code, no live risk) so forward evidence starts
   accruing now.
4. **INT-10 / OPS-1..3**: deploy the watchdog (after 15:30 with your go-ahead),
   then UPS, off-box backups with a restore test, and an external heartbeat.
5. **D8**: decide on the official Kite Connect market-data and order API
   (§15). It removes the 480-instrument cap, enctoken scraping and the blocker
   for compliant live trading.

---

## 2. Code findings (fix before new research)

Severity: **P0** corrupts P&L or measurement · **P1** invalidates a model or gate
· **P2** robustness or hygiene.

| ID | Sev | Finding | Evidence | Fix |
|---|---|---|---|---|
| F1 | P0 | Option tokens are registered once at start-up for `expiry_dates[0]`; there is no daily roll, so after an expiry the chain stays on the dead contract until a restart. Lab window lost 4 of 33 symbol-days (SENSEX 11-27, NIFTY 12-02, NIFTY 12-09, SENSEX 12-11) | `services/market_data/main.py:174-178,526` | INT-1 |
| F2 | P0 | `data:options_live` keys have no expiry (`{strike}_{CE/PE}`). Entry pricing and MTM look up by strike only, `select_expiry` can choose a non-nearest expiry, and nothing compares `options_agg.expiry` with `position.expiry`, so legs can be priced from another contract | `paper_trading/strategy_builder.py:269-276`, `engine.py:71-79`, `models.py:148-167` | INT-2 |
| F3 | P0 | The only intraday options history is deleted after 180 days | `market_data/chain_recorder.py:46,166-171,437-456` | INT-3 |
| F4 | P0 | MTM marks use LTP while exits fill at touch, so stops and targets can fire on stale prints in illiquid wings. Entry checks freshness only at aggregate level, and `last_trade_time` is parsed but dropped | `engine.py:100-105`, `strategy_builder.py:357-373`, `zerodha_ticker.py:814-823`, `tick_store.py:209-265` | INT-4 |
| F5 | P1 | Three pricing conventions in one decision path: Sensibull's single IV per strike drives Greeks and gates; PINN inverts LTP with spot and r = 7 % while moneyness uses Sensibull's forward; `option_math` uses r = 6.5 % | `lib/fno/sensibull_adapter.py:92-118`, `volatility_engine/comparator.py:39,187-200`, `lib/fno/option_math.py:19` | VOL-1/2 |
| F6 | P1 | Time is calendar days/365 everywhere. `tau = max(dte,1)/365` holds τ at one full day for all of expiry day, so at 14:00 on expiry day the remaining σ√τ is overstated about 1.7–4× (trading-time vs calendar-hour clocks). `daily_expected_move` treats calendar DTE as trading days | `VolatilityContextAnalyser.py:221`, `option_math.py:23-32`, `comparator.py:96-100` | VOL-3 |
| F7 | P1 | ATM is the strike nearest to spot (not forward) and the straddle is an LTP sum. That straddle feeds expected move, the lab normalisation and the candidate rule | `lib/zerodha/tick_store.py:343-351` | VOL-1/5 |
| F8 | P1 | GEX assumes dealers are long calls and short puts (US convention), which OI alone cannot identify for NSE index options. Thresholds are absolute ₹ crore, not normalised per index, and the flip level is a cumulative-from-ATM heuristic | `GEXAnalyser.py:4-16,184-188,197-236,96-103` | FEA-D5 |
| F9 | P1 | Entry gates are binary votes: RANGE_BOUND needs 5 of 6, a 2 % intraday move gate (about 2.5–3σ of a normal NIFTY day, i.e. equity-calibrated), a max-pain "magnet", absolute-OI thresholds and fixed PCR bands. None estimates edge | `OptionSellerCompositeAnalyser.py:92,99,785-799`, `OIChainAnalyser.py:58-78`, `PCRAnalyser.py:19-28` | STR-1 |
| F10 | P1 | IV rank uses the vendor percentile of the *nearest* expiry, whose maturity changes daily, so the reading is contaminated by DTE. Intraday IV-vs-HV (R1 "overpriced vol") compares that IV with a **1-year** close-to-close HV labelled `20d(cached)`; the fallback is 50 five-minute bars annualised by √(252·75) | `IVAnalyser.py:442-560,614-669`, `data_gateway/yfinance_fetcher.py:207,244-245` | FEA-A2/A3 |
| F11 | P1 | PINN acts as a veto (z < 0.5 suppresses). Only one model is accepted (BANKNIFTY, 2026-10-01). It is trained on EOD settlement surfaces but compared intraday against LTP-inverted IV, so z mostly measures the day's vol move, and it ignores bid-ask | `paper_trading/main.py:87,561-572`, `comparator.py:192` | INT-8, VOL-8 |
| F12 | P1 | Sizing is margin × strategy `RISK_PCT`, not max loss or scenario loss. Limits are positions, margin % and daily P&L, with no portfolio Greeks and no stress limit | `strategy_builder.py:42-48,394-399`, `signal_router.py:34-38,372-388` | INT-9, RSK |
| F13 | P1 | Expiry settlement uses the latest spot, not the official closing index value, and books no costs. STT on exercised ITM long legs is not modelled | `engine.py:319-326,409-411` | INT-5 |
| F14 | P1 | Block-2 context (IV_CONTEXT, TERM_STRUCTURE, EXPECTED_MOVE, POP_LADDER) is display-only: the composite runs before it and paper trading never reads it. The POP gate reads `dte`, which `options_agg` never publishes, so if enabled τ is always 1/365 (BANKNIFTY monthly included) | `analysis_engine/main.py:113-114`, `strategy_builder.py:331-336` | INT-6, STR |
| F15 | P2 | Decision records store the ATM strike as `spot` for build-time rejections | `strategy_builder.py:322-323`, `paper_trading/main.py:593` | INT-6 |
| F16 | P2 | Stale contract constants: `INDEX_LOT_SIZES` (BANKNIFTY 15, SENSEX 10) disagrees with the backtest defaults (35/20). Lot and freeze sizes must come from the instrument master per expiry | `common/constants.py:30-35`, `tools/options_backtest/context.py:22-23` | INT-7 |
| F17 | P2 | Participant OI comes from a third-party API rather than the exchange file | `orchestrator/post_market_analysis/fo_participant_oi.py:9` | DAT-9 |
| F18 | P2 | Capture timestamps are naive local time; there is no per-leg last-trade age | `chain_recorder.py:214,250` | DAT-10 |
| F19 | P2 | Thresholds are class attributes mutated per mode in `reset_constants` (unsafe once analysis is concurrent) | `GEXAnalyser.py:109-128`, `IVAnalyser.py:58-84` | STR-2 |
| F20 | P2 | Capacity: WS2 holds at most 480 option tokens. ±5 % of the nearest expiry for 3 indices already exceeded it (542 requested on 2026-11-23, farthest strikes evicted), so no second expiry fits. The data path relies on enctoken (browser session) and Sensibull JWT browser automation | `common/token_registry.py:32,195-281` | D8, DAT-11 |
| F21 | P2 | Ops: one home box at 0 % battery with no UPS, no external heartbeat and no scheduled backups. `my_linux_pair.pem` sits in the repo root with mode 777 (ignored by git) | ops notes, `ls -la` | OPS-1..3, OPS-7 |

---

## 3. Target architecture

```mermaid
flowchart LR
  R[Reference data<br/>instruments, lots, freeze,<br/>calendar, events, rates] --> M
  M[Market data<br/>ticks, quotes+quality,<br/>multi-expiry chains, futures L5] --> S
  E[EOD warehouse<br/>bhavcopy, VIX, participant OI] --> F
  S[Market state engine<br/>forward, IV, business time,<br/>SVI/SSVI, Greeks] --> F
  F[Feature store<br/>point-in-time, versioned] --> FC
  FC[Forecast models<br/>RV, VRP, regime, distribution,<br/>meta-label] --> D
  S --> D
  D[Decision engine<br/>structure EV - costs,<br/>exit policy] --> RK
  RK[Risk engine<br/>limits, scenarios, ES,<br/>kill switches] --> X
  X[Execution / paper book<br/>OMS, fills, reconciliation] --> P
  P[Post-trade<br/>attribution, TCA, monitoring] --> G
  G[Governance<br/>registry, model cards,<br/>promotion gates] -.-> D
```

| Layer | Today | Target | Action |
|---|---|---|---|
| Reference data | Instruments loaded at start-up; constants for lots | Daily contract master with expiry calendar, lot/tick/freeze per expiry, rates, events | Build (DAT-1, DAT-6) |
| Market data | Nearest expiry, ±5 % strikes, LTP-centric, 480-token cap | 2 expiries per index, σ-based strike window, quote quality flags, raw tick log | Refactor (INT-1/2/4, DAT-2/3/4) |
| EOD history | 41 local bhavcopy days (PINN training) | 2015→today NIFTY/BANKNIFTY, SENSEX since relaunch, VIX, participant OI | Build (DAT-5) |
| Market state | Sensibull IV/Greeks; PINN surface | Own Black-76 IV on implied forward; SVI per expiry, SSVI across expiries; business-time τ | Build (VOL) in the volatility-engine service; PINN becomes a challenger |
| Features | ~60 binary keys inside `stock.analysis` | Continuous, point-in-time features with definitions and tests, shared live/backtest | Build (`lib/features/`), keep analysers for alerts |
| Forecasts | None (heuristics only) | HAR-RV, GARCH benchmarks, VRP, intraday variance curve, regime, return distribution, meta-label | Build (FCT) |
| Decision | Composite vote → fixed structure | Expected value of candidate structures under the forecast distribution, net of costs, ranked per unit of risk | Build (STR); composite → shadow/alerts only |
| Risk | Positions, margin %, daily loss | Risk unit R, portfolio Greeks in a common factor, scenario grid, FHS ES, kill switches | Build (RSK) |
| Execution | Touch fills in paper | OMS state machine, limit-at-mid policy, leg sequencing, TCA, reconciliation | Build when D7/D8 allow (EXE) |
| Post-trade | P&L, exit reason | Greek P&L attribution, slippage vs mid, live-vs-model drift | Build (RSK-6, EXE-5, VAL-5) |
| Governance | Plans and incident notes | Model inventory, research registry, promotion gates, change control | Build (GOV, VAL) |

Placement and memory: put the market-state engine in
`services/volatility_engine/` (replace the PINN inference loop, freeing the torch
footprint). Put pure maths in `lib/vol/`, `lib/features/`, `lib/strategy/` and
`lib/risk/`. Make decision and risk libraries used by paper trading (single
consumer) and the backtester, so live and replay share one implementation. Run
the decision loop on a 30–60 s cadence from surface snapshots, independent of
the 5-minute equity analysis cycle.

---

## 4. Model inventory (what to implement)

| # | Model | Purpose | Method | Validation | Tier |
|---|---|---|---|---|---|
| 1 | Implied forward | Consistent moneyness and Black-76 inputs | Put-call parity on two-sided mids near ATM; cross-check vs futures | Parity dispersion; basis vs futures | 1 |
| 2 | IV engine | Vendor-independent IV with bid/ask bounds | Black-76 on forward, OTM mids, Jäckel/Brent inversion | Round-trip < 1e-6; vs Sensibull median gap | 1 |
| 3 | Business-time clock | Correct τ intraday, overnight, weekends, holidays and events | Variance-weighted trading time with estimated overnight/event weights | Flatter day-of-week implied variance | 1 |
| 4 | Volatility surface | Smooth, arbitrage-free smile and term structure | Raw SVI per expiry, SSVI joint fit (Gatheral–Jacquier) | Residual < ½ spread; zero static-arb violations | 1 |
| 5 | Model-free variance | "VIX" for BANKNIFTY/SENSEX; robust CM-IV | CBOE-style OTM strip per expiry, interpolated to 7D/30D | NIFTY 30D vs India VIX gap | 1 |
| 6 | Implied distribution | Risk-neutral probabilities for any band | Breeden–Litzenberger on the fitted surface | Digital prices vs vertical spreads | 1 |
| 7 | Smile-consistent Greeks | Portfolio risk and attribution | Surface Greeks (sticky moneyness default), vanna, volga, charm | Attribution residual < 20 % of P&L | 1 |
| 8 | Spot-vol dynamics | Scenario realism (vol rises on down moves) | Rolling regression of ΔATMF vol and ΔRR25 on returns | OOS R² and stability | 2 |
| 9 | Realised measures | Clean targets and inputs | 5-min RV, bipower variation (jumps), overnight variance, Yang–Zhang for EOD history | Agreement across estimators | 1 |
| 10 | Variance forecast | Expected realised variance to expiry and intraday | HAR-RV (+overnight, jump, leverage, implied regressor), HARQ; GARCH/GJR benchmarks | QLIKE vs benchmarks, Diebold–Mariano | 1 |
| 11 | Intraday variance curve | 0–1 DTE remaining-session variance | Seasonal curve by index × weekday × DTE; multiplicative component GARCH | Coverage of remaining-session moves | 1 |
| 12 | VRP | Core richness signal for short premium | Implied (business-time) minus forecast variance, levels and z-scores | Predicts delta-hedged straddle P&L (OOS) | 1 |
| 13 | Event variance | Price events separately | Term-structure extraction of event-day variance; realised event moves | Event premium history | 2 |
| 14 | Regime | Calm/normal/stress state | Markov switching on RV, VIX change and returns | Regime persistence, OOS log-likelihood | 2 |
| 15 | Trend-day probability | Stand-down and debit-spread trigger | Calibrated GBM/logistic at 10:00/10:30/11:30/13:00 checkpoints | Brier skill > 0.10, reliability curve | 1 |
| 16 | Return distribution | Physical P(band), P(touch), ES per structure | Filtered historical simulation on forecast vol plus event jump mixture | PIT uniformity; 90 % interval coverage | 1 |
| 17 | Overnight gap | Positional and opening risk | GIFT Nifty gap model, gap-fill statistics | Gap-forecast error | 2 |
| 18 | Positioning | Daily bias and vol context | Participant OI changes (FII/Pro/Client) | OOS IC on next-day return/vol | 3 |
| 19 | Meta-label filter | Accept/reject base-strategy trades | LightGBM, triple-barrier labels, purged CV with embargo, calibrated | OOS expectancy uplift with CI | 2 |
| 20 | Microstructure timing | Entry/exit timing, not direction | OFI and microprice on futures | OOS 1-min predictive t > 3 and TCA gain | 3 |
| 21 | Structure valuation | EV − costs per candidate | Path simulation under model 16 with surface repricing and exit policy | Calibration of predicted vs realised R | 1 |
| 22 | Portfolio ES / scenarios | Pre-trade and live limits | Full revaluation on spot × vol × time grid, FHS ES | Kupiec/Christoffersen backtests | 1 |
| 23 | P&L attribution | Why a strategy makes or loses money | Greeks decomposition plus residual | Residual share | 1 |
| 24 | PINN surface (challenger) | Research only | Existing model, benchmarked vs SSVI on intraday mids | Must beat SSVI OOS by a pre-set margin | 3 |

Tier 1 is the core path. Tier 2 follows. Tier 3 only on evidence.

---

## 5. Phase 0 — integrity (INT)

Full design (data contracts, task designs, PR plan, G0 checks, rollback flags):
[`phase0-integrity-design.md`](./phase0-integrity-design.md).

| ID | Task | Acceptance | Effort |
|---|---|---|---|
| INT-1 | **Daily contract roll.** At 08:50 IST on trading days (and at 15:35 on expiry days for the next session) refresh `instruments()`. If the nearest expiry changed, unsubscribe the old contract, register and subscribe the new one, reset per-leg baselines, publish `expiry`. Smoke check: chain expiry equals the nearest listed expiry ≥ today | Unit test simulating the day after expiry; zero stale-expiry days over the next 4 expiries; smoke check green | M |
| INT-2 | **Expiry-keyed options contract.** Key live legs by expiry (`data:options_live:{SYM}:{EXP}`, or `{EXP}` as a field prefix) with a compatibility alias. Builder and engine refuse to price when `position.expiry ≠ chain expiry` (`no_live_chain_for_expiry`). Positional mode stays off until DAT-2 | Contract tests updated (`options-data-contract` skill); replay of a mismatch day rejects instead of mispricing | M |
| INT-3 | **Archive, never prune.** Replace `prune_old` with archive (zstd, monthly tar plus manifest checksums); nightly off-box sync (OPS-2) | No deletion path left; restore test reproduces a day bit-for-bit | S |
| INT-4 | **Quote quality and mid marks.** Store `last_trade_time`, `bid_qty1`, `ask_qty1` and quote age per leg. Mark at mid when the quote is two-sided, the spread is ≤ max(3 % of mid, 2 ticks) and age ≤ 10 s, else last valid mid flagged stale. SL/TP need 2 consecutive valid marks. Entry needs every leg valid | Property tests on crossed, locked, zero-bid and stale legs; replay shows no exit triggered by a stale wing | M |
| INT-5 | **Settlement and expiry costs.** Settle at the official closing index value (captured after close, or the EOD file when settling late). Add STT on exercised ITM long legs (rate from the versioned charges table, DAT-1) | Golden test against a hand-computed expiry; ledger shows settlement source | S |
| INT-6 | Small correctness fixes: decision `spot` (F15); publish `dte` and `atm_iv` units in `options_agg` or remove the POP gate until VOL-5 (F14) | Tests | S |
| INT-7 | **Conventions module.** One `lib/fno/conventions.py` for rates, day count and units, with lot and freeze sizes from the instrument master. Delete `INDEX_LOT_SIZES`. Backtest lot sizes read from the archived instrument snapshot of the day | No duplicated constants (grep test) | S |
| INT-8 | **PINN veto off.** Record z as an attribute only (shadow) until VOL-8 passes | Rejection reason `pinn_suppressed` disappears; z still recorded | S |
| INT-9 | **Interim sizing by max loss.** Lots = floor(R / max_loss_per_lot) with R = 1 % of capital (D2). Margin cap stays a constraint. Reject when even 1 lot exceeds R × 1.25 (logged exception) | Unit tests; decision records show R usage | S |
| INT-10 | Deploy the WS watchdog in `observe` mode (after 15:30, owner go-ahead); `enforce` after one clean session | Smoke 29/29 off-hours plus the `ws_ticks` check in session | S |

Gate G0: one full session with zero integrity alarms, and the replay of that day
matches live P&L within ₹1 per trade.

---

## 6. Phase 1 — data platform (DAT)

| ID | Task | Detail | Acceptance | Effort |
|---|---|---|---|---|
| DAT-1 | Reference data service | Daily snapshot `data/refdata/instruments/{date}.parquet`; contract table (token, symbol, expiry, strike, type, lot, tick); freeze quantities and statutory charges in `configs/contract_specs.yaml` and `configs/charges.yaml` with effective dates; expiry calendar | Historical lookups are point-in-time (as-of date) | M |
| DAT-2 | Multi-expiry chains, σ-window | NIFTY and SENSEX: nearest 2 weeklies. BANKNIFTY: current and next monthly. Strikes within ±3σ business-time to expiry (near) and ±2.5σ (next), clipped by liquidity. Needs D8 for capacity; interim: drop quote-mode legs beyond ±3σ | Coverage report per snapshot; term structure from own chains | L |
| DAT-3 | Quote-quality model | Per leg: two-sided, spread %, quote age, trade age, depth L1–L5, OI/volume. Liquidity score per strike published as `data:quality:{SYM}:{EXP}`; feeds INT-4 and roadmap I15 | Thin/crossed fixtures; daily liquidity heat-map | M |
| DAT-4 | Raw tick log | Append-only hourly Parquet of every subscribed tick (CORE strikes and futures at minimum); size budget and off-box sync | ≤ 150 MB/day compressed (measure); restore tested | M |
| DAT-5 | **EOD research warehouse** | DuckDB/Parquet from NSE F&O bhavcopy (legacy and UDiFF formats), NSE index OHLC, India VIX, BSE derivatives bhavcopy for SENSEX, NSE participant-wise OI, FII derivative statistics. NIFTY/BANKNIFTY from 2015, SENSEX since its derivatives relaunch | Completeness vs trading calendar ≥ 99 %; parity checks on settlement prices; reproducible build script | L |
| DAT-6 | Event and regime calendar | RBI MPC, Union Budget, India CPI/GDP, US FOMC/CPI/NFP, elections, index rebalances, exchange holidays and special sessions, plus **regulatory regime markers** (SEBI F&O measures from Nov-2024, expiry-day changes, contract-size and margin changes; verify exact dates when encoding). Severity and "known since" timestamp (point-in-time) | `events_within(date, days)`; test fixtures; feeds roadmap I14 | M |
| DAT-7 | Data-quality monitor and kill switch | Rules: feed stall, crossed/locked share, parity residual > x, IV outliers, missing strikes, OI resets, expiry mismatch, vendor divergence. State `OK / DEGRADED / HALT` per index; HALT blocks entries and alerts (roadmap X13) | Chaos tests (watchdog style); minutes in HALT reported daily | M |
| DAT-8 | GIFT Nifty and cross-asset | GIFT Nifty token resolved from `instruments()` (NSEIX, do not hard-code); USDINR futures; pre-market US futures, US VIX, crude, DXY, US10Y (existing yfinance path) | Recorded 07:30–15:40; pre-market gap features (FCT-8) | S |
| DAT-9 | Participant OI from NSE | Exchange participant-wise OI file instead of the third-party API (F17) | Backfilled with DAT-5 | S |
| DAT-10 | Time discipline | tz-aware UTC storage plus exchange timestamp and last-trade time; chrony with drift alarm; latency metric exchange-ts → publish | p99 latency and drift on the dashboard | S |
| DAT-11 | Official broker API (if D8 = yes) | Kite Connect WebSocket for market data (enctoken as fallback only), historical candles for backfill, static IP | Parity run old vs new feed for 2 sessions | L |

Capacity note (D8): two expiries per index at the strike width a surface fit
needs is roughly double today's demand of 542 tokens for one expiry, i.e. about
1,000 or more. The current WS2 cap is 480. Zerodha documents up to 3,000
instruments per connection and 3 connections per API key on Kite Connect (check
current terms).

---

## 7. Phase 2 — pricing and volatility core (VOL)

Deliverables: `lib/vol/` (pure functions, golden tests) and the surface engine
in `services/volatility_engine/`, which publishes `data:surface:{SYM}:{EXP}`
every 10–30 s and records the parameters in the capture.

| ID | Task | Detail | Acceptance | Effort |
|---|---|---|---|---|
| VOL-1 | Rates and forward | r from the 91-day T-bill (weekly update, versioned). F̂ per expiry = median over ATM-band strikes of K + (C_mid − P_mid)/D (two-sided quotes only); basis vs futures for monthly expiries | Parity dispersion median < 1 tick-equivalent on liquid days; F̂ vs futures gap explained | M |
| VOL-2 | IV engine | Black-76 on F̂; OTM options (puts below F̂, calls above); bid/mid/ask IV; Jäckel "Let's be rational" or bracketed Brent; intrinsic and bound checks | Round-trip error < 1e-6 vol; median gap to Sensibull on liquid strikes reported and explained (τ convention) | M |
| VOL-3 | Business-time clock | τ_b from the remaining share of today's intraday variance curve plus weighted future sessions (overnight, weekend, holiday and event weights estimated from DAT-5/capture). IV published in business and calendar conventions | Implied ATM variance per unit τ_b shows less day-of-week seasonality than per calendar τ | M |
| VOL-4 | Surface fit | Raw SVI per expiry, weighted by vega/spread; SSVI joint fit across expiries; analytical static-arbitrage checks; warm start from the previous snapshot | Median abs residual < ½ bid-ask in vol; zero butterfly/calendar violations; < 50 ms per expiry | L |
| VOL-5 | Surface metrics | ATMF vol; constant-maturity 7D/30D (total-variance interpolation in τ_b); model-free variance per expiry; RR25, BF25, RR10; skew slope and curvature; term slope; forward vol; event variance; implied density and digital probabilities | NIFTY 30D model-free vs India VIX median gap < 0.75 vol pt; RR25 stable across snapshots | L |
| VOL-6 | Greeks | Smile-consistent delta/gamma/vega/theta (business time), vanna, volga, charm, portfolio aggregation; rolling spot-vol beta for scenarios | Greeks P&L attribution residual < 20 % on replayed days | M |
| VOL-7 | Validation harness | Daily report: parity residuals, fit residuals, parameter jumps, vendor gaps, arbitrage audit | Report generated after each capture day | S |
| VOL-8 | PINN as challenger | Benchmark vs SSVI on captured intraday mids (next-snapshot quote prediction, residual mean-reversion). Promote only if it beats SSVI by a pre-registered margin; else archive the inference loop and stop the nightly trainer | Registered benchmark result (VAL-1) | M |

After VOL-2..VOL-5, Sensibull becomes a cross-check rather than a dependency,
which removes the JWT and browser-automation risk from the trading path.

---

## 8. Phase 3 — forecasting models (FCT)

Common rules: every model has a model card (GOV-1), a benchmark, a proper
scoring rule, walk-forward evaluation (VAL-3) and a frozen version before use.

| ID | Model | Specification | Score / acceptance | Effort |
|---|---|---|---|---|
| FCT-1 | Realised measures | From 1 s futures and 10 s index capture: RV (5-min), bipower variation, jump share, overnight variance; Yang–Zhang and Garman–Klass on EOD history | Estimators agree on calm days; jump days identified | M |
| FCT-2 | Variance forecast | HAR-RV with daily, weekly and monthly RV, overnight, jump and leverage terms, plus implied variance as a regressor; HARQ variant. Benchmarks: random walk, GARCH(1,1), GJR-GARCH. Horizons: 1 day and to-expiry (business time) | QLIKE better than GARCH and RW out of sample; Diebold–Mariano p < 0.05; Mincer–Zarnowitz slope ≈ 1 | L |
| FCT-3 | VRP | VRP = implied business-time variance to expiry − forecast; in vol points, as a ratio and as a z-score per index and tenor | OOS: VRP sign and size predict delta-hedged ATM straddle P&L (bhavcopy history), monotone by quintile | M |
| FCT-4 | Intraday variance curve | Variance share by 5-min bucket per index × weekday × DTE (expiry day separate); remaining-session variance at time t updated with realised-so-far (multiplicative component GARCH) | 0–1 DTE remaining-move interval coverage within ±3 pp of nominal | M |
| FCT-5 | Event variance | Event-day variance from term structure; realised event-move history by event type | Event premium distribution per type; flags rich/cheap events | M |
| FCT-6 | Regime and trend-day probability | Daily Markov-switching (2–3 states) on RV, VIX change and returns. Intraday calibrated classifier at checkpoints using gap/expected move, first-hour range/expected move, efficiency ratio, ADX, VWAP slope in σ, OFI, breadth, IV change, gross gamma. Label: day type by the close-vs-checkpoint move relative to remaining implied move | Brier skill ≥ 0.10 vs climatology OOS; reliability curve within ±5 pp per decile | L |
| FCT-7 | Return distribution | Filtered historical simulation: standardised residuals × forecast vol (FCT-2/4) plus event jump mixture; paths with intraday seasonality for P(touch) and exit-policy simulation | PIT histogram uniform (KS p > 0.05) OOS; 90 % interval coverage 88–92 % | L |
| FCT-8 | Overnight gap | GIFT Nifty 09:07 vs previous close; gap-size distribution; gap-fill rates by 10:00, 12:00 and close | Gap forecast beats naive; fill statistics stable across halves | S |
| FCT-9 | Positioning | Participant OI changes (FII/Pro/Client calls, puts, futures; 1d/5d) as features for next-day return and vol | OOS rank IC with t > 2 in both halves, else context only | M |
| FCT-10 | Meta-label filter | Per base strategy: LightGBM on features at entry; triple-barrier label (target/stop/time); purged k-fold with embargo; isotonic calibration | OOS expectancy uplift whose CI lower bound is > 0, retaining ≥ 40 % of trades | L |
| FCT-11 | Microstructure timing | OFI 1m/5m and microprice edge on current futures; used only to time entries and exits | OOS 1-min t > 3 and measured slippage reduction (EXE-5) | M |

---

## 9. Indicator catalogue (FEA)

### 9.1 Feature gate (applies to every indicator, old or new)

An indicator becomes a **decision input** only if, out of sample:

1. **Information:** rank IC with its target (next-horizon realised/implied
   variance ratio, structure R, or day type) has |t| ≥ 2 in **both** halves of
   the sample and the same sign by month in ≥ 60 % of months.
2. **Incremental:** it adds to the existing set (partial IC, or a drop-column
   test in FCT-10).
3. **Stable and cheap:** the definition is fixed before testing, the values are
   point-in-time, the data is available live, and the compute fits the
   latency budget.

Otherwise it stays **display/context only**, as Block 2 is today.

### 9.2 Catalogue

Status: **N** new · **R** refactor of existing · **E** exists (keep).

**A. Volatility level and richness**

| ID | Indicator | Definition | Use | Status |
|---|---|---|---|---|
| A1 | ATMF IV (own) | Surface vol at k = 0 per expiry, business time | All pricing and gates | N (replaces Sensibull `atm_iv`) |
| A2 | CM-IV rank/percentile | 7D and 30D constant-maturity IV vs 1-year history | Richness context | R (replaces vendor IVP; fixes F10) |
| A3 | VRP | FCT-3 output, z-scored | Primary short-premium gate | N (supersedes I2 and IV_PREMIUM) |
| A4 | IV − India VIX (same 30D tenor) | NIFTY CM-30D minus VIX | Data cross-check | R (today it compares a weekly IV with a 30D index) |
| A5 | RV term ratio | RV5/RV22, RV percentile | Regime input | N |
| A6 | Straddle scorecard | Realised move since open / opening straddle; decay vs model theta | Intraday stand-down | N (I9) |
| A7 | Vol surprise | ΔATMF vol minus spot-vol-beta × return | Shock detector | N |

**B. Surface shape**

| ID | Indicator | Definition | Use | Status |
|---|---|---|---|---|
| B1 | RR25, BF25, RR10 (+ z) | Delta-space from the surface | Skew trades, put-wing richness | N (I4; replaces adjacent-strike `iv_skew`) |
| B2 | Skew slope and curvature | SVI-derived ∂σ/∂k and ∂²σ/∂k² at ATM | Features | N |
| B3 | Term slope, event variance | Front vs 30D CM; event-day variance | Calendars, event gates | R (TERM_STRUCTURE on own surface) |
| B4 | Forward vol | Between consecutive expiries | Calendar value | N |
| B5 | Implied vs realised skew | Implied third moment vs realised skewness | Put-wing richness | N |

**C. Distribution and edge**

| ID | Indicator | Definition | Use | Status |
|---|---|---|---|---|
| C1 | Implied band probabilities | Breeden–Litzenberger P(K₁ < S_T < K₂), P(touch) | Strike placement | R (replaces ATM-IV POP) |
| C2 | Edge map | Physical (FCT-7) minus implied probability per strike and side | Core of STR | N |
| C3 | Expected move (business time) | σ_b·√τ_b·F | Strike scaling | R (replaces `daily_expected_move`) |

**D. Positioning and flow**

| ID | Indicator | Definition | Use | Status |
|---|---|---|---|---|
| D1 | Per-strike OI build-up | Mid change vs open and OI vs `open_oi` → long/short build-up, covering, unwinding; fresh writing near ATM | Live support/resistance, bias | N (I5) |
| D2 | Flow PCRs | Volume PCR, premium-weighted PCR, OI-change PCR, z-scored by DTE bucket | Sentiment context | R (replaces fixed PCR bands) |
| D3 | Aggressor-classified option flow | Lee–Ready on quotes; premium bought/sold per strike | Writing vs covering | N (O3) |
| D4 | Delta-adjusted OI | Σ OI × Δ per side (futures-equivalent), intraday change | Positioning in delta terms | N |
| D5 | Gamma exposure (gross + labelled signed) | Unsigned Σ Γ·OI·F²·1 %; signed variants under explicit assumptions; zero-gamma by repricing a spot grid; charm/vanna exposure on expiry day; normalised by index turnover | Pinning and amplification context | R (I8, X2; fixes F8) |
| D6 | OI distribution shape | OI-weighted strike centroid and dispersion vs spot; concentration (HHI) | Replaces max-pain and wall heuristics | R |
| D7 | Participant positioning | FII/Pro/Client index option and futures net positions, 1d/5d change | Daily bias | R (I12/X11, NSE source) |
| D8 | Basis and carry | Futures − F̂ and annualised carry vs r; rollover share | Positioning tell | R (I11) |

**E. Microstructure (futures and ATM options)**

| ID | Indicator | Definition | Use | Status |
|---|---|---|---|---|
| E1 | OBI L1/L5, microprice edge | Depth imbalance; weighted mid − mid in ticks | Timing | N (O1) |
| E2 | OFI 1m/5m | Cont–Kukanov–Stoikov, depth-normalised z | Timing, stand-down input | N (O2) |
| E3 | Liquidity vacuum | Top-5 depth vs intraday median; spread z | Block market-style exits, widen limits | N (O4) |
| E4 | Volume surprise | Volume vs seasonal norm per 5-min bucket | Regime input | R (fixed 1.5× surge today) |

**F. Underlying regime**

| ID | Indicator | Definition | Use | Status |
|---|---|---|---|---|
| F1 | Gap and opening range in σ | Gap/expected move; first-hour range/expected move | Trend-day model | N |
| F2 | Trend persistence | Efficiency ratio, ADX, variance ratio, VWAP distance in σ | Trend-day model | N (I10) |
| F3 | Trend-day probability | FCT-6 output | Stand-down / debit trigger | N (S9) |
| F4 | Variance consumed | Realised variance since open vs implied variance for the elapsed business time | Intraday edge tracking | N |

**G–J. Cross-asset, calendar, breadth, data quality**

| ID | Indicator | Definition | Use | Status |
|---|---|---|---|---|
| G1 | Global overnight | GIFT gap, US futures, US VIX change, USDINR, crude, US10Y, DXY | Opening risk | N (X10) |
| H1 | Calendar | Business DTE, weekday, expiry week, event proximity and severity, holiday bridges | Every model | N (I14) |
| I1 | Breadth and heavyweights | Advance/decline, % above VWAP, top-5 weight contribution, divergence | Fade filter | N (I13; needs index weights) |
| I2 | Implied correlation | Index variance vs weighted constituent variances | Later research | N (X3) |
| J1 | Data-quality score | DAT-7 state per index | Hard gate | N (X13) |

### 9.3 Retire or demote from the entry path

These stay available for alerts and display, but stop driving entries until
they pass §9.1:

- Max-pain proximity (R5) and OI-wall/max-OI strike selection → D6 and C1/C2.
- Fixed PCR bands, PCR_EXTREME/REVERSAL contrarian logic → D2.
- Candlestick confirmations for index option entries (SKEW_FADE S2).
- Sign-based GEX regime and flip → D5.
- Sensibull IV percentile, adjacent-strike `iv_skew`, IV-vs-5-minute-HV → A2, B1, A3.
- PANIC_MODE/EXHAUSTION composites → FCT-6 regime and A7 vol surprise.
- `ANALYSIS_WEIGHTS` scoring and cross-layer confluence entries → shadow book only.

---

## 10. Phase 4 — strategy and decision engine (STR)

### 10.1 Decision rule

For every candidate structure *s* (family, expiry, strikes, wings) at decision
time *t*:

```
EV(s)   = E_P[ payoff(s, path, exit_policy) ] − entry_price_mid(s) − half_spread(s)
          − fees(s) − E[exit_slippage(s)]
Risk(s) = max(MaxLoss(s), ES_97.5(s), worst scenario loss(s))
Score   = EV(s) / Risk(s)          (in R units)
```

P is the physical distribution (FCT-7). The surface (VOL-4) reprices legs along
simulated paths with spot-vol dynamics (model 8). Enter the best candidate only
if Score ≥ θ (pre-registered), the risk engine accepts it, DQ = OK and no
blocked event is in the window. **No trade is the default.**

v1 values hold-to-exit-time payoffs on the terminal distribution. v2 simulates
paths with the exit policy. Before EV drives sizing, it must be calibrated:
predicted R vs realised R on the strategy lab's recorded trades, slope 0.8–1.2
by decile.

### 10.2 Structure library and selection constraints

- **Defined risk only:** verticals (credit and debit), iron condor, iron fly,
  broken-wing fly and broken-wing condor (the jade-lizard shape, but with a
  protective put wing, since a classic jade lizard's short put is naked);
  calendars and diagonals after DAT-2; long straddles and strangles as debits
  for events. No naked or ratio structures (ends `STRANGLE`/`NAKED_*` routing).
- Strikes by business-time σ and delta (for example short legs at 0.8–1.5σ or
  10–30Δ). Wings optimised for Score, subject to credit/width ≥ floor (for
  example ≥ 20 %) and every leg passing DAT-3 liquidity.
- Expiry by Score per unit of risk and liquidity, with explicit 0–1 DTE rules
  (FCT-4).
- At ₹10 L, futures delta-hedging is too coarse: one index futures lot carries
  more notional than the whole account (SEBI's minimum contract value is
  ₹15 L). Delta is managed by structure choice and option adjustments.

### 10.3 Exit policy framework

Evaluated in priority order; parameters live in versioned strategy configs:

1. DQ HALT or kill switch → flatten per RSK-7 policy.
2. Catastrophic: loss ≥ min(1 × credit, 0.6 × max loss) on two consecutive valid
   mid marks.
3. Underlying-based: spot through short strike ± buffer, or short-leg delta >
   0.35–0.40.
4. Regime: trend-day probability > p\* (short-gamma structures only).
5. Profit take: 50–65 % of max profit (strategy-specific, pre-registered).
6. Time: strategy time stop (for example 14:00), expiry-day cut-off, event
   pre-close.

Exit parameters are tuned only in-sample in the lab. The lab already shows a
tight 0.5 × credit stop destroys the BANKNIFTY edge.

### 10.4 Strategy research programme

Each line is a hypothesis registered in VAL-1 before testing.

| ID | Hypothesis | Data | Test | Kill / promote |
|---|---|---|---|---|
| S-A | BANKNIFTY morning up-moves (≥ +0.15 % at 09:45) mean-revert; sell call spread 0.5×/0.25× straddle, 65 % target, 1× stop, 14:00 exit (**frozen**) | Capture | STR-0 EOD shadow now; forward only | Kill if the day-block bootstrap 90 % CI upper bound < 0 after 20 trades. Promote to paper at ≥ 30 forward trades with CI lower bound > 0 after 2× costs. The rule was selected from 1,944 in-sample configs, so only forward trades count as evidence |
| S-B | Weekly short premium pays only when VRP is high, trend-day probability is low and no event is near (NIFTY Tue, SENSEX Thu weeklies) | EOD history (DAT-5) and capture | Iron fly/condor at 1–1.5σ; delta and catastrophic stops | Promote only if conditional R > 0 OOS and unconditional stays ≤ 0 (the filter must carry the edge) |
| S-C | High trend-day probability at 10:30 → stand down from short gamma and buy a 50Δ/25Δ debit spread with the trend | Capture | Stand-down value measured as losses avoided by S-B | Keep the stand-down if it lifts S-B R; debit leg separately gated |
| S-D | Event variance is mispriced by event type (RBI, Budget, elections, global) | EOD history, events | Calendar (sell front, buy next) when front event variance is rich; long straddle when cheap | Per event type, ≥ 15 events |
| S-E | 0DTE fly near the implied centre pays when remaining-session variance is overpriced | Capture plus FCT-4 | Tiny size, entry 10:00–13:00, flat by 15:00 | Only after FCT-4 passes; pin and settlement modelled |
| S-F | Put-wing richness (RR25 z high) mean-reverts | EOD history and capture | Defined-risk risk-reversal spreads or broken-wing put flies | DSR-adjusted |
| S-G | Term-structure carry (contango) pays on calendars outside events | Multi-expiry capture | Calendars and diagonals | Needs DAT-2 |
| S-H | Weekend and holiday variance is over-priced in calendar time | EOD history | Short premium held Fri→Mon vs business-time fair | Only if it survives business-time pricing |

### 10.5 Engine tasks

| ID | Task | Acceptance | Effort |
|---|---|---|---|
| STR-0 | EOD shadow runner for frozen lab rules (S-A first): after each capture day, append would-be trades to `data/shadow/ledger.parquet` | Daily report; no live code touched | S |
| STR-1 | Decision engine (`lib/strategy/`): candidate generation, valuation v1, score, rejection reasons | Unit tests on synthetic surfaces; replay parity | L |
| STR-2 | Typed, versioned strategy configs (pydantic); thresholds as data, never class attributes (fixes F19); config hash stored on every decision and trade | Schema tests; hash in ledger | M |
| STR-3 | Live shadow book: every candidate strategy evaluated live without capital, with fills simulated at mid ± half-spread and touch | Side-by-side with paper; storage | M |
| STR-4 | Structure optimiser: strikes, wings, expiry under constraints | Golden cases | L |
| STR-5 | Exit-policy engine (path-dependent), shared by lab, backtester and paper | Same exits on replayed days | M |
| STR-6 | Adjustments (roll untested side, close tested side) | Lab evidence first | M |
| STR-7 | Paper integration: route validated strategies through the decision engine; composite and confluence routes to shadow only | Rejection taxonomy updated | M |
| STR-8 | Lab ↔ engine parity: the strategy lab calls the same structure, valuation and exit code | Parity test on a captured day | S |

---

## 11. Phase 5 — risk management (RSK)

### 11.1 Risk appetite (paper, ₹10 L, to confirm in D2)

| Limit | Value | Notes |
|---|---|---|
| Risk unit R | 1 % of capital (₹10,000) | Max loss per trade ≤ 1R; 1.25R exception logged |
| Daily loss | −2R → no new entries; −3R → flatten | Replaces −3 % only |
| Weekly / monthly drawdown | −4R / −8R → halt and review | Restart needs a written review |
| Open max loss | ≤ 5R total | Across all structures |
| Positions | ≤ 6 total, ≤ 2 per index factor | NIFTY and SENSEX share one factor |
| Delta | \|₹ P&L per 1 % NIFTY-equivalent move\| ≤ 0.5R | Common factor via beta (BANKNIFTY own factor plus beta) |
| Vega | \|₹ per 1 vol pt (CM-30D)\| ≤ 0.3R | |
| Scenario | Worst grid loss ≤ 3R portfolio, ≤ 2R per factor | Grid in §11.2 |
| Liquidity | Exit quantity ≤ 50 % of top-5 depth per leg; position ≤ 5 % of strike OI | Matters when scaling |
| Events | No short gamma across HIGH-severity events unless the strategy is event-specific | DAT-6 |

### 11.2 Scenario engine

- Full revaluation on the surface: spot ±0.5/1/2/3/5 σ-day (business time) and
  absolute gaps ±2/4/6/8 %. IV parallel ±2/5/10 vol pts, skew steepening tied
  to spot via spot-vol beta. Time: +1 h, end of day, next open with gap,
  expiry.
- Historical replays: 2024-06-04 (election-result day, NIFTY about −6 %), March
  2020, November 2016, August 2024 global volatility shock, Budget days, plus a
  synthetic 3-day crash with IV +15 pts.
- Joint shocks across NIFTY, SENSEX and BANKNIFTY from an estimated factor
  model (market factor plus a bank spread factor).

### 11.3 Tasks

| ID | Task | Acceptance | Effort |
|---|---|---|---|
| RSK-1 | Limits service in `lib/risk/` with pre-trade checks (all §11.1 limits) | Rejection-path tests per limit | M |
| RSK-2 | Portfolio Greeks in a common factor (beta-mapped), live every MTM cycle | Matches sum of legs; dashboard | M |
| RSK-3 | Scenario engine (grid plus historical) with pre-trade marginal impact | Golden portfolio tests | L |
| RSK-4 | 1-day 97.5 % ES via FHS on full revaluation; VaR exceedance backtests (Kupiec, Christoffersen) | Backtest report | M |
| RSK-5 | Margin model: broker SPAN + exposure, expiry-day extra ELM, intraday peak margin, ≥ 30 % headroom | Paper vs broker calculator gap < 5 % | S |
| RSK-6 | Daily Greek P&L attribution (delta, gamma, vega, theta, vanna, residual) per trade and strategy (X6) | Residual < 20 %; weekly report | M |
| RSK-7 | Kill switches: DQ HALT, feed stall, drawdown, model drift (realised vs predicted P&L z), manual Telegram flatten with confirmation | Chaos tests; audit log | M |
| RSK-8 | Risk dashboard and alerts (limits usage, scenario heat-map, ES trend) | Live during sessions | S |

---

## 12. Phase 6 — execution and live readiness (EXE, OPS)

Start only after D7 (paper duration) and with at least one strategy at the
"paper pass" gate (§13).

| ID | Task | Acceptance | Effort |
|---|---|---|---|
| EXE-1 | Order state machine (paper first): idempotent client IDs, partials, cancels, timeouts | State-transition property tests | L |
| EXE-2 | Limit policy: start at mid, step to touch every N s, cap at touch ± 1 tick, abort on quote quality | Replayed fill-rate/slippage report | M |
| EXE-3 | Leg sequencing: buy protection first, then shorts; leg-risk limit (max naked time); unwind rules | Simulated leg-failure tests | M |
| EXE-4 | Freeze-quantity slicing and price bands from DAT-1 | Unit tests | S |
| EXE-5 | TCA: slippage vs decision-time mid in ticks and ₹, by leg and time of day | Weekly report | M |
| EXE-6 | Reconciliation every minute and at EOD (positions, fills, margin, charges) vs broker | Zero unexplained breaks | M |
| EXE-7 | Broker adapter (Kite Connect orders), sandbox/dry-run mode | Dry run for 2 weeks | L |
| EXE-8 | Live ramp: shadow → 1-lot live with manual confirmation → automated 1-lot → scale by capital, never by levering a single trade | Owner sign-off per step | — |
| OPS-1 | Power: UPS for the box and router; clean-shutdown hook on low battery | Pull-the-plug test | owner |
| OPS-2 | Off-box nightly backups (captures, ledger, models, configs) plus monthly restore drill | Restore passes | S |
| OPS-3 | External dead-man heartbeat (hosted check pinged by market-data and paper trading) with phone alert | Alert within 2 min of a stop | S |
| OPS-4 | Host trading-critical services (market data, decision, risk, OMS) on a Mumbai-region VM with static IP; keep research at home | Failover drill; latency budget met | L |
| OPS-5 | Deploy freeze 09:00–15:35; canary deploys; config changes only through versioned configs | CI rule plus deploy script check | S |
| OPS-6 | Monitoring: SLOs for feed freshness, capture completeness, DQ state, decision latency | Dashboard | M |
| OPS-7 | Secrets: TOTP seeds, tokens and keys in an encrypted store; key files out of the repo directory, mode 600 | Audit checklist | S |

Compliance before any automated live order: follow the current SEBI retail
algorithmic-trading framework and the broker's implementation (registered or
approved strategy, API access with static IP, algo identifiers and order-rate
thresholds). Keep an immutable order and decision audit log. Verify the
circulars in force at go-live; requirements have been phased in.

---

## 13. Validation and governance (VAL, GOV) — continuous

### 13.1 Research validity

| ID | Task | Detail | Effort |
|---|---|---|---|
| VAL-1 | Research registry `research/registry.yaml` | Hypothesis, frozen rule, parameter-grid size, data window, OOS window, result, decision. The strategy lab writes the number of configurations tried automatically | S |
| VAL-2 | Statistics library `tools/research/stats.py` | Day-block bootstrap CIs (trades within a day are correlated), Deflated Sharpe Ratio, PBO via CSCV, White Reality Check / Hansen SPA, Romano–Wolf, power and sample-size calculator | M |
| VAL-3 | Walk-forward harness | Rolling origin, purge and embargo, frozen parameters, OOS-only reporting; regime segmentation by DAT-6 regulatory markers | M |
| VAL-4 | Fragility suite | +1 tick per leg, 2× costs, decision-to-fill delay (30/60 s), mid vs touch, removal of the best day | S |
| VAL-5 | Live-vs-model monitor | Per strategy: realised trade distribution vs backtest predictive band; alert when z > 2 | M |
| VAL-6 | Holdout discipline | The most recent 20 % of sessions are locked and opened once per quarter for a final check | S |

### 13.2 Promotion gates

| Stage | Entry criteria | Exit / kill |
|---|---|---|
| Research | Hypothesis registered; data passes DQ | — |
| Backtest pass | OOS ≥ 60 trades (EOD history) or ≥ 30 sessions (intraday); day-block bootstrap 90 % CI lower bound of expectancy > 0 after 2× costs and +1 tick; DSR ≥ 0.9 for the trials logged; PBO ≤ 0.3; no single day > 25 % of P&L; parameter plateau (neighbours within 50 % of the optimum's R) | Fails any criterion |
| Shadow | Frozen config; live data | ≥ 20 sessions inside the backtest 80 % predictive band; fill model within 1 tick of observed quotes |
| Paper | Shadow pass; risk engine on | ≥ 8–12 weeks (D7); drawdown within budget; drift z < 2 |
| Live micro (1 lot, manual) | Paper pass; OPS-1..4 and EXE-6/7 done; compliance met; owner sign-off (D7) | ≥ 3 months; TCA within budget; any reconciliation break pauses |
| Live scale | Capacity and liquidity analysis | Limits scale with capital, not leverage |

### 13.3 Model governance

| ID | Task | Detail | Effort |
|---|---|---|---|
| GOV-1 | Model cards `docs/models/*.md` | Purpose, inputs, method, version, validation date, limitations, status (research/shadow/paper/live/retired), owner | S each |
| GOV-2 | Inventory and status board | One table of models and strategies with their gate status | S |
| GOV-3 | Change control | No intraday parameter changes; every change is a versioned config with a reason; weekly risk review; monthly model review | S |
| GOV-4 | Drift monitoring | Input PSI, calibration (Brier/PIT) and performance decay per model; auto-demote on breach | M |
| GOV-5 | Incident management | Keep the post-mortem practice; add a severity scale and a standard template in the plan's progress log | S |

---

## 14. Roadmap and critical path

| Weeks | Work | Calendar-time clocks started | Exit gate |
|---|---|---|---|
| 1–2 | INT-1..INT-10, OPS-1..3, STR-0 (S-A shadow), VAL-1, D8 decision | S-A forward shadow; clean capture | G0 |
| 2–6 | DAT-1..DAT-10 (DAT-5 backfill early), DAT-11 if D8 = yes | Multi-expiry capture; raw tick log | Coverage and DQ report green for 5 sessions |
| 5–10 | VOL-1..VOL-7, VOL-8 benchmark | Surface parameters recorded | Own IV/surface replaces Sensibull in the decision path |
| 8–14 | FCT-1..FCT-7 (EOD-based first), priority FEA (A1–A3, A6, B1, B3, C1–C3, D1, D2, D5, F1–F4, H1, J1), VAL-2..VAL-4 | Forecast models scored daily | Model cards at "shadow" |
| 12–18 | STR-1..STR-5, STR-7, STR-8; research S-B, S-C on EOD and capture | Live shadow book for all candidates | ≥ 1 strategy at backtest pass |
| 14–20 | RSK-1..RSK-8; FCT-10 meta-label for strategies with enough trades | Attribution daily | Risk engine gating paper |
| 20+ | Paper allocation of shadow-pass strategies; S-D..S-H as evidence allows | Paper clock (D7) | Paper pass |
| 24+ | EXE-1..EXE-7, OPS-4..OPS-7, compliance | Dry-run orders | Live micro gate |

Critical path: INT → DAT-1/2 → VOL-1..4 → FCT-2/7 → STR-1 → RSK-1/3. EOD
history (DAT-5) and the S-A shadow run in parallel from week 1 because they are
the slowest to mature.

**Not to do:** add more heuristic votes to the composite; tune on the 11-session
window; raise lots to manufacture returns; trade naked or ratio structures; pay
for intraday history before D8; treat the equity ML pipeline (`tools/ml_pipeline`)
as an index-options signal.

---

## 15. Owner decisions

| # | Decision | Options | Recommendation |
|---|---|---|---|
| D2–D7 | Existing (capital, index priority, order-book timing, data purchase, GIFT source, live target) | — | Still open; D2 now as risk unit R = 1 % with §11.1 limits |
| D8 | Market-data and order access | Keep enctoken + Sensibull / official Kite Connect / third-party vendor | **Official Kite Connect**: capacity, stability, historical backfill and the compliant path to live. Keep Sensibull as a cross-check only |
| D9 | Where the surface engine runs | New service / volatility-engine slot | Volatility-engine slot; PINN to challenger (VOL-8) |
| D10 | Retire composite entries | Now (shadow only) / at STR-7 | Keep as a control arm (sized by R, correct plumbing) through Phase 3; retire at STR-7 |
| D11 | Hosting for trading-critical services | Home box / Mumbai VM / both | Mumbai VM for trading path, home box for research (before any live) |
| D12 | Positional and multi-day trading | Enable now / after DAT-2 + RSK-3 | After DAT-2 and RSK-3 (overnight gap risk) |
| D13 | Research data budget | Free sources only / vendor intraday history | Free EOD first (DAT-5); revisit vendor intraday after VOL/FCT show a concrete gap |
| D14 | Holdout policy | Rolling / locked quarterly | Locked 20 %, opened quarterly (VAL-6) |

---

## 16. Scorecard (reported weekly)

| Area | KPI | Target |
|---|---|---|
| Data | Capture completeness; stale-expiry days; minutes in DQ HALT; feed-stall recovery | ≥ 99.5 %; 0; trend ↓; < 2 min |
| Pricing | Parity residual; surface residual vs half-spread; arbitrage violations | ↓; < 0.5; 0 |
| Forecast | QLIKE vs GARCH; trend-day Brier skill; PIT uniformity | better; ≥ 0.10; KS p > 0.05 |
| Strategy | Expectancy (R) with CI; profit factor; max drawdown (R); share of P&L from theta vs gamma | CI > 0; > 1.3; within budget; explained |
| Risk | Limit breaches; kill-switch activations; realised vs predicted ES | 0; logged with cause; within band |
| Execution | Slippage vs mid (ticks); fill rate at limit | within budget; tracked |
| Governance | Strategies with current validation; unreviewed changes | 100 %; 0 |

---

## Appendix A — Formulas and conventions

- **Black-76:** C = D[F·N(d₁) − K·N(d₂)], P = D[K·N(−d₂) − F·N(−d₁)],
  d₁ = [ln(F/K) + ½σ²τ]/(σ√τ), d₂ = d₁ − σ√τ, D = e^(−r·τ_cal).
- **Implied forward:** F̂ = median_K [K + (C_mid − P_mid)/D] over two-sided
  strikes with |ln(K/F₀)| ≤ 1.5 %.
- **Business time:** τ_b = (1/252)·[U(t) + Σ_{sessions d ≤ expiry, d > today}
  (ω_on,d + m_d)], where U(t) is the remaining share of today's intraday
  variance (seasonal curve, FCT-4), ω_on,d the overnight/weekend/holiday
  variance weight before session d, and m_d the session weight (1, or > 1 on
  event days). Weights are estimated, never assumed.
- **Raw SVI:** w(k) = a + b[ρ(k − m) + √((k − m)² + s²)], w = σ²τ, k = ln(K/F).
- **SSVI:** w(k, θ) = (θ/2)[1 + ρφ(θ)k + √((φ(θ)k + ρ)² + 1 − ρ²)], power-law
  φ(θ) = η·θ^(−γ)(1 + θ)^(γ−1); static-arbitrage conditions per
  Gatheral–Jacquier (2014).
- **Model-free variance (VIX-style):** σ²τ = 2·Σ_i (ΔK_i/K_i²)·e^(rτ)·Q(K_i)
  − (F/K₀ − 1)².
- **Breeden–Litzenberger:** P(S_T > K) = −e^(rτ)·∂C/∂K;
  q(K) = e^(rτ)·∂²C/∂K².
- **HAR-RV:** RV_{t+1} = β₀ + β_d·RV_t + β_w·RV_t^(5) + β_m·RV_t^(22)
  + β_on·RON_t + β_J·J_t + β_IV·IV²_t + ε.
- **QLIKE:** L(RV, h) = RV/h − ln(RV/h) − 1.
- **VRP:** VRP_t(τ) = σ²_b·τ_b − E_t[RV_{t→T}] (variance units); ratio form
  σ²_b·τ_b / E_t[RV].
- **Delta-hedged option P&L (validation target):** ≈ ½·Σ_t Γ_t·S_t²·(r_t² −
  σ²_impl·Δt_b).
- **Yang–Zhang:** σ²_YZ = σ²_overnight + k·σ²_open-to-close + (1 − k)·σ²_RS,
  k = 0.34/(1.34 + (n + 1)/(n − 1)).
- **OFI:** e_t = q^b_t·1[P^b_t ≥ P^b_{t−1}] − q^b_{t−1}·1[P^b_t ≤ P^b_{t−1}]
  − q^a_t·1[P^a_t ≤ P^a_{t−1}] + q^a_{t−1}·1[P^a_t ≥ P^a_{t−1}].
- **Microprice (weighted mid):** (P^a·q^b + P^b·q^a)/(q^b + q^a).
- **Deflated Sharpe Ratio:** DSR = Φ((SR̂ − SR₀)·√(T − 1) / √(1 − γ̂₃·SR̂ +
  (γ̂₄ − 1)/4·SR̂²)), SR₀ = √V[SR_n]·[(1 − γ)·Φ⁻¹(1 − 1/N) +
  γ·Φ⁻¹(1 − 1/(N·e))], γ ≈ 0.5772.
- **Settlement:** index options settle in cash at the official closing index
  value of the expiry day (computed by the exchange from constituents'
  closing prices), not at the last tick.

## Appendix B — Mapping of legacy task IDs

| Legacy | Status | New home |
|---|---|---|
| M1 capture, M2 backtester, O0 depth | done | INT-3/4, DAT-4 extend |
| I1 IV rank / VIX regime | done (vendor-based) | FEA-A2 on CM-IV |
| I2 VRP | open | FCT-3, FEA-A3 |
| I3 term structure | done (vendor-based) | FEA-B3 on own surface |
| I4 25Δ skew | open | VOL-5, FEA-B1 |
| I5 per-strike build-up | open | FEA-D1 |
| I6 option maths | done | VOL-3/5 replace τ and POP conventions |
| I7 volume PCR | open | FEA-D2 |
| I8 zero-gamma, charm | open | FEA-D5 |
| I9 straddle scorecard | open | FEA-A6 |
| I10 regime | open | FCT-6, FEA-F2/F3 |
| I11 basis | open | FEA-D8 |
| I12/X11 participant positioning | open | DAT-9, FCT-9, FEA-D7 |
| I13 breadth | open | FEA-I1 |
| I14 events | open | DAT-6, FEA-H1 |
| I15 liquidity filter | open | DAT-3, INT-4 |
| O1–O4 order book | open | FEA-E1..E3, FCT-11 |
| O5 execution | open | EXE-1..EXE-5 |
| S1–S9 strategies | open | §10.4 S-A..S-H (S9 → S-C) |
| R1 portfolio risk | open | RSK-1..RSK-3 |
| X1 SSVI | open | VOL-4 |
| X2 vanna/charm | open | VOL-6, FEA-D5 |
| X3 dispersion | open | FEA-I2 |
| X4 HAR/GARCH | open | FCT-2 |
| X5 stress / CVaR | open | RSK-3/4 |
| X6 attribution | open | RSK-6 |
| X7 seasonality | open | FCT-4 |
| X8 meta-labelling | open | FCT-10 |
| X9 Kelly sizing | open | RSK-1 (fractional Kelly as a cap across ≥ 2 validated strategies) |
| X10 global / GIFT | open | DAT-8, FCT-8 |
| X12 news | deferred | after DAT-6 |
| X13 data-quality kill switch | open | DAT-7 |

## Appendix C — References

- Gatheral, J. (2006). *The Volatility Surface*. Wiley.
- Gatheral, J., Jacquier, A. (2014). Arbitrage-free SVI volatility surfaces.
  *Quantitative Finance* 14(1).
- Jäckel, P. (2015). Let's be rational. *Wilmott*.
- Demeterfi, K., Derman, E., Kamal, M., Zou, J. (1999). A guide to volatility
  and variance swaps. *Journal of Derivatives* 6(4). CBOE VIX white paper; NSE
  India VIX methodology.
- Corsi, F. (2009). A simple approximate long-memory model of realized
  volatility. *Journal of Financial Econometrics* 7(2).
- Bollerslev, T., Patton, A., Quaedvlieg, R. (2016). Exploiting the errors.
  *Journal of Econometrics* 192(1).
- Patton, A. (2011). Volatility forecast comparison using imperfect volatility
  proxies. *Journal of Econometrics* 160(1).
- Barndorff-Nielsen, O., Shephard, N. (2004). Power and bipower variation with
  stochastic volatility and jumps. *Journal of Financial Econometrics* 2(1).
- Yang, D., Zhang, Q. (2000). Drift-independent volatility estimation based on
  high, low, open and close prices. *Journal of Business* 73(3).
- Engle, R., Sokalska, M. (2012). Forecasting intraday volatility in the US
  equity market. *Journal of Financial Econometrics* 10(1).
- Carr, P., Wu, L. (2009). Variance risk premiums. *Review of Financial
  Studies* 22(3).
- Bollerslev, T., Tauchen, G., Zhou, H. (2009). Expected stock returns and
  variance risk premia. *Review of Financial Studies* 22(11).
- Hamilton, J. (1989). A new approach to the economic analysis of
  nonstationary time series. *Econometrica* 57(2).
- Barone-Adesi, G., Giannopoulos, K., Vosper, L. (1999). VaR without
  correlations for portfolios of derivative securities. *Journal of Futures
  Markets* 19(5).
- Kupiec, P. (1995). Techniques for verifying the accuracy of risk measurement
  models. *Journal of Derivatives* 3(2). Christoffersen, P. (1998). Evaluating
  interval forecasts. *International Economic Review* 39(4).
- Cont, R., Kukanov, A., Stoikov, S. (2014). The price impact of order book
  events. *Journal of Financial Econometrics* 12(1).
- Stoikov, S. (2018). The micro-price. *Quantitative Finance* 18(12).
- Lee, C., Ready, M. (1991). Inferring trade direction from intraday data.
  *Journal of Finance* 46(2).
- López de Prado, M. (2018). *Advances in Financial Machine Learning*. Wiley.
- Bailey, D., López de Prado, M. (2014). The deflated Sharpe ratio. *Journal of
  Portfolio Management* 40(5).
- Bailey, D., Borwein, J., López de Prado, M., Zhu, Q. (2017). The probability
  of backtest overfitting. *Journal of Computational Finance* 20(4).
- White, H. (2000). A reality check for data snooping. *Econometrica* 68(5).
  Hansen, P. (2005). A test for superior predictive ability. *Journal of
  Business & Economic Statistics* 23(4).
- SEBI circulars on equity index derivatives (from October 2024) and on retail
  participation in algorithmic trading (February 2025): verify the versions in
  force before encoding dates or go-live.
