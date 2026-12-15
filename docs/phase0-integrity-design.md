# Phase 0 — integrity: complete design

Status: **design for review** · 2026-12-15 · Implements §5 of
[`institutional-roadmap.md`](./institutional-roadmap.md). Scope: make P&L and
measurement trustworthy before any new model or strategy work. No new signals,
no surface, no strategy redesign in this phase.

Phase 0 keeps the existing paper strategy running as a **control arm** (sized
correctly, on correct data) so the effect of the integrity fixes is measurable.
The composite is retired only when the decision engine replaces it (STR-7).

---

## 1. Goals and non-goals

### Goals (each maps to a gate item, §10)

1. The live chain is always the exchange's nearest **non-expired** expiry, with
   no manual restarts (INT-1).
2. Every price lookup is expiry-scoped; a position cannot be marked or priced
   from another contract (INT-2).
3. Nothing is deleted before it is archived and verified (INT-3).
4. Marks are mids from validated quotes, with per-leg age/spread/size; stops and
   targets cannot fire on stale illiquid prints (INT-4).
5. Expiry settles at the official closing index value with exercise costs, or
   is explicitly flagged and reconciled (INT-5).
6. One convention module for rates, units, day counts, lot/tick sizes (INT-7),
   and the small correctness defects are fixed (INT-6).
7. PINN no longer vetoes or opens trades; it is recorded as a shadow opinion
   (INT-8).
8. Position size is bounded by max loss (1R = 1% of capital), not by margin
   (INT-9).
9. The WS watchdog runs in `enforce` after one clean observed session (INT-10).
10. Operational floor: UPS, off-box backups with a restore drill, external
    heartbeat (OPS-1..3). The frozen BANKNIFTY rule records forward evidence
    daily (STR-0).

### Non-goals (explicitly deferred)

- No own IV/surface (Phase 2), no forecasts (Phase 3), no EV decision engine
  (Phase 4), no multi-expiry chains (DAT-2), no new indicators, no changes to
  entry logic or thresholds. No live trading.
- No tick-level storage redesign (DAT-4). The capture schema gains only the
  quote-quality columns INT-4 needs.
- No settlement rewrite of historical trades. Corrections are appended
  adjustments, never edits.

---

## 2. Design principles

1. **Single source of truth per fact**: expiry comes from the instrument master;
   marks come from quotes; rates/units from `lib/fno/conventions.py`.
2. **Additive, then switch**: new keys/fields are written alongside legacy ones
   for one release; consumers migrate with fallbacks; the legacy path is deleted
   in Phase 1 (DAT-2).
3. **Fail closed**: when the correct input is missing, reject or skip the cycle
   with a machine-readable reason. Never silently substitute (no LTP fallback
   for a missing quote, no nearest strike for a missing expiry).
4. **Point-in-time**: the exact inputs (chain expiry, quote ages, spread,
   config hash, R) are recorded on every decision and trade.
5. **One PR per task**, tests included; deploy only after 15:30 IST; no
   mid-session deploys; each task has a rollback flag for one week.
6. **The lab and paper share code**: every pricing/sizing helper lands in a pure
   module used by both (`lib/fno/`, `services/paper_trading/models.py`).

---

## 3. Architecture of the change

```
instruments() (public endpoint, every 15 min max)
      │
      ▼
InstrumentMaster ──────────────► ContractRoller (08:45, 15:36 expiry day)
  nearest expiry >= today            │  unregister/subscribe options, futures
  lot/tick/freeze (Phase 1)          │  publish expiry, reset baselines
      │                              ▼
      │                        TokenRegistry + TickStore
      │                              │
      ▼                              ▼
market-data producer ──► data:options_live:{SYM}:{EXP}  ──COPY──► legacy alias
                          data:options_agg (expiry, dte, iv_units)
      │
      ▼
consumers: analysis worker (alias→keyed), paper (position.expiry keyed),
           volatility engine (keyed), notifications (alias, unchanged)
      │
      ▼
Quotes (lib/fno/quotes.py) ──► paper marks/exits/entries, capture columns
      │
      ▼
Risk sizing (R) + decision/ledger fields ──► paper book
      │
      ▼
Settlement provider (official close + exercise STT) ──► ledger, reconciliation
      │
      ▼
Archiver (hot retention + zstd archive + checksum) ──► data/archive
```

---

## 4. Data contracts

### 4.1 Redis

| Key / field | Change | Consumer rule |
|---|---|---|
| `data:options_live:{SYM}:{EXP}` | **new**, hash, same fields | Authoritative; `EXP` = `YYYY-MM-DD` from `options_agg.expiry` |
| `data:options_live:{SYM}` | legacy alias, `COPY` of the keyed hash | Notifications/legacy; deleted in DAT-2 |
| leg JSON: `last_trade_time` | **new**, epoch float from Zerodha `last_trade_time` | Quote age; absent = unknown (treated stale for entry) |
| leg JSON: `bid_qty1`, `ask_qty1` | **new**, depth L0 quantities | Entry requires ≥ order qty |
| leg JSON: `recv_ts` | **new**, epoch when market-data stored the tick | Diagnostic latency |
| `data:options_agg:{SYM}`: `dte_calendar`, `dte_business` | **new** | POP gate, expiry-day logic |
| `data:options_agg:{SYM}`: `iv_units` | **new**, always `"percent"` | Remove dual-scale guessing |
| registry: `chain_expiry`, `chain_expiry_nearest`, `contract_rolls` | **new** | Smoke and ops |
| `data:paper:position...` (JSON) | new fields (§4.4) | Ledger/replay |

`COPY source dest REPLACE` (Redis ≥ 6.2; server is 7.0.15) duplicates the hash
in O(N) metadata work, so the alias costs one command per second per index
instead of a second full HSET.

### 4.2 Parquet capture additions

- `chain/*`: `last_trade_ts`, `bid_qty1`, `ask_qty1`, `recv_ts`.
- `context/*`: `dte_business`, `chain_expiry` (equals `expiry`; kept explicit for
  replay clarity).
- New `data/eod/closes/{YYYY-MM-DD}/{SYMBOL}.json`: raw official-close payload,
  `source`, `fetched_at`, `value`.

All timestamps stored tz-aware ISO (UTC) with exchange timestamps alongside.

### 4.3 Decision record additions

`expiry`, `chain_expiry`, `max_quote_age_s`, `max_spread_ticks`, `risk_unit`,
`max_loss_per_lot`, `lots`, `r_multiple`, `pinn_mode`, `pinn_would_veto`,
`mark_policy`, `config_hash`. `spot` is always the index spot (fix F15).

### 4.4 Position / ledger additions

Position JSON: `mark_policy`, `trigger_streak`, per-leg `current_source`
(`mid|stale|ltp`), per-leg `quote_age_s`, `risk_unit`, `max_loss_per_lot`,
`r_multiple`, `pinn_mode`, `pinn_would_veto`, `settlement_source`,
`settlement_value`, `settlement_charges`, `settled_at`, `config_hash`.

SQLite `trades`: migrate with `PRAGMA table_info` + `ALTER TABLE ADD COLUMN`:
`max_loss`, `risk_unit`, `r_multiple`, `settlement_source`, `settlement_value`,
`settlement_charges`, `mark_policy`, `config_hash`, `entry_spot`.

---

## 5. Task designs

### INT-1 — Daily contract roll

**Problem.** `services/market_data/main.py` registers option tokens once for
`expiry_dates[0]`, and `expiry_dates[0]` can itself be a past expiry because the
instrument dump lists contracts for a while after they expire. Restarts at
arbitrary times are the only roll mechanism; some days never rolled.

**Design.**

- `services/market_data/instruments.py` — `InstrumentMaster`:
  - `refresh()`: `KiteConnect(DUMMY_API_KEY).instruments()` (public endpoint,
    no auth); split `NFO-OPT/BFO-OPT/NFO-FUT/BFO-FUT`; cache DataFrame and
    `fetched_at`; refresh at most every 15 min unless forced.
  - `option_expiries(symbol, today)` → sorted unique expiries `>= today`;
    `futures_expiries(symbol, today)` likewise.
  - `option_rows(symbol, expiry)`, `futures_rows(symbol, expiry)`.
- `services/market_data/contract_roller.py` — `ContractRoller(Thread)`:
  - Wakes at **08:45** every trading day and at **15:36** on an expiry day,
    plus a 10-minute safety check. Uses `ZoneInfo("Asia/Kolkata")` and
    `is_trading_day`.
  - `roll_if_needed(now)`: `target = master.option_expiries(sym, today)[0]`;
    compare with `TickStore.options_aggregate["expiry"]`. If equal, no-op.
  - `_swap(symbol, target)` under `tm._ws_lock`:
    1. old tokens = registry tokens of type OPTION for symbol;
       `tm.unsubscribe(old_tokens, "options")`; `registry.unregister(t)` each.
    2. clear `stock._tick_store.options_live`; reset aggregate fields that are
       chain-derived (`total_*`, PCR, walls, ATM, straddle, net_*_change);
       keep vendor-patched fields until the next Sensibull snapshot.
    3. register new `TokenInfo(..., expiry=target)` (the expiry field is
       currently left unset for options); update `zerodha_ctx["option_chain"]`
       current/next frames; `set_options_expiry(target)`;
       update `shared.app_ctx.stockExpires`.
    4. futures: register **current and next** tokens (next is currently in
       `futures_mdata` but never registered, so `data:futures_live.next` is
       permanently empty); re-register on futures roll.
    5. subscribe: if index spot is known, `tm.subscribe_options_for_symbol`;
       else defer to the next index tick (`_last_atm.pop(symbol)` and let the
       existing 09:15 path subscribe).
    6. publish `chain_expiry` and `contract_rolls` to the registry; INFO log
       and Telegram one-line summary.
  - Startup path uses the same `master.option_expiries(...)[0]` (never
    `expiry_dates[0]`). A mid-session restart therefore lands on the correct
    contract immediately.
  - A swap is permitted inside 09:15–15:30 only when the currently registered
    expiry is **in the past** (the stale-chain incident); normal rolls happen
    pre-open or post-close.
- Old keyed hash `data:options_live:{SYM}:{oldexp}` is deleted at the next 08:45
  roll (after settlement), never immediately.

**Tests.** Unit: past-expiry dump selects `>= today`; `_swap` unsubscribes old
and subscribes new; idempotent second call; futures current+next registered;
no spot → deferred subscription. Integration with fake manager/registry.
Smoke: `chain_expiry >= today`; after 15:40 on an expiry day `> today`.

**Acceptance.** Zero stale-expiry days across the next four expiries
(NIFTY Tue, SENSEX Thu, BANKNIFTY monthly). `contract_rolls` increments exactly
once per expiry per index.

**Rollback flag.** `CONTRACT_ROLLER_ENABLED=0` restores startup-only behaviour.

---

### INT-2 — Expiry-keyed option prices

**Problem.** Keys are `{strike}_{CE|PE}`. Entry pricing and MTM read by strike
only; `select_expiry` can pick a non-nearest expiry; nothing compares
`position.expiry` with the chain expiry. A position can be priced from the wrong
contract with no error.

**Design.**

- Producer (`snapshot_publisher._publish_options`): write
  `data:options_live:{SYM}:{EXP}` and mirror to the legacy alias with
  `COPY ... REPLACE`. `EXP` comes from `TickStore.options_aggregate["expiry"]`
  (published in `options_agg`).
- Helpers:
  - `services/paper_trading/models.py::options_live_key(symbol, expiry=None)` →
    keyed when `expiry` else legacy.
  - `services/common/stock_loader.py`: after `load_options_agg_from_redis`
    (already called first in the worker), read the keyed hash for
    `agg["expiry"]`; fall back to legacy only if the keyed hash is absent.
- Consumers updated to pass the position's expiry:
  `engine.update_leg_premiums`, `evaluate_position`, `compute_exit_fills`,
  `main.close_invalid_structures`, `square_off_stale_intraday`, `_close_at_market`,
  `strategy_builder.fetch_tick`, `fetch_strike_gap`; volatility engine
  `comparator.build_strikes_data` reads the keyed hash for the chain expiry.
  Notification helpers and `lib/notification/commands/*` keep the alias.
- Builder guard: resolve the expiry first, then read
  `data:options_agg:{SYM}.expiry`; if `resolved != chain_expiry` →
  `_reject("no_live_chain_for_expiry")`. Also reject when the keyed hash is
  missing (never fall back to LTP from another expiry).
- Engine guard: if a leg's keyed tick is missing, keep the last mark and
  **skip exit evaluation** for that cycle (flags `missing_leg_tick`), rather
  than marking at an old LTP. If missing for `MISSING_LEG_MAX_S` (default 120),
  alert `degraded_position` and continue.
- `tools/options_backtest/context.py` and `tests/e2e/sim/harness.py` seed both
  keyed and legacy keys so replay/tests exercise the real path.
- Delete the legacy alias when DAT-2 lands; until then it is documented as
  read-only compatibility.

**Tests.** Contract test (schema + keys) with the real publisher against
fakeredis; mismatch-expiry builder rejection; engine skips on missing keyed leg;
replay of a captured day with the keyed layout reproduces live P&L.

**Acceptance.** A test day where `position.expiry != chain expiry` produces a
rejection, not a trade. No consumer reads `data:options_live:{SYM}` by strike
without an explicit expiry (grep allowlist: notification helpers only).

**Rollback flag.** `OPTIONS_KEYED_CHAIN=0` makes the producer write only the
legacy alias and consumers fall back; data remains readable both ways.

---

### INT-3 — Archive, never prune

**Problem.** `chain_recorder.prune_old` deletes the only intraday options
history after 180 days; `result_recorder` deletes analysis results after 30
days; `decision_recorder` deletes decisions after 90 days.

**Design.**

- `lib/archive.py`: `archive_day(src_root, day, dest_root)`:
  1. collect files for the day across tiers (`chain/{SYM}/{day}`,
     `context/...`, `futures/...`, `index/{day}`);
  2. write `{dest}/{YYYY-MM}/{day}.tar.zst` (deterministic order, sorted paths);
  3. compute sha256 of the tar and count rows per file from parquet metadata;
  4. write `{dest}/{YYYY-MM}/{day}.manifest.json` with file list, sizes, row
     counts, sha256;
  5. verify by reading the tar index back (`tarfile`), **only then** delete the
     source directories.
- `scripts/archive_data.py`: CLI `--root data/options_history --keep-days 180
  [--dry-run]`; same for `data/analysis_history` (keep 365) and
  `data/paper_decisions` (keep 730). Refuses to run on today's date, on a
  manifest mismatch, or when free disk < 10 GB (logs and exits non-zero).
- Recorders: replace `shutil.rmtree` with a call to the archiver; if archiving
  fails, keep data and log ERROR (never delete unarchived data).
- Deployment: `stockanalysis-archive.service` + `.timer` (daily 17:00, after
  capture flush). **`scripts/deploy.py` currently syncs only
  `configs/stockanalysis*.service`** — extend it to sync `*.timer` as well
  (small, tested change), or link the timer once with
  `sudo -n systemctl link`.
- Off-box copy is OPS-2; the archiver only guarantees local durability.

**Tests.** Archive a synthetic day; tamper with a file → manifest mismatch →
no delete; restore extracts byte-identical parquet; row counts match;
`--dry-run` writes nothing.

**Acceptance.** On the real box, archive 2026-11-25, verify checksum and row
counts, delete, restore to a temp dir, compare. No deletion path remains in the
recorders.

---

### INT-4 — Quote quality, mid marks, touch fills

**Problem.** MTM uses LTP; exits fill at the touch; entry checks only aggregate
freshness; `last_trade_time` is parsed and dropped. Stops/targets can fire on
stale prints in illiquid wings.

**Design.** New pure module `lib/fno/quotes.py`:

```python
@dataclass(frozen=True)
class LegQuote:
    bid: float | None
    ask: float | None
    bid_qty: int
    ask_qty: int
    last: float
    last_trade_ts: float | None
    recv_ts: float
    tick_size: float

    @property
    def two_sided(self) -> bool: ...
    @property
    def mid(self) -> float | None: ...
    @property
    def spread_ticks(self) -> float | None: ...
    def age_s(self, now) -> float: ...
    def valid(self, now, max_age_s, max_spread_ticks, min_qty=0) -> bool: ...
```

Policies (constants in `conventions.py`, env-overridable):

| Use | Max age | Max spread | Size |
|---|---|---|---|
| Entry | 10 s | max(2 ticks, 2.5 % of mid) | top size ≥ order qty |
| Mark | 60 s | max(5 ticks, 10 % of mid) | — |
| Stale hold | 120 s after last valid mark | — | flagged `stale` |

- TickStore: store `last_trade_time` (epoch), `bid_qty1`, `ask_qty1`, `recv_ts`.
  Publisher serialises them (contract schema updated).
- Paper engine:
  - `update_leg_premiums` becomes `update_leg_quotes`: set `current_premium` to
    the valid mid; set `current_source`; retain the last valid mark up to 120 s
    flagged; otherwise return `miss` and skip the cycle.
  - **Stop-loss is evaluated on the liquidation debit** (long legs at bid, short
    legs at ask, plus exit costs); target on mid. Both require
    `trigger_streak >= 2` consecutive valid cycles (persisted on the position).
  - Exit fills stay at the touch (buy ask / sell bid) with the existing cost
    model.
  - Entry: all legs must pass the entry policy; `get_fill_price` uses the touch
    and rejects `wide_spread`, `stale_quote`, `insufficient_depth`.
  - Every position records `mark_policy` (`mid_v1`) so P&L is not compared
    across the change.
- Capture writes the new columns for all legs.
- Replay uses the recorded bid/ask and timestamps, so it reproduces the same
  marks and triggers.

**Tests.** Property tests for crossed/locked/zero-bid/stale/wide quotes; SL
trigger needs two cycles; a stale wing cannot trigger an exit; entry rejects
thin depth; replay of 5 captured days shows the exit differences (reviewed, not
just accepted).

**Acceptance.** No exit in replay or live is attributed to a leg whose quote
failed the mark policy at trigger time (audit over positions/decisions).

**Rollback flag.** `PAPER_MARK_POLICY=ltp` restores the old marks for one week.

---

### INT-5 — Expiry settlement and exercise costs

**Problem.** Settlement uses the latest spot (possibly hours later), books no
costs, and ignores STT on exercised ITM long legs.

**Design.**

- `lib/market/closes.py` — `ClosingIndexProvider.get(symbol, date)`:
  1. **Official close**: NSE `api/allIndices` for NIFTY/BANKNIFTY (cookie
     warm-up via `nse/nse_utils.py`), BSE index API for SENSEX. Retries at
     15:35, 15:45, 16:00, 16:30 with 5 s timeouts; raw payload persisted to
     `data/eod/closes/{date}/{SYM}.json` with `source`, `fetched_at`, `value`.
  2. **Next-session previous close**: Zerodha index tick `ohlc.close` on the next
     trading day (the previous official close), used when settling after a
     restart.
  3. **Last captured tick** at/after 15:29:30, flagged `LAST_TICK` (explicitly
     an estimate).
- Settlement timing: `is_past_expiry` still detects 15:30, but
  `settle_expired_positions` only settles when the provider returns a value;
  before that it retries. At 16:30 it falls back to the last tick and records
  `settlement_source=LAST_TICK`.
- Charges: exercise STT = 0.125 % × intrinsic × qty on **long** legs that
  finish ITM (cash-settled index options are automatically exercised); no
  brokerage/stamp on settlement; rate lives in `configs/charges.yaml` (INT-7)
  with an effective date. Store `settlement_charges`.
- Reconciliation: at 17:30, any position settled with `LAST_TICK` whose official
  close is now available gets an appended `ADJUSTMENT_EXPIRY_CLOSE` ledger entry
  with the P&L delta (idempotent by position id + date). Trades are never
  rewritten.

**Tests.** Golden expiry-day case (official close ≠ last tick); provider source
order and fallback; exercise STT math; adjustment idempotence; DTE 0 position
left open past 15:30 settles exactly once.

**Acceptance.** Ledger rows show `settlement_source`, `settlement_value`, and a
non-zero `settlement_charges` only for ITM long legs; reconciliation finds zero
unexplained differences.

---

### INT-6 — Small correctness fixes

- `options_agg` publishes `dte_calendar` and `dte_business` (market-data,
  from expiry and `is_trading_day`). The POP gate reads `dte_business`; if
  absent, it refuses to run (`pop_gate_no_dte`) instead of assuming 1 day.
  Default remains disabled (`PAPER_MIN_POP=0`).
- Sensibull adapter normalises `atm_iv` to percent and publishes
  `iv_units="percent"`; remove dual-scale branches from consumers one at a time
  (keep tolerant parsing until Phase 2).
- Decision record `spot` is the index spot (`data:tick:{SYM}.last_price`), not
  the ATM strike, for every rejection path.
- Tests for each.

---

### INT-7 — Conventions and reference data (Phase 0 slice)

- `lib/fno/conventions.py`: `RISK_FREE` (single definition, default 6.5 %, env
  override), `DELTA_YEAR_DAYS = 365`, `to_decimal/to_percent` for IV, tick size
  per symbol, `calendar_tau(now, expiry)`, `calendar_dte`, placeholders for
  business time (Phase 2). Lot/freeze sizes are looked up from the instrument
  master (Phase 0: market-data process; paper keeps SPAN instruments).
- Delete `INDEX_LOT_SIZES` (unused, stale) and make
  `tools/options_backtest.DEFAULT_LOT_SIZES` import from conventions as an
  explicitly labelled fallback; DAT-1 replaces it with point-in-time snapshots.
- `configs/charges.yaml`: brokerage, STT (premium and exercise), exchange
  charges per exchange, stamp duty, SEBI fee, GST, with `effective_from`.
  `compute_transaction_costs` takes rates from it (defaults unchanged).
- CI test: only one definition of each rate (grep for `0.065`, `0.07`, `0.00125`
  outside conventions/charges fails), and `option_math`, comparator and paper all
  import the same source.

---

### INT-8 — PINN to shadow

**Problem.** A single 2026-10-01 BANKNIFTY model vetoes entries on z < 0.5, and
its inputs (LTP-inverted IV, spot vs forward, calendar τ, EOD training surface)
do not match how it is consumed. In one week it suppressed 270 entries on
essentially zero z.

**Design.**

- `PAPER_PINN_MODE=shadow|enforce` (default `shadow`).
  - `shadow`: compute z as today; record `pinn_z`, `pinn_would_veto` (z < 0.5)
    and a daily counter; never block. PINN-sourced `pinn:signals` rows are
    recorded as `action="shadow_signal"`, `reason="pinn_shadow"` and not opened.
  - `enforce`: previous behaviour (kept for the Phase 2 benchmark decision).
- Decision record gains `pinn_mode`, `pinn_would_veto`.
- The volatility-engine inference loop keeps running (it feeds the z cache) but
  consumes no capital decisions.

**Tests.** Shadow mode never suppresses and never opens PINN-sourced trades;
records the would-veto flag; `enforce` reproduces current behaviour.

**Acceptance.** Daily report shows `pinn_would_veto` counts; zero rejections
with reason `pinn_suppressed`.

**Decision D16 (recommended): shadow.**

---

### INT-9 — Size by max loss (R)

**Problem.** Lots = floor(capital × strategy % / margin_per_lot). Risk is a
margin fraction (condor 8 %, spread 5 %), unrelated to the loss the structure can
take.

**Design.**

- `PAPER_RISK_UNIT_PCT=0.01` → R = 1 % of capital. `PAPER_OVER_RISK_UNIT_MAX=1.25`
  allows a single lot whose max loss exceeds R by up to 25 %, flagged
  `over_risk_unit`; above that, reject `risk_unit_exceeded`.
- New pure helper `models.max_loss_per_lot(legs, lot_size, credit_per_unit)`:

  ```
  width = max over CE/PE of (long_far − short_near)   # 0 if unhedged → None
  max_loss_per_lot = width × lot_size − credit_per_unit × lot_size
  ```

  `engine.compute_max_loss` becomes a wrapper over it.
- `build_position` order: legs → fills → lot size → SPAN per lot →
  `max_loss_per_lot` → `lots_risk = floor(R / max_loss_per_lot)` → `lots_margin
  = floor(headroom / margin_per_lot)` → `lots = min(...)`; 0 → reject. Existing
  `credit_exceeds_width` check stays first.
- Remove `RISK_PCT` margin table; remove `STRANGLE`/`NAKED_*` from the routable
  set (router already only emits IC/CREDIT_SPREAD).
- Record `risk_unit`, `max_loss_per_lot`, `r_multiple = max_loss_total / R`,
  `lots`, `margin_per_lot`.

**Examples.**

| Structure | Width | Lot | Credit/lot | Max loss/lot | Lots at R = ₹10k |
|---|---|---|---|---|---|
| NIFTY IC (walls ±2 strikes) | 100 | 75 | ₹3,000 | ₹4,500 | 2 |
| BANKNIFTY S-A spread | 500 | 35 | ₹5,478 | ₹12,022 | 0 → reject (1.2R) |

To trade S-A under a 1 % cap its wing must be ≤ ~430 points; if D18 allows the
1.25R exception, 1 lot is admitted and flagged.

**Tests.** Property: max loss ≤ R or flagged ≤ 1.25R; zero lots rejected;
margin cap still binds when smaller; R recorded.

**Rollback flag.** `PAPER_RISK_MODE=margin` restores the old sizing for one
week.

---

### INT-10 — Watchdog to enforce

Already deployed in `observe` (`ada16e7`). Checklist:

1. One full session with `ws_watchdog_state` transitioning only
   `closed → normal`, `ws1/ws2_watchdog_reconnects` = 0, tick ages present and
   < 30 s, no `would_reconnect` decisions during normal trading, smoke
   `ws_ticks` green in session.
2. Set `Environment=WS_WATCHDOG_MODE=enforce` in
   `configs/stockanalysis-market-data.service`, commit, deploy after 15:30,
   restart market-data.
3. Next session: still zero reconnects; deliberately test on a paper day by
   pausing the tick processor? No — do not inject faults in production. Use the
   integration tests for the action path; production verification is passive.
4. Keep `observe` documented as the fallback (`WS_WATCHDOG_ENABLED=0` disables).

---

## 6. Parallel tracks (same two weeks)

### OPS-1 — UPS and clean shutdown

- Load measured first (box + router). Target ≥ 15 min runtime at 60 % load.
- Line-interactive UPS with USB monitoring; `nut` (`upsmon`) triggers a graceful
  shutdown at 20 % battery or 5 min remaining; Redis `SAVE` runs on shutdown.
- Acceptance: pull mains → services stop cleanly within 2 minutes of the
  trigger, box restarts and all 11 units are active; Redis RDB intact.

### OPS-2 — Off-box backups and restore drill

- Nightly 19:00 systemd timer: `rsync -a --checksum` of
  `data/options_history` (or `data/archive`), `data/analysis_history`,
  `data/paper_decisions`, `data/*.db`, `data/models`, `data/pinn_models`,
  `configs`, to a second machine (home Mac over Tailscale/LAN or an encrypted
  cloud bucket via rclone). `.env` encrypted, never plain.
- Retention: 14 daily, 8 weekly, 12 monthly.
- Monthly restore drill: restore one capture day, the ledger, and a model into a
  clean directory; verify manifests/row counts; record the result in the plan.
- Prerequisite: extend `deploy.py` to sync timers (also needed by INT-3).

### OPS-3 — External dead-man heartbeat

- healthchecks.io (or self-hosted) checks: `market-data` pings every 30 s with
  the same loop as the heartbeat; `paper-trading` pings every 3 s cycle (or
  60 s); grace 5 min. Down alerts to email + phone; recovery notification.
- Acceptance: stop market-data with your go-ahead → alert inside grace; restart
  → recovery notice.

### STR-0 — Frozen-rule shadow ledger

- `tools/shadow/` (new): loads a capture day, runs the frozen S-A rule
  (BANKNIFTY up ≥ 0.15 % at 09:45 → sell call spread at 0.5×/0.25× straddle,
  65 % target, 1× stop, 14:00 exit) using the lab's structure/simulate code, and
  appends rows to `data/shadow/s_a.parquet`: date, trigger, strikes, credit,
  exits, P&L, R, config_hash.
- Systemd timer 17:15; Telegram summary (trades added, forward totals, distance
  to the 30-trade gate).
- Parity check: replaying 2026-11-25..12-11 reproduces the lab's 5 trades and
  +₹10,049 (tolerance ₹1) before forward rows are trusted.

---

## 7. Execution plan

One PR per task, deployed only after 15:30. Order is dependency-driven:
conventions and instruments first, then keys/roll, then quotes, then sizing,
settlement, archive. Each PR keeps its rollback flag for a week.

| Day | PR | Tasks | Deploy |
|---|---|---|---|
| W1 Mon | 1 | INT-7 conventions/charges, INT-6 small fixes | after 15:30 |
| W1 Tue | 2 | INT-1a `InstrumentMaster` + startup nearest expiry; futures current+next registration | after 15:30 |
| W1 Wed | 3 | INT-2 keyed producer + alias + consumer migration (+ contract docs) | after 15:30 |
| W1 Thu | 4 | INT-1b `ContractRoller` (08:45 / 15:36) | after 15:30 |
| W1 Fri | 5 | INT-4a quotes module, TickStore/publisher/capture fields | after 15:30 |
| W2 Mon | 6 | INT-4b paper marks, liquidation-based SL, entry quote gates | after 15:30 |
| W2 Tue | 7 | INT-9 sizing by R, INT-8 PINN shadow | after 15:30 |
| W2 Wed | 8 | INT-5 official-close provider, settlement, exercise STT | after 15:30 |
| W2 Thu | 9 | INT-3 archiver + timers + deploy timer sync | after 15:30 |
| W2 Thu | 10 | OPS-2 backup timer, OPS-3 heartbeat, STR-0 shadow | after 15:30 |
| W2 Fri | 11 | Smoke additions, docs, `ws_ticks` in-session run; watchdog enforce | after 15:30 |
| W2 Fri | — | G0 session verification (next trading day) | — |

OPS-1 (UPS) is physical and runs in parallel; it needs owner action.

Freeze window: no deploys 09:00–15:35. Wednesday W1 is a NIFTY expiry day at
that time; if the roll lands before 15:36, verify manually that evening.

---

## 8. Verification — gate G0

Run on the first full session after W2, plus the preceding replay:

| # | Check | Method |
|---|---|---|
| 1 | Chain expiry is the nearest non-expired exchange expiry | `chain_expiry >= today`; on expiry day after 15:40 `> today`; registry `contract_rolls` |
| 2 | No stale-expiry day across 4 expiries | Daily manifest + `options_agg.expiry` audit |
| 3 | Every position/decision priced from its own expiry | No `no_live_chain_for_expiry` needed; audit trail shows matching keys |
| 4 | Marks are mids with valid quotes | Positions record `mark_policy=mid_v1`; zero exits with a stale leg at trigger |
| 5 | Max loss ≤ R (or flagged ≤ 1.25R) | Decision + ledger audit (`r_multiple`) |
| 6 | Settlement source and charges correct | Golden expiry test; ledger `settlement_*`; reconciliation zero breaks |
| 7 | Nothing deleted unarchived | Archive manifests; restore drill passes |
| 8 | PINN never blocks or opens | Zero `pinn_suppressed`; would-veto counts present |
| 9 | Watchdog enforce clean | `ws1/ws2_watchdog_reconnects=0`; smoke `ws_ticks` green in session |
| 10 | Replay matches live | Replay of the G0 day matches live trades within ₹1 after marks/settlement |
| 11 | Full suite | `make test-layers` green; `make smoke` 30/30 + in-session checks |

G0 is declared when all eleven pass; only then does Phase 1 work start in
earnest (DAT-5 backfill may already be running).

---

## 9. Rollback

| Change | Flag | Effect |
|---|---|---|
| Keyed options keys | `OPTIONS_KEYED_CHAIN=0` | Producer writes legacy only; consumers fall back |
| Contract roller | `CONTRACT_ROLLER_ENABLED=0` | Startup-only selection (nearest ≥ today still correct at restart) |
| Mid marks | `PAPER_MARK_POLICY=ltp` | Old LTP marks and triggers |
| R sizing | `PAPER_RISK_MODE=margin` | Old margin × RISK_PCT sizing |
| PINN shadow | `PAPER_PINN_MODE=enforce` | Old veto/source behaviour |
| Watchdog enforce | `WS_WATCHDOG_MODE=observe` | Observe only |
| Settlement provider | `SETTLEMENT_SOURCE=last_tick` | Legacy spot settlement |

Flags are read at start-up; each has a test proving the old path works.

---

## 10. Risks and mitigations

| Risk | Mitigation |
|---|---|
| Key migration breaks a consumer | Alias via `COPY`; fallbacks for one release; contract tests run the real publisher; grep allowlist |
| Roll causes a mid-session chain swap | Swaps only pre-open/post-close, except a stale past-expiry chain (which is strictly better); single lock with reconnects |
| Mid marks change results vs the past week | `mark_policy` recorded; no cross-comparison; replay 5 days and review exit diffs before deploy |
| Sizing change stops most trades | Expected (BANKNIFTY S-A is 1.2R); decision records show why; D18 decides the exception |
| Official close unavailable | Provider fallback chain; `LAST_TICK` flagged and reconciled with an adjustment entry |
| Archive corrupts history | Verify before delete; keep hot data on failure; restore drill |
| Timer units not deployed | Extend `deploy.py`; verify `systemctl list-timers` after deploy |
| Two changes confound measurement | One PR per task; deploy windows; flags; the control arm is sized but otherwise unchanged |

---

## 11. Owner decisions for Phase 0

| # | Decision | Options | Recommendation |
|---|---|---|---|
| D15 | Quote thresholds | stricter / looser / configurable | Entry 10 s and max(2 ticks, 2.5 %); mark 60 s and max(5 ticks, 10 %); flags for one week |
| D16 | PINN during Phase 0 | off / shadow / enforce | **shadow** (record, never act) |
| D17 | Settlement source order and exercise STT | official close → next-day prev close → last tick; 0.125 % on ITM long legs | As designed; confirm rates with the CA and encode in `charges.yaml` |
| D18 | Over-R single lots | reject / allow ≤ 1.25R flagged | Allow ≤ 1.25R flagged for shadow/paper only; never for live |
| D19 | Off-box backup destination | second Mac / cloud bucket / both | Both if cheap; at least one off-site; encrypted |
| D10 (revised) | Retire the composite | now / at STR-7 | **Keep as a control arm through Phase 3**, sized by R; retire at STR-7 |

---

## 12. Definition of done (Phase 0)

- All ten INT tasks merged, each with tests and its rollback flag.
- OPS-1..3 and STR-0 operating; G0 table (§8) all green.
- `docs/options-data-capture.md`, `.kilo/skills/options-data-contract/SKILL.md`,
  `docs/PAPER_TRADING_DESIGN.md` and the programme plan updated with the new
  keys, fields, flags and retention policy.
- The weekly scorecard (§16 of the roadmap) reports data, pricing, risk and
  governance KPIs from the first G0 week.
