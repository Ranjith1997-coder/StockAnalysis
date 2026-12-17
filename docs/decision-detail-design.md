# Decision detail — expandable decision criteria (design)

Status: **DD-1 capture + DD-2 API/UI implemented** (2026-12-17; deploy after close) · Scope: UI-0 Decisions screen
deep-dive. Every row (entry or rejection) expands inline to show **which
criteria** evaluated, their observed values vs thresholds, and the context that
produced the outcome.

Related: [`ui-design.md`](./ui-design.md) §6.4 (Decisions), `paper_trading`
decision recorder (`services/paper_trading/decision_recorder.py`), gate/filter
logic (`services/paper_trading/main.py`, `signal_router.py`) and the structure
builder (`strategy_builder.py`).

---

## 1. The problem

Today a decision row has a single `reason` code (`stale_quote`,
`risk_unit_exceeded`, `duplicate_position`, …) plus a handful of fields
(`spot`, `lots`, `pinn_z`, `r_multiple`, …). When a trade is created or
rejected the operator asks:

- **Why this trade?** which signal fired, which setup conditions were met, what
  score/weights produced it, what structure was chosen (strikes/expiry), why
  these lots and this R, what fills/credit/margin resulted.
- **Why rejected?** which exact check failed, what value was observed and what
  threshold it missed (e.g. quote age 14.2 s vs limit 10 s), and which checks
  had already passed before it.

The current record cannot answer either question: it stores only the final
reason code and a few scalar fields. The data needed mostly exists at decision
time (quote ages/spreads/sizes, sizing math, walls, PINN z, conditions) but is
never persisted as a structured trace.

**Goal:** every decision carries a self-contained, versioned **decision trace**
that the UI can render as an expandable breakdown; old rows without a trace
degrade gracefully (show what exists + "detail not captured for this decision").

---

## 2. Where "criteria" come from (the decision pipeline)

Ordered stages; a rejection stops the pipeline at the first failing stage and
marks later stages `skipped`.

| # | Stage | What is evaluated | Existing code | Outcome codes |
|---|---|---|---|---|
| 0 | **Signal & setup** | analyser output that produced the signal: setup conditions (RANGE_BOUND 6 checks with `conditions_detail` + `triggers`), PINN fair-vs-live IV, CONFLUENCE layers, score/level, direction | analysis worker → `analysis:results`; `parse_analysis_result` / `parse_pinn_signal` | (signal exists) |
| 1 | **Entry gate** | trading day, 09:20–15:00 window, `options_agg` age ≤ limit, Sensibull fetch age ≤ limit, expiry-day cutoff | `check_entry_gate` (main.py) | `not_trading_day`, `outside_entry_window`, `stale_options_agg`, `stale_sensibull` |
| 2 | **Portfolio filters** | cooldown per (symbol, strategy), max open positions, duplicate (symbol, strategy), portfolio margin cap, daily loss limit, correlated naked cap | `check_entry_filters` (signal_router.py) | `cooldown_active`, `max_positions_reached`, `duplicate_position`, `portfolio_margin_exceeded`, `daily_loss_limit_hit`, `correlated_naked_cap_hit` |
| 3 | **PINN confirmation** | PINN z vs 0.5/1.0 thresholds; mode (`shadow` records only; `enforce` suppresses); PINN-sourced signals in shadow | `_handle_entry_signal` + `get_pinn_confirmation` | `pinn_suppressed` (enforce), `pinn_shadow` |
| 4 | **Structure & expiry** | resolved expiry, chain expiry present + equals resolved expiry, expiry-day cutoff, POP gate (`dte_business`, widened strikes), wall/strike selection, strike gap, lot size, SPAN margin availability | `build_position` (strategy_builder.py) | `no_expiry`, `no_expiry`/`no_chain_expiry`, `no_live_chain_for_expiry`, `expiry_cutoff`, `pop_gate_no_dte`, `no_strikes`, `no_lot_size`, `span_unavailable` |
| 5 | **Quote quality & greeks** | per-leg tick present, two-sided bid/ask, `recv_ts` age ≤ 10 s, spread ≤ max(2 ticks, 2.5 %), greeks/IV present (strict entry gate policy) | `build_position` | `illiquid_strike`, `no_quote`, `stale_quote`, `wide_spread`, `no_price`, `no_greeks` |
| 6 | **Sizing & risk (R)** | gross fill credit, width, max loss/lot, R = 1 % capital, lots_risk = floor(R / max loss), over-R exception ≤ 1.25R, margin lots, headroom cap, lot size, depth ≥ order qty | `build_position` + `compute_lots_by_risk` | `unhedged_structure`, `credit_exceeds_width`, `risk_unit_exceeded`, `insufficient_capital`, `insufficient_depth`, `credit_exceeds_width` |
| 7 | **Execution & costs** | fills (bid for sells / ask for buys), entry costs, net credit, margin blocked, portfolio margin re-check, position persisted, `config_versions` | `build_position`, `_handle_entry_signal` | `portfolio_margin_exceeded_with_new` |

Also record **why** a stage was `skipped` ("not evaluated — pipeline stopped at
stage 5: stale_quote").

### 2.1 Signal provenance (stage 0) — what the analyser already has

`OptionSellerCompositeAnalyser` already stores in the setup dict:
`conditions_met` (int of 6), `conditions_detail` (names), `triggers`
(condition → metric string), `setup_type`, `put_wall_strike`,
`call_wall_strike`, `iv_percentile`. The router currently drops them when
building `EntrySignal`. Change: copy a compact `criteria` dict into
`signal.signal_context["criteria"]`:

```json
{
  "conditions_met": 6, "conditions_total": 6,
  "conditions_detail": ["IV_ELEVATED", "OI_WALLS", "NO_VOL_BREAKOUT",
                        "NO_FUTURES_PUSH", "MAX_PAIN_NEAR", "POSITIVE_GEX"],
  "triggers": {"IV_ELEVATED": "IVP=82 ≥ 50", "MAX_PAIN_NEAR": "max_pain 25600 (0.3%)"},
  "setup_type": "IRON_CONDOR", "iv_percentile": 82.0
}
```

For CONFLUENCE signals attach the contributing layers/score; for PINN signals
attach `fair_iv`, `live_iv`, `overpriced_type` (already in `signal_context`)
and the expiry. If the composite shape changes, the trace stores it verbatim
(`signal_context`) and the UI tolerates missing keys.

---

## 3. Data model: DecisionTrace v1

One JSON document per decision (stored as `detail_json` TEXT in
`paper_decisions` parquet, target ≤ 12 KB; cap/truncate lists at 64 items).

```json
{
  "trace_version": 1,
  "decision_id": "20261217-112857-7f3a9c21",
  "outcome": "rejected",                      // "entry" | "rejected"
  "reason": "stale_quote",                    // same as the row's reason column
  "summary": "Rejected at Quote quality: 24000 PE (SELL) quote is 14.2s old (limit 10s)",
  "pipeline": "paper_trading.build_position",
  "ts": "2026-12-17T11:28:57+05:30",
  "config_versions": {"weights": null, "paper": null},
  "stages": [
    {"id": "signal", "label": "Signal & setup", "status": "pass", "checks": [
      {"id": "source", "label": "Source", "status": "info", "observed": "RANGE_BOUND_SETUP"},
      {"id": "setup_conditions", "label": "RANGE_BOUND conditions", "status": "pass",
       "observed": "6/6", "threshold": ">= 5",
       "detail": {"conditions_detail": ["..."], "triggers": {"...": "..."}}},
      {"id": "score", "label": "Signal score", "status": "info", "observed": 118.0}
    ]},
    {"id": "gate", "label": "Entry gate", "status": "pass", "checks": [
      {"id": "trading_day", "status": "pass", "observed": true},
      {"id": "entry_window", "status": "pass", "observed": "11:28", "threshold": "09:20-15:00"},
      {"id": "options_agg_age", "status": "pass", "observed": 1.2, "threshold": 10, "unit": "s"},
      {"id": "sensibull_age", "status": "pass", "observed": 240, "threshold": 1800, "unit": "s"}
    ]},
    {"id": "filters", "label": "Portfolio filters", "status": "pass", "checks": [
      {"id": "cooldown", "status": "pass"},
      {"id": "max_positions", "status": "pass", "observed": 1, "threshold": 6},
      {"id": "duplicate", "status": "pass", "observed": "none"},
      {"id": "margin", "status": "pass", "observed": 51000, "threshold": 400000},
      {"id": "daily_loss", "status": "pass", "observed": 0, "threshold": -30000},
      {"id": "naked_cap", "status": "skip", "note": "defined-risk strategy"}
    ]},
    {"id": "pinn", "label": "PINN confirmation", "status": "pass", "checks": [
      {"id": "pinn_z", "status": "pass", "observed": -0.08, "threshold": {"suppress_below": 0.5, "boost_above": 1.0},
       "note": "shadow mode; would veto: no"}
    ]},
    {"id": "structure", "label": "Structure & expiry", "status": "pass", "checks": [
      {"id": "expiry", "status": "pass", "observed": "2026-12-22"},
      {"id": "chain_expiry", "status": "pass", "observed": "2026-12-22"},
      {"id": "pop_gate", "status": "skip", "note": "disabled (min_pop=0)"},
      {"id": "walls", "status": "info", "observed": {"put": 24000, "call": 25000}},
      {"id": "legs", "status": "info", "observed": [
        {"strike": 24000, "type": "PE", "side": "SELL"},
        {"strike": 23900, "type": "PE", "side": "BUY"},
        {"strike": 25000, "type": "CE", "side": "SELL"},
        {"strike": 25100, "type": "CE", "side": "BUY"}
      ]}
    ]},
    {"id": "quotes", "label": "Quote quality & greeks", "status": "fail", "checks": [
      {"id": "24000_PE", "label": "24000 PE (SELL)", "status": "fail",
       "reason": "stale_quote",
       "observed": {"bid": 77.5, "ask": 78.5, "mid": 78.0, "spread_ticks": 20,
                    "age_s": 14.2, "bid_qty1": 120, "ask_qty1": 80, "iv": 18.4},
       "threshold": {"age_s": 10, "spread_ticks": 42.5, "min_qty": 150}}
    ]},
    {"id": "sizing", "label": "Sizing & risk (R)", "status": "skipped",
     "note": "not evaluated — stopped at quotes: stale_quote"},
    {"id": "execution", "label": "Execution & costs", "status": "skipped"}
  ],
  "context": {
    "signal": {"strategy": "IRON_CONDOR", "source": "RANGE_BOUND_SETUP",
               "level": "HIGH", "score": 118.0,
               "score_breakdown": {"NEUTRAL:RANGE_BOUND_SETUP": 0.0, "...": "..."},
               "criteria": {"conditions_met": 6, "conditions_detail": ["..."],
                            "triggers": {"...": "..."}}},
    "market": {"spot": 25793.95, "change_pct": 0.31, "chain_expiry": "2026-12-22",
               "expiry": "2026-12-22", "dte_business": 4, "atm_strike": 25750,
               "atm_straddle": 120.0, "atm_iv": 13.5, "live_pcr": 0.9,
               "max_pain": 25600, "put_wall": 24000, "call_wall": 25000},
    "quotes": [{"strike": 24000, "option_type": "PE", "side": "SELL",
                "ltp": 78.0, "bid": 77.5, "ask": 78.5, "spread_ticks": 20,
                "quote_age_s": 14.2, "bid_qty1": 120, "ask_qty1": 80,
                "iv": 18.4, "delta": -0.12, "gamma": 0.0008}],
    "sizing": {"credit_per_unit": 44.6, "entry_credit": 2899.0, "entry_costs": 41.2,
               "width": 100, "max_loss_per_lot": 3601.0, "risk_unit": 10000.0,
               "lots_risk": 2, "lots_margin": 8, "lots": 2, "r_multiple": 0.72,
               "risk_flag": "", "margin_per_lot": 68578.86, "headroom": 600000.0,
               "order_qty": 150, "min_depth": 160},
    "pinn": {"z": -0.08, "mode": "shadow", "would_veto": false}
  }
}
```

Rules:

- `stages` is **ordered** and complete; every stage has `status` in
  `pass | fail | skip | skipped | info`. The first `fail` stage carries the
  `reason`; later stages are `skipped`.
- Every check: `id`, `label` (optional), `status`, and either
  `observed` / `threshold` (numbers with `unit`) or `note`. For failures, the
  UI can render a sentence: **"<label>: observed <observed> vs threshold
  <threshold> (<reason>)"** — the backend also writes `summary` for the row.
- Sizing/execution are filled for entries (and for rejections after sizing,
  e.g. `insufficient_depth` includes computed lots, qty and depth).
- No secrets, no full raw tick dumps; only the fields needed to justify the
  decision.
- `trace_version` allows the UI to evolve rendering without breaking old rows.

### 3.1 Storage changes (decision recorder)

Add columns to `COLUMNS` in `services/paper_trading/decision_recorder.py`:

| Column | Type | Notes |
|---|---|---|
| `decision_id` | string | `YYYYMMDD-HHMMSS-<8 hex>`; unique per decision |
| `detail_json` | string (JSON) | DecisionTrace v1; null when capture wasn't wired (old rows) |
| `config_versions` | string | JSON `{"weights": n, "paper": m}` — null until UI-2 config store |

Parquet files are per day; schema evolution: older files lack the columns;
readers (`get_decisions`) fill `has_detail = False`, `decision_id` falls back to
`f"{date}-{row_index}"`. Hot retention 730 d + archive unchanged.

---

## 4. How the trace is produced (no behaviour change)

The pipeline currently short-circuits on failure. We keep the exact same
decisions and only attach a trace:

1. **`lib/decision_trace.py`** (or `services/paper_trading/trace.py`):
   ```python
   class Trace:
       def __init__(self, decision_id, pipeline): ...
       def stage(self, stage_id, label, status=None) -> Stage
       def check(self, stage_id, check_id, status, *, label=None,
                 observed=None, threshold=None, unit=None, note=None, reason=None)
       def fail(self, stage_id, check_id, reason, **kw)   # sets outcome + summary
       def skip_remaining(self, note)
       def to_dict() -> dict
   ```
   Statuses derived: a stage is `fail` if any check fails, `pass` otherwise,
   `skip`/`skipped` as marked. `summary` built from the failing check (or the
   entry summary).
2. **EntrySignal provenance** — `signal_router.parse_analysis_result` copies
   the setup's `conditions_met`, `conditions_detail`, `triggers`, `setup_type`,
   `iv_percentile` into `signal.signal_context["criteria"]`; CONFLUENCE layer
   details and PINN fair/live IV likewise. No change to signal generation.
3. **Gate / filters** — `check_entry_gate` and `check_entry_filters` are
   refactored to return `(ok, reason, checks)` (or accept an optional `Trace`
   and record each check with observed/threshold: window clock, agg age vs
   limit, sensibull age vs limit, open positions count vs max, margin vs cap,
   daily P&L vs limit). Existing callers ignore extra return values via a thin
   wrapper; tests keep passing.
4. **PINN** — record `z`, mode, thresholds, `would_veto`/`boosted`.
5. **Builder** — `build_position(..., trace=None, details=details)`:
   every `_reject(code)` call records the failing check (which leg, observed
   quote metrics, threshold, observed expiry/values, sizing numbers). At each
   major section (structure, quotes, sizing, execution) record pass checks and
   fill `context` (market snapshot from agg/tick, quotes table from the ticks
   already fetched, sizing math, fills, costs, margin).
6. **Recording** — `_record_decision(..., detail=trace.to_dict())` and
   `record_entry_rejection(..., detail=...)` pass `decision_id` and
   `detail_json` to the recorder. Entry path records the full passing trace.
   The portfolio-margin re-check failure (`portfolio_margin_exceeded_with_new`)
   appends a failed execution-stage check.

**Compatibility:** `detail` is optional everywhere; if the builder crashes
before producing a trace the old fields are still written. All existing reason
codes, rejection counters (`paper:rejections:*`) and ledger behaviour stay
identical — the trace is additive. Tests assert both the old reason and the
trace check observed/threshold.

---

## 5. API

- `GET /api/v1/decisions?...&include_detail=false` (default): each item adds
  `decision_id`, `has_detail`; list stays small.
- `GET /api/v1/decisions/{date}/{decision_id}` → `{ "item": <row>, "detail":
  <DecisionTrace v1 | null> }`. Derives the day file from `date` (validated
  ISO), scans that day's parquet for `decision_id` (fallback: row index for
  legacy rows returns `detail: null`).
- `GET /api/v1/decisions/...` filters unchanged (`action`, `reason`, `symbol`,
  `strategy`, `date`, `limit`).
- Optional: `GET /api/v1/decisions/{date}/{id}/raw` returns the JSON exactly
  for copy/debug.

Errors: 404 unknown id, 422 bad date, 503 file unreadable.

---

## 6. UI design (Decisions screen)

### 6.1 Row interaction

- Each row gets a leading chevron; clicking the row or pressing Enter/Space
  toggles an **inline expanded panel** directly beneath the row (colspan full
  width). Multiple rows may be open; state lives in component + URL hash
  (`#decision=<id>`) so a refresh/deep link reopens it.
- Rejected rows show a compact hint under the reason (`stale_quote — 24000 PE
  quote 14.2s old`); expanded summary sentence appears at the top of the panel.
- Lazy fetch of detail on first expand (`GET …/{date}/{id}`), cached in memory;
  skeleton while loading; failure shows the row fields + "detail unavailable".
- Legacy rows (`has_detail=false`): expand shows current columns in the same
  layout style + an amber note "Detailed criteria were not captured for this
  decision (pre-trace)."

### 6.2 Expanded panel layout

```
┌─────────────────────────────────────────────────────────────────────────────┐
│ ✕ REJECTED · stale_quote    2026-12-17 11:28:57 · NIFTY · IRON_CONDOR      │
│ "Rejected at Quote quality: 24000 PE (SELL) quote is 14.2s old (limit 10s)"│
│ id 20261217-112857-7f3a9c21   source RANGE_BOUND_SETUP   mode intraday     │
├───────────────────────────────┬─────────────────────────────────────────────┤
│ DECISION CRITERIA (pipeline)  │ CONTEXT                                     │
│                               │                                             │
│ ① Signal & setup      PASS    │ Signal                                      │
│   ✓ Source            RANGE_BOUND_SETUP                                     │
│   ✓ RANGE_BOUND 6/6   ≥5      │  conditions_met 6/6 · iv_percentile 82     │
│   i Score 118         HIGH    │  triggers: IVP=82 ≥ 50 · max_pain 0.3% …    │
│                               │                                             │
│ ② Entry gate          PASS    │ Market snapshot                             │
│   ✓ trading day       true    │  spot 25793.95 (+0.31%) · expiry 2026-12-22 │
│   ✓ window            11:28   │  dte 4 · ATM 25750 · straddle 120 · IV 13.5 │
│   ✓ options_agg age   1.2s/10s│  PCR 0.9 · max payne 25600 · walls 24000/25000│
│   ✓ sensibull age     4m/30m  │                                             │
│ ③ Portfolio filters   PASS    │ Leg quotes                                  │
│   ✓ cooldown          —       │  STRIKE SIDE  BID   ASK   SPR   AGE  SIZE  │
│   ✓ max positions     1/6     │  24000  SELL  77.5  78.5  20t   14.2s 120/80 ✗│
│   ✓ duplicate         none    │  23900  BUY   61.5  62.5  20t   1.1s  200   │
│   ✓ margin            51k/400k│  25000  SELL  77.0  78.0  20t   0.9s  180   │
│   ✓ daily loss        0/-30k  │  25100  BUY   54.5  55.5  20t   1.2s  160   │
│ ④ PINN                PASS    │                                             │
│   ✓ z −0.08 (shadow)  ≥0.5    │ Sizing (not evaluated)                      │
│                               │  — stopped at quotes: stale_quote           │
│ ⑤ Structure & expiry  PASS    │                                             │
│   ✓ expiry            12-22   │ [Copy JSON]                                 │
│ ⑥ Quote quality       FAIL ◄  │                                             │
│   ✗ 24000 PE age 14.2s > 10s  │                                             │
│ ⑦ Sizing        SKIPPED       │                                             │
│ ⑧ Execution     SKIPPED       │                                             │
└───────────────────────────────┴─────────────────────────────────────────────┘
```

- **Left column (Decision criteria)** — vertical pipeline list in fixed order.
  Each stage header shows number, label, status pill, and (for failures) the
  reason code. Stage contents are check rows with icon
  (`✓` pass, `✗` fail, `–` skip, `i` info), label, observed value, threshold /
  limit, optional note. Failed checks highlighted (rose border/bg); the first
  failed stage auto-expanded; later stages collapsed with
  "not evaluated — stopped here".
- **Right column (Context)** — stacked cards:
  1. *Signal*: strategy/source/level/score; setup conditions with green ticks
     for met conditions and triggers text; score breakdown bars (weights ×
     multiplier) when available.
  2. *Market snapshot*: spot, change, expiry/chain expiry, DTE, ATM strike,
     straddle, ATM IV, PCR, max pain, walls.
  3. *Leg quotes* table: strike/type/side, ltp, bid, ask, mid, spread ticks,
     quote age, top size, IV/greeks, fill (for entries) — the failing leg row
     highlighted. For entries add a "Fill" column (touch fill vs mid = slippage).
  4. *Sizing & risk* math card: credit/unit, entry credit, costs, width,
     max loss/lot, R unit, lots (risk vs margin), r_multiple, flag, margin,
     headroom, order qty vs depth. Show the formula line:
     `lots = floor(R / max_loss_per_lot) = floor(10000 / 3601) = 2`.
  5. *Execution* (entries): fills, net credit, margin blocked, portfolio margin
     check, position id + link "open position" (jump to Positions tab).
  6. *PINN*: z, mode, would_veto/boosted.
- **Entries** use the same layout with outcome `EXECUTED` (green) and every
  stage `pass`; the summary line reads e.g.
  "Entered IRON_CONDOR 24000/23900 PE + 25000/25100 CE · 2 lots · credit
  ₹2,899 · max loss ₹7,202 = 0.72R".
- **Reason catalogue chips**: in the list/rejections summary, clicking a reason
  chip filters the table; the expanded panel shows the reason code next to the
  human-readable sentence.

### 6.3 Visual rules

- Pass `✓` emerald, fail `✗` rose, skip `–` slate, info `i` sky; colour never
  alone (icons + text).
- Numbers tabular; units included (`14.2 s`, `20 ticks`, `₹10,000`,
  `0.72 R`).
- Long values (lists/triggers) wrap or show first 3 + "show more"; JSON raw
  view behind a toggle.
- Keyboard: Enter/Space toggles; Esc collapses; chevron button has
  `aria-expanded` and `aria-controls`.
- Mobile: expanded panel stacks left/right columns vertically; quotes table
  scrolls horizontally.
- Performance: list stays virtual-free (< 500 rows); detail JSON capped; the
  panel renders only expanded rows.

---

## 7. Reason-code catalogue (label, stage, observed vs threshold shown)

| Code | Stage | UI sentence template |
|---|---|---|
| `not_trading_day` | Entry gate | "Today is not a trading day" |
| `outside_entry_window` | Entry gate | "Signal at {hh:mm} outside entry window {start}–{end}" |
| `stale_options_agg` | Entry gate | "Options aggregate is {age}s old (limit {limit}s)" |
| `stale_sensibull` | Entry gate | "Sensibull fetch is {age}s old (limit {limit}s)" |
| `cooldown_active` | Filters | "Cooldown active for {symbol} {strategy} until {until}" |
| `max_positions_reached` | Filters | "Open positions {n} at max {limit}" |
| `duplicate_position` | Filters | "Already holding {symbol} {strategy} ({position_id})" |
| `portfolio_margin_exceeded` | Filters | "Margin used {used} ≥ cap {cap}" |
| `daily_loss_limit_hit` | Filters | "Day P&L {pnl} ≤ limit {limit}" |
| `correlated_naked_cap_hit` | Filters | "Naked shorts in {direction}: {n} at cap {limit}" |
| `pinn_suppressed` | PINN | "PINN z {z} < {threshold} (enforce mode)" |
| `pinn_shadow` | PINN | "PINN-sourced signal not opened in shadow mode (z {z})" |
| `no_expiry` / `no_chain_expiry` | Structure | "No expiry resolved / chain has no expiry" |
| `no_live_chain_for_expiry` | Structure | "Signal expiry {signal_expiry} ≠ live chain {chain_expiry}" |
| `expiry_cutoff` | Structure | "Expiry-day cutoff {cutoff} passed (now {hh:mm})" |
| `pop_gate_no_dte` | Structure | "POP gate needs dte_business (got {dte})" |
| `no_strikes` | Structure | "Strike ladder empty / gap {gap}" |
| `illiquid_strike` | Quotes | "No tick for {strike}{type}" |
| `no_quote` | Quotes | "{strike}{type} not two-sided (bid {bid}, ask {ask})" |
| `stale_quote` | Quotes | "{strike}{type} quote {age}s old (limit {limit}s)" |
| `wide_spread` | Quotes | "{strike}{type} spread {ticks} ticks > allowed {limit}" |
| `no_price` | Quotes | "{strike}{type} has no executable price" |
| `no_greeks` | Quotes | "{strike}{type} missing IV/greeks" |
| `no_lot_size` | Structure | "Lot size unavailable for {symbol} {expiry}" |
| `span_unavailable` | Structure | "SPAN margin unavailable ({error})" |
| `unhedged_structure` | Sizing | "Short side without hedge — unbounded risk" |
| `credit_exceeds_width` | Sizing | "Credit {credit} ≥ width {width} — non-executable quotes" |
| `risk_unit_exceeded` | Sizing | "Max loss/lot ₹{ml} > {over_max} × R ₹{r} (lots 0)" |
| `insufficient_capital` | Sizing | "Margin/lot ₹{m} vs headroom ₹{h} → 0 lots" |
| `insufficient_depth` | Sizing | "Top size {size} < order qty {qty} at {strike}{type}" |
| `portfolio_margin_exceeded_with_new` | Execution | "Margin after trade ₹{after} > cap ₹{cap}" |

Entries also show `over_risk_unit` as an info flag when the 1.25R exception
applies.

---

## 8. Implementation slices

| Slice | Work | Acceptance |
|---|---|---|
| **DD-1 — capture** (~1–2 d) | `Trace` helper; `decision_id` + `detail_json` (+ `config_versions` placeholder) columns in recorder; `EntrySignal` criteria pass-through; gate/filters/PINN/builder trace hooks with observed/threshold values; wire `_record_decision`/`record_entry_rejection`; unit/integration tests per reason code (assert reason + trace check values); old-schema reader tolerance | New decisions (entry + every rejection code) write a valid v1 trace; existing decisions, counters, ledger unchanged; old rows read as `has_detail=false` |
| **DD-2 — API + UI** (~1–2 d) | Detail endpoint; list flags `decision_id`/`has_detail`; Decisions accordion with stage pipeline + context cards + legacy fallback; keyboard/mobile; tests (API detail, 404/422, UI component snapshot) | Clicking any new row expands and shows the criteria/stages; rejected row identifies the failing check and observed vs threshold; entries show fills/sizing math |
| **DD-3 — enrichment** (with UI-1/UI-2) | Score breakdown (weights × alignment) from analysis result; composite conditions; CONFLUENCE layers; `config_versions` from the config store; link to open position; optional replay of the same day | Entry trace shows weight breakdown; config version stamped; links work |

Dependencies: DD-1 needs no UI-2 work; `config_versions` stays null until the
config store lands (UI-2). DD-2 is a small extension of the existing Decisions
page (`web/src/App.tsx`) and the read-model `get_decisions`.

---

## 9. Tests and safety

- **Capture tests**: for each rejection code build a minimal scenario, assert
  `reason` unchanged and the trace has the expected stage statuses, the failed
  check id, observed/threshold keys, and that later stages are `skipped`.
- **Parquet compatibility**: reading a file written before the new columns
  returns `has_detail=false` and does not crash.
- **API tests**: detail endpoint returns trace for a known `decision_id`,
  404 for unknown, validates date; `include_detail` not required for list.
- **UI**: expand/collapse toggles, deep link `#decision=id`, keyboard access,
  legacy fallback message; snapshot of the expanded rejected panel.
- **Size and privacy**: assert `len(detail_json) ≤ 16 KB` per decision; no
  tokens/paths/secrets included (only whitelisted context keys).
- **No behaviour change**: full `make test-layers` green; replay of today's
  decisions produces identical `action`/`reason` rows with traces added.

---

## 10. Open choices

- **Chronology of an entry** — show the exact time of each stage? Only the
  decision timestamp is recorded today; include `ts` per stage only if we add
  timestamps (recommended: capture `ts` at stage boundaries in DD-1).
- **Raw signal payload** — store only the compact `criteria` + score breakdown
  (recommended) or the full analysis snapshot (larger, PHI-free but noisy).
- **Trace for exits/settlement** — out of scope here; a later `exit` trace
  (trigger streak, mark source, quote age, liquidation debit) fits the same
  schema and is a natural follow-up.
