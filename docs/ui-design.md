# Operator UI — complete design

Status: **UI-1 complete (live): Overview, Positions (+history/actions), Market (ladder + spot/futures chart + IV smile + OI profile), Signals (score/priority/criteria), Decisions (expandable trace + filters), Alerts (inbox + selective Telegram), Research (shadow + lab), Risk (exposure view), Ops (timers/services/capture/archive/shadow/backup), Config, Audit, Logs. UI-2 config store + weights editor implemented (see docs/config-store.md). Pending: Phase 2–5 panels** · 2026-12-17 · Scope: web UI for the StockAnalysis
index-options platform (NIFTY, BANKNIFTY, SENSEX), replacing part of the
Telegram-only interface with a live dashboard and a governed configuration
surface.

Implemented in UI-0: `services/ui/` (FastAPI backend: auth, read models, SSE,
paper-config write + audit, logs, ops state), `web/` (React+TS+Vite+Tailwind
built to `services/ui/static/`), `lib`-level specs as above, unit file and
smoke check. UI-1/UI-2 remain per the roadmap.

---

## 1. Is now a good time?

**For the design: yes. For a large UI build: only a thin one now.**

| Consideration | Verdict |
|---|---|
| Operational visibility is missing today | Market state, chain health, capture completeness, watchdog, timers, positions, rejection reasons and risk usage exist only as Telegram replies, Redis hashes and parquet files. A read-only dashboard pays for itself immediately — every "what is happening now?" today costs a manual SSH + `redis-cli` session |
| Phase 0 just landed | The data foundations (expiry-keyed chains, quote quality, R sizing, official-close settlement, archive, watchdog, timers) are now stable enough to build read models on. Before Phase 0 a dashboard would have shown wrong expiry and stale LTP |
| Phase 1 (data warehouse, own IV) and Phase 4 (EV decision engine) will change what is worth looking at | The UI should be designed around a **snapshot/read-model layer**, not hard-coded to today's keys, so Phase 2/4/5 panels plug in without a rewrite |
| **Weights editing now** | **Premature as a first feature.** `ANALYSIS_WEIGHTS` drives the legacy composite, which is a control arm until the decision engine replaces it (STR-7). Hand-tweaking heuristic weights from a UI without backtest/pre-registration would contradict the validation discipline (VAL-1) and encourage overfitting. Design the mechanism now (versioned, audited, previewed, shadow-evaluated); expose it as a real feature only with the generic config service, and do not let it bypass the promotion gates |
| G0 gate (first clean session) is tomorrow | Do not modify services or deploy new units before G0 passes; design now, build after the G0 run |
| Effort vs research value | Phase 1 data work remains the highest research value. The UI is a parallel track: a 3–5 day read-mostly MVP, not a multi-week SPA before Phase 1 |

**Recommendation:** build in slices — **UI-0** (ops + positions + decisions +
safe paper-config editing) right after G0, **UI-1** (live market/chain +
signal feed + shadow/lab), then **UI-2** (versioned weights/config with
preview + audit), then Phase 2/4/5 panels as those layers land. Telegram stays
as the alerting/phone channel; the UI is the depth and control surface.

---

## 2. Principles and scope

- **Single operator, private network.** Bound to the Tailnet / localhost, not
  the public internet. Login required even on the Tailnet.
- **Server-side authority.** The UI never talks to Redis, files or systemd
  directly; it calls one backend that exposes read models and validated
  commands. All validation, confirmation and audit live on the server.
- **Read-mostly first.** Dangerous actions (flatten, reset, mode switches,
  weight activation) are explicit, typed-confirm, audited, and limited by
  market-hours policy.
- **No secrets in the UI.** Tokens, `.env` values and broker credentials are
  never displayed; only masks and health status.
- **Alerts stay push-based.** Telegram remains for real-time alerts; the UI
  adds persistent state, context and control. Optional browser notifications
  later.
- **Non-goals (v1):** live broker order entry, multi-user roles, public
  sharing, mobile native app, replacing the strategy lab notebook, editing
  code/analyser logic.

---

## 3. Users and information architecture

One role in v1: **operator** (Ranjith), authenticated. Optional second role
later: **viewer** (read-only).

Left-nav sections (in order of daily use):

| # | Section | Purpose |
|---|---|---|
| 1 | **Overview** | Health, market clock, account, open risk, alerts, data quality |
| 2 | **Positions** | Open/closed paper positions, leg quotes, exits, manual square-off |
| 3 | **Market** | Live chain ladder, spot/futures, straddle, PCR, max pain, GEX (surface in Phase 2) |
| 4 | **Signals & Decisions** | Live analysis signals with score breakdown, decision feed, rejection analytics |
| 5 | **Risk** | R usage, limits, exposure, scenarios/ES (Phase 5), kill switches |
| 6 | **Research** | Shadow ledger (S-A), strategy-lab runs, replay, experiments registry |
| 7 | **Weights & Models** | Weight sets (versioned), thresholds, model cards/status |
| 8 | **Config** | Runtime flags, paper config, strategy registry, env health (masked) |
| 9 | **Data & Ops** | Capture completeness, archive/backup timers, watchdog events, logs, version |
| 10 | **Audit** | Every change: who/when/before/after/reason/version |

Global top bar (present on every page): IST clock + session phase (pre-open /
open / post-close), expiry countdown per index (nearest expiry + DTE
business), account equity + day P&L, **data-quality pill** (OK / DEGRADED /
HALT per index), **entry gate state** (OPEN / PAUSED / KILLED), deployed
commit SHA, user menu.

---

## 4. Architecture

```
 browser (Tailnet only)
    │  HTTPS (Tailscale serve) — session cookie, CSRF
    ▼
 stockanalysis-ui  (FastAPI + uvicorn, services/ui/main.py)
    ├─ auth              single operator, argon2 hash in .env, signed session
    ├─ read models       snapshot assembler (pipelined Redis reads, TTL cache 1 s)
    ├─ files             DuckDB/PyArrow (parquet), SQLite read-only (ledger), manifests
    ├─ config service    versioned config store + validation + audit
    ├─ ops               systemd unit status/timers (allowlist), journald tail (allowlist)
    └─ SSE /api/stream   server push of snapshot deltas every 1–2 s
         │
         ├── Redis (read): data:options_*, data:gex_state, data:sensibull, data:tick,
         │                 data:futures_live, paper:*, paper:rejections:*, service:registry:*
         ├── Redis (write, only via config store / command streams):
         │                 config:* hashes + config:audit stream, paper:commands stream
         └── Files (read): data/paper_decisions, data/analysis_history, data/paper_trades.db,
                           data/options_history/eod manifests, data/archive manifests,
                           data/shadow/s_a.parquet, data/backtest_results/strategy_lab,
                           data/eod/closes, configs/runtime/*.yaml
```

Key architectural rules:

1. **New service `stockanalysis-ui`** (12th unit) — long-running, so it must
   satisfy the existing systemd contract: `python -m services.ui.main`,
   `EnvironmentFile`, `PYTHONPATH`, `REDIS_URL`, `Restart=always`,
   `RestartSec`, `MemoryMax=300M`. Deploy script already syncs
   `stockanalysis*.service`.
2. **Backend is the only writer.** UI writes go through the config service and
   existing command streams (`paper:commands` for paper config/close/reset),
   never raw `HSET` on data keys.
3. **Read models are versioned JSON shapes** (`schema_version` in every
   response) so panels degrade gracefully when the backend is older/newer.
4. **Frontend is a static bundle** built on the laptop (Vite → `services/ui/static/`)
   and served by FastAPI. No Node toolchain on the server. Optional fallback:
   Jinja + HTMX server-rendered pages if a JS build is unwanted — the API and
   config design below are identical; only the rendering layer changes.
5. **Charts:** TradingView Lightweight Charts (candles, equity curve) and
   Apache ECharts (payoff diagrams, smile, term structure, heatmaps), both
   self-hosted.
6. **Performance budget:** overview ≤ 300 ms API, first paint ≤ 1.5 s on
   Tailnet; SSE deltas ≤ 2 s; no query scans > 100 ms (parquet via DuckDB with
   partition pruning `date=`; decisions/analysis limited to today by default).

Stack decision: **FastAPI (Python, pydantic) + React + TypeScript + Vite +
Tailwind** for the operator tool. Alternative considered and rejected:
Streamlit (no real-time control, restarts on interaction, hard to audit),
Django admin (ORM/admin fit poor for Redis/parquet read models), Grafana
(excellent for metrics, cannot do trading state or governed writes; optional
as an addition for Prometheus-style metrics later).


### 4.1 How it runs end to end (hosting model)

```
phone/laptop browser (Tailscale on)
   │  https://hacker-computer.<tailnet>  (Tailscale terminates TLS)
   ▼
home box (100.92.21.31)  127.0.0.1:8787
   └─ stockanalysis-ui.service (venv python, uvicorn, MemoryMax=300M)
        ├─ GET /            → services/ui/static/index.html (+ hashed JS/CSS assets)
        ├─ GET /api/v1/...  → read models: Redis (pipelined), parquet (DuckDB),
        │                     SQLite read-only, manifests, systemd/journald allowlist
        ├─ GET /api/v1/stream (SSE) → snapshot/delta every 1–2 s
        └─ POST/PUT /api/v1/... → auth + CSRF + validation → config_store /
                                  paper:commands → audit
```

- The UI is **one more systemd service on the same home box**; it shares Redis
  and the data directory with the trading services but depends on none of them
  being up to serve pages (missing data renders as explicit stale/absent
  states). A UI crash never affects trading; a trading service crash shows red
  in Overview.
- Unlike the Telegram bot (outbound long-polling to Telegram's cloud), a web
  UI needs an **inbound listener**: uvicorn binds `127.0.0.1:8787` only;
  `tailscale serve` proxies the Tailnet HTTPS endpoint to it. No router port
  forward, no public DNS, no certificate management.
- Every request is stateless against Redis/files; restarting the UI loses
  nothing. SSE clients reconnect automatically.

### 4.2 Frontend project and build pipeline

```
web/                             # React + TypeScript + Vite + Tailwind source (Node only here)
  src/
    main.tsx, App.tsx            # router, auth shell, SSE provider
    api/                         # typed fetch client generated from FastAPI schema
    pages/                       # Overview, Positions, Market, Signals, Risk, Research, Weights, Config, Ops, Audit
    components/                  # StatPill, DataTable, ChainLadder, PayoffChart, SmileChart, DiffViewer, ConfirmDialog
    lib/                         # formatting (₹ Indian grouping, IST clock), sse client, staleness rules
  package.json, vite.config.ts, tailwind.config.ts, tsconfig.json
  index.html

npm run build  →  services/ui/static/   # committed/deployed artifact
  index.html
  assets/index-<hash>.js, index-<hash>.css, <lazy chunks>
```

- Node/npm exist only on the laptop (or CI). The server runs Python only and
  serves the built folder; a `web/` change requires `npm run build` before
  committing the updated `static/` output (documented in the repo; CI check
  ensures `static/` is newer than `web/src` when both change).
- Chart libraries are imported as ES modules and bundled/self-hosted:
  `lightweight-charts` (candles, equity curve), `echarts` (payoff, IV smile,
  term structure, OI/Greeks heatmaps). No CDN calls at runtime.
- Type safety: TypeScript strict mode; API types generated from FastAPI's
  OpenAPI schema (`openapi-typescript`) in a `npm run gen-api` script so a
  backend field rename fails the frontend build, not production.
- Frontend tests: Vitest for formatting/staleness logic and components; the
  dev server talks to a local backend using JSON fixtures
  (`python -m services.ui.fixtures --date 2026-12-16`).

### 4.3 Illustrative read-model payloads

```json
// GET /api/v1/overview  (trimmed)
{
  "schema_version": 1,
  "as_of": "2026-12-17T09:42:10+05:30",
  "session": {"phase": "open", "trading_day": true, "deployed_sha": "7b0798e"},
  "indices": [
    {"symbol": "NIFTY", "expiry": "2026-12-22", "dte_business": 4,
     "spot": 25793.95, "change_pct": 0.31, "agg_age_s": 0.6,
     "chain_ok": true, "keyed_fields": 812, "dq": "OK"}
  ],
  "services": [{"unit": "stockanalysis-market-data", "active": true,
                "heartbeat_age_s": 4, "status": "healthy"}],
  "account": {"capital": 1000000.0, "realized_pnl": -3221.86,
              "unrealized_pnl": -205.55, "open_positions": 1,
              "open_r_used": 0.42, "entry_gate": "OPEN"},
  "alerts": [{"ts": "...", "symbol": "NIFTY", "strategy": "CREDIT_SPREAD",
              "action": "rejected", "reason": "stale_quote"}]
}

// GET /api/v1/positions (one open position, trimmed)
{
  "position_id": "...", "symbol": "SENSEX", "strategy": "IRON_CONDOR",
  "expiry": "2026-12-17", "chain_matches": true,
  "mark_policy": "mid", "risk_unit": 10000.0, "r_multiple": 0.71,
  "trigger_reason": "", "trigger_streak": 0,
  "legs": [{"strike": 83000.0, "option_type": "PE", "side": "SELL", "lots": 1,
            "entry_premium": 123.4, "current_premium": 118.2,
            "current_source": "mid", "quote_age_s": 1.2,
            "bid": 117.5, "ask": 118.9, "bid_qty1": 120, "ask_qty1": 80}],
  "unrealized_pnl": -205.55
}

// GET /api/v1/config/weights
{
  "domain": "weights", "version": 3, "updated_at": "...", "reason": "...",
  "doc": {"weights": {"RSI": 15, "MACD": 15, "...": "..."},
          "thresholds": {"MIN_NOTIFICATION_SCORE": 110, "HIGH": 90}}
}
```

---

## 5. Configuration and weight management (the part that replaces Telegram)

### 5.1 Today's state

| What | Where today | Editable live? |
|---|---|---|
| Signal weights (~90 keys, `ANALYSIS_WEIGHTS`) | `common/constants.py` (in code) | No — requires edit + deploy |
| Priority thresholds / min score / alignment bonus | `common/constants.py` | No |
| Composite/analyser thresholds (e.g. RANGE_BOUND) | analyser class attributes | No |
| Paper runtime config (4 keys: `max_positions`, `risk_scale`, `stop_loss_multiple`, `profit_target_pct`) | Redis hash `paper:config`, stream `paper:commands`, schema `CONFIG_SCHEMA` | Yes (`/paper_config`), range-validated |
| Phase 0 flags (`PAPER_MARK_POLICY`, `PAPER_ENTRY_QUOTE_GATE`, `PAPER_RISK_MODE`, `PAPER_RISK_UNIT_PCT`, `PAPER_OVER_RISK_UNIT_MAX`, `PAPER_PINN_MODE`, `PAPER_SETTLEMENT_MODE`, `WS_WATCHDOG_MODE`) | systemd unit `Environment=` / `.env` | No — edit + restart |
| Phase 4 strategy configs | not built (STR-2: pydantic, versioned) | — |

### 5.2 Target: one versioned config store (`lib/config_store.py`)

Domains, each a versioned document validated by a pydantic schema:

| Domain | Contents | Consumer |
|---|---|---|
| `weights` | `weights: {analysis_type: int}`, thresholds (`NOTIFICATION_PRIORITY`, `MIN_NOTIFICATION_SCORE`, `MIN_NOTIFICATION_SCORE_POSITIONAL`, `SIGNAL_ALIGNMENT_BONUS`) | `common/scoring.py` (analysis worker, signal-intelligence) |
| `paper` | `CONFIG_SCHEMA` keys + Phase 0 flags (`risk_unit_pct`, `over_risk_unit_max`, `mark_policy`, `entry_quote_gate`, `pinn_mode`, `settlement_mode`) | paper-trading (`apply_config`, `command_listener`) |
| `risk` | limits from roadmap §11.1 (max open R, per-factor caps, event block, kill-switch state) | paper-trading / Phase 5 risk engine |
| `strategy` | per-strategy: enabled, mode (`off/shadow/paper/live`), versioned parameters | decision engine (STR-2/STR-7) |
| `ops` | operational flags that are safe to change live (log level, alert mute, auto-archive on/off) | services that opt in |

Storage and semantics:

- Redis keys: `config:<domain>:active` (hash/JSON), `config:<domain>:version:<n>`
  (immutable JSON), `config:<domain>:meta` (`version`, `updated_at`,
  `updated_by`, `reason`, `parent_version`); `config:audit` stream (append-only,
  also mirrored to `data/config_audit.jsonl` by the UI service).
- File mirror: `configs/runtime/<domain>.yaml` written on every activation
  (point-in-time copy for backups and code review; git-ignored or committed
  deliberately by the operator).
- **Services never read Redis ad hoc**: a tiny SDK (`lib/config_store.py`)
  caches the active document with a ≤ 5 s TTL or pub/sub invalidation
  (`config:changed` channel). If the config store is unavailable the last
  valid document remains in memory; defaults are the current code constants.
- **Version stamping:** every analysis result, decision record and ledger row
  stores `config_versions` (`weights=N, paper=M`). Without this, changing
  weights silently destroys attribution and backtest comparability.
- **Validation at write time** (server-side, pydantic): key existence (unknown
  weights rejected), ranges (weights 0–40 ints; reserved-zero keys
  `RANGE_BOUND_SETUP`, `SKEW_FADE_SETUP`, `GAMMA_TRAP`, `GEX_REGIME` must stay
  0 with an explanatory error), threshold ordering (LOW < MEDIUM < HIGH <
  CRITICAL), no negative or NaN. Invalid writes fail 422 and appear in audit.

### 5.3 How weights editing works in the UI

1. **View:** grouped by category (Technical, Candlestick, Options & Derivatives,
   Futures, OI Chain, IV, Panic, Composite, GEX, Price Levels) with each key's
   current weight, fire count in the last N sessions (from `analysis_history`),
   average score contribution, and the last change (who/when/reason).
2. **Draft:** "Edit weights" clones the active version into a draft (never edits
   the active hash). Table with inline numeric inputs, bulk % scaling within a
   group, diff view (old → new), reset-to-active, save draft with a required
   reason. Drafts persist until activated or discarded.
3. **Preview (the anti-overfitting feature):** the server re-scores the last N
   stored analysis snapshots (default: last 3 sessions, capped) with the draft
   weights *without* touching live signals and shows: how many alerts cross
   `MIN_NOTIFICATION_SCORE` per day vs active, which symbols/setups would
   appear or disappear, per-key contribution delta, score histogram overlay.
   This turns a weight edit into a falsifiable change instead of a guess.
4. **Shadow activation (optional switch):** compute draft scores alongside
   active ones in the worker, record them as `shadow_score` on analysis
   results, use only active for decisions. Lets a draft run live for a session
   or a week.
5. **Activation:** requires the operator's password re-entry + reason if the
   change is marked **risk/strategy-affecting**; writes a new immutable
   version; services pick it up within ≤ 5 s. The UI shows exactly which
   services acknowledged the new version (`config:ack` hash, heartbeat-style).
6. **Rollback:** one click to re-activate any previous version (as a *new*
   version with `parent_version`), never mutates history.
7. **Change policy by market phase** (enforced server-side):
   - 09:15–15:30 IST: risk-*reducing* actions allowed (pause entries, lower
     risk, flatten, kill switch); strategy/weight activation requires "arm for
     next session" (applies at 09:00 next trading day) unless explicitly
     overridden with a typed confirmation.
   - Outside session: everything allowed.
   - The UI states the phase and what will happen when.
8. **What not to expose for editing in v1:** analyser code thresholds inside
   classes (RANGE_BOUND 5-of-6, GEX thresholds) — they are not configuration
   yet; exposing them would create untested switches. They move to the
   `strategy`/analyser config domain only when each analyser is refactored to
   read pydantic configs (Phase 2–4).

### 5.4 Config screen actions (v1)

- Edit & activate `paper` config (existing 4 keys + Phase 0 flags) through
  `paper:commands` (`config_set`) with schema validation and audit.
- View runtime flags and their current effective values (from registry
  heartbeat fields or env introspection) — read-only until each is moved into
  the `config` domain.
- Pause/resume entries (paper-trading kill switch), flatten all (typed confirm),
  reset paper account (typed confirm + password re-entry).
- Emergency controls always visible in the top bar when a session is live.

---

## 6. Screen designs

Each screen: panels, data source, refresh, actions.

### 6.1 Overview (landing)

| Panel | Content | Source |
|---|---|---|
| Session & expiry strip | IST clock/phase, per index: chain expiry, DTE business, spot, day % change, `options_agg` age | `data:options_agg`, `data:tick` |
| Service grid | 11+1 units: active state, heartbeat age/status, last deploy SHA | `service:registry:*`, systemd, git |
| Data-quality strip | Per index: chain expiry == live, keyed hash fields, WS1/WS2 tick ages, watchdog state + last action + reconnect count, Sensibull auth expiry + fetch age, capture manifest (files/snapshots vs 748), DQ state | registry telemetry, `auth:sensibull`, manifest JSON |
| Account card | Capital, realized/unrealized, day P&L, open positions, margin used/available, open R used vs 5R | `paper:account`, positions |
| Risk card | Per-factor delta/vega (Phase 5), open max-loss total, R per position, flags (`over_risk_unit`), limit headroom | positions + risk engine (Phase 5) |
| Open positions mini-table | Symbol, strategy, expiry, credit, marks, unrealized, R, time-stop | paper positions |
| Alerts timeline | Last 20 accepted/rejected decisions with reason, watchdog events, DQ transitions, timer failures | decisions parquet, `paper:rejections:*`, journal |
| Timers | archive/backup/shadow next+last run, result | systemctl/journal, manifests |

### 6.2 Positions

- Open positions: card or row expand with legs (strike, side, lots, entry,
  mark mid/stale, bid/ask, quote age, leg source), position P&L,
  `trigger_reason`/`trigger_streak`, `risk_unit`, `r_multiple`, `mark_policy`,
  chain expiry match indicator.
- Actions: **Close position** (typed confirm in session), flatten all (top bar).
  Closing goes through the existing `paper:commands` stream with a new
  `close` command or `close_all`.
- History tab: `data/paper_trades.db` filtered by date/symbol/strategy/exit
  reason; day P&L calendar; CSV export; per-trade detail incl. costs,
  settlement source/charges, config versions, signal source.

### 6.3 Market

- Index selector (NIFTY / BANKNIFTY / SENSEX). Header: spot, futures, basis,
  ATM strike, ATM straddle, DTE business.
- Chain ladder: strikes around ATM, CE/PE columns with LTP, bid, ask, spread
  ticks, quote age, OI + OI change, volume, IV, delta/gamma/theta/vega; colour
  intensity for OI; CORE flag. Uses the keyed chain for the live expiry.
- Charts: spot/futures intraday (Lightweight Charts) with key levels (walls,
  max pain, flip), OI-by-strike bar chart, IV smile per expiry (from Sensibull
  snapshot now; own surface in Phase 2), term structure.
- Expected-move band and POP ladder from Block 2 (display-only today).
- Data freshness banner if `options_agg` age > 10 s or any leg stale.

### 6.4 Signals & Decisions

> Alerts inbox + Telegram escalation design: [`alerts-design.md`](./alerts-design.md).
> Revamp (per-stock alert views, Intraday/Positional toggle, activity heatmap, Day Info tab): [`alerts-revamp-design.md`](./alerts-revamp-design.md).
> Overview home-page Market Pulse (indices, top/bottom 5, world & commodities): [`overview-pulse-design.md`](./overview-pulse-design.md).
> Overview follow-up (simplified header + live world/commodity quotes after hours with open/closed status): [`overview-live-world-design.md`](./overview-live-world-design.md).

> Deep-dive: every decision row expands into the full criteria trace — see
> [`decision-detail-design.md`](./decision-detail-design.md).

- **Live signals**: latest analysis results with sentiment, score, aligned
  categories, contributing analyses with weight × multiplier breakdown
  (exposes exactly which weights produced the score), composite setup state
  (RANGE_BOUND 5-of-6 checklist, etc.).
- **Decision feed**: `data/paper_decisions/{date}/decisions.parquet` — accepted
  and rejected, columns incl. `reason`, `lots`, `spot`, `max_loss_per_lot`,
  `r_multiple`, `risk_flag`, `mark_policy`, `pinn_z`; filter by symbol,
  strategy, reason, action; live tail (SSE).
- **Rejections analytics**: `paper:rejections:{date}` counters + parquet:
  daily counts by reason, top rejected symbols, trend over the week.
- **Replay link**: pick a decision → open the captured snapshot context (if
  replay tooling exposes it).

### 6.5 Risk

- Limits table and usage bars (per roadmap §11.1 once Phase 5 lands): open R,
  per-factor delta/vega, positions/factor, event blocks.
- Per-position R and scenario loss (Phase 5 scenario grid); portfolio
  expected shortfall; attribution (delta/gamma/theta/vega/residual once Phase 5
  RSK-6 lands).
- Kill switches: pause entries, flatten, disable strategy; states and history.
- Until Phase 5 exists: show current R usage, flags and limit configuration
  with a "limits engine not yet active" notice.

### 6.6 Research

- **Shadow ledger** (`data/shadow/s_a.parquet`): forward rows vs in-sample
  rows (< 2026-12-16), cumulative P&L/R, distance to promotion gate (≥ 30
  forward trades, day-block CI), config hash, parity reference.
- **Strategy lab**: list runs under `data/backtest_results/strategy_lab/`,
  render `summary.csv`/`report.md` highlights, trade scatter; launch a run
  (queued local command on the server, optional in UI-2+).
- **Experiments registry** (VAL-1, when built): hypothesis, parameters, data
  window, OOS result, decision, link to run artifacts.
- **Replay**: pick a date/symbol → summary of replay vs live ledger (parity
  diff) once the replay CLI is exposed as a job.

### 6.7 Weights & Models

- Weights editor per §5.3 (draft → preview → shadow → activate → audit).
- Threshold cards (notification priorities, min score, alignment bonuses).
- Model inventory (GOV-2): PINN status (`shadow`, accepted models, last z),
  SSVI/surface (Phase 2), HAR-RV (Phase 3), with model cards links and
  validation dates; each shows tier and promotion gate status.
- Never editable here: model code/versions (only the registry status).

### 6.8 Config

- Paper config form (schema-driven from `CONFIG_SCHEMA` + Phase 0 flags),
  current effective values, validation ranges, audit link.
- Strategy registry table (when STR-2 lands): enabled/mode/params version.
- Ops flags read-only table with where each is set (unit env / `.env` /
  Redis) and restart requirement.
- Secrets: masked presence indicators only (e.g. Telegram tokens set/not set).

### 6.9 Data & Ops

- Capture: today's manifest (files, snapshots, per-symbol coverage vs 748
  expected), stale-expiry flag, contaminated-day list (`CONTAMINATED_DAYS`).
- Archive: manifests by month, last restore drill result, archive size trend.
- Backups: last successful `research-backup` run, target configured or not
  (currently "not configured"), next run.
- Watchdog: event log (suspect/would reconnect/reconnect/recovered/degraded)
  from journal + counters.
- Logs: tail of whitelisted units (`market-data`, `paper-trading`,
  `analysis-engine`, `volatility-engine`, `ui`) with level filter; never
  arbitrary shell.
- Deploy: current commit, deploy time, smoke result (last `make smoke`
  summary written to `data/ops/smoke_last.json` by an optional flag).

### 6.10 Audit

- Table of `config:audit` entries and action log: timestamp, user, action,
  domain/entity, version, before → after (collapsible diff), reason,
  confirmation type, result. Immutable, exportable.

---

## 7. API design (v1)

All endpoints under `/api/v1`, JSON, authenticated; `schema_version` in every
response. Writes require `X-CSRF-Token` and `Idempotency-Key`.

| Method | Path | Purpose |
|---|---|---|
| POST | `/auth/login`, `/auth/logout` | session cookie (HttpOnly, Secure, SameSite=Strict) |
| GET | `/overview` | one snapshot: session, services, DQ, account, positions summary, alerts, timers |
| GET | `/stream` | SSE: pushes overview + positions + decisions deltas every 1–2 s |
| GET | `/market/{symbol}/snapshot` | spot, futures, agg, expiry, straddle, pcr, walls, score inputs |
| GET | `/market/{symbol}/chain?strikes=20` | ladder from keyed chain + greeks |
| GET | `/positions`, `/positions/{id}` | open + detail with legs & fields |
| GET | `/trades?from=&to=&symbol=` | ledger history (SQLite) |
| GET | `/decisions?date=&action=&reason=&page=` | decisions parquet (DuckDB) |
| GET | `/rejections/summary?from=&to=` | rejection counts by day/reason |
| GET | `/signals/latest` | latest analysis results (with score breakdown) |
| GET | `/config/{domain}` | active version + metadata |
| GET | `/config/{domain}/versions`, `/versions/{n}` | history, immutable doc |
| POST | `/config/{domain}/drafts` | create draft from active (copy-on-write) |
| PUT | `/config/{domain}/drafts/{id}` | validate + save draft |
| POST | `/config/{domain}/drafts/{id}/preview` | re-score last N snapshots / validation report |
| POST | `/config/{domain}/drafts/{id}/activate` | body: reason, confirm; policy-checked |
| POST | `/config/{domain}/rollback` | body: version, reason |
| POST | `/actions/pause`, `/actions/resume` | entry gate |
| POST | `/actions/flatten` | typed confirm; closes via paper:commands |
| POST | `/actions/close/{position_id}` | typed confirm |
| GET | `/shadow/s_a` | shadow ledger + gate progress |
| GET | `/lab/runs`, `/lab/runs/{run}` | strategy lab artifacts |
| GET | `/ops/timers`, `/ops/logs/{unit}?lines=200`, `/ops/capture` | ops panels |
| GET | `/audit?from=&to=` | audit trail |

Event audit: every POST/PUT writes `{ts, user, action, entity, before_hash,
after_hash, version, reason, result}` to `config:audit`.

---

## 8. Frontend UX details

- Dark, high-contrast trading theme; system font + tabular numerals; ₹ with
  Indian digit grouping (`₹1,23,456`); timestamps IST with relative age
  ("3 s ago").
- Colour: green/red for P&L/direction, amber for stale/degraded, red pill for
  HALT; always paired with text/icon (not colour alone).
- Tables: sticky headers, column sort/filter, compact density, virtualised for
  chain (≤ 100 rows — no virtualisation needed), row expand for legs.
- Every data card shows its **as-of age** and turns amber when past its SLA
  (options_agg 10 s, WS ticks 240 s, decisions 60 s, capture 5 min).
- Destructive actions require typing the action keyword and (for strategy or
  risk-affecting changes) password re-entry; result is shown with the version
  number and which services acked it.
- Mobile: Overview, Positions (read + flatten), Risk kill-switch are usable at
  390 px; chain ladder is horizontally scrollable.
- Empty/error states always say what is missing and which service owns it.
- No emoji-heavy Telegram styling; plain operational language.

---

## 9. Security

- Bind uvicorn to `127.0.0.1:8787`; expose with `tailscale serve` (HTTPS on the
  Tailnet) or bind the Tailscale IP. No public port, no Funnel.
- Auth: single operator; argon2id password hash in `.env`
  (`UI_PASSWORD_HASH`), 12 h sliding session, signed cookie, CSRF token,
  rate-limited login (5/min/IP), lockout backoff, security headers (CSP,
  X-Frame-Options DENY, nosniff).
- Authorisation: all action endpoints perform server-side checks; the UI
  hides what the operator cannot do, the server enforces it.
- Audit: append-only `config:audit` + JSONL mirror; login/action events;
  no deletion endpoint for audit.
- Secrets: masked only. Logs view restricted to whitelisted unit names;
  log content scrubbed of token patterns (`bot\d+:`, bearer strings).
- Supply chain: frontend dependencies pinned, built on laptop, no CDN at
  runtime; Python deps added to `requirements.txt` (fastapi, uvicorn, argon2),
  pinned like the rest.
- Systemd contract: `MemoryMax=300M`, `Restart=always`, `RestartSec=5`,
  `EnvironmentFile`, `PYTHONPATH`, `REDIS_URL` — satisfies
  `tests/contract/test_systemd_units.py`.

---

## 10. Deployment and operations

- New files: `services/ui/` (FastAPI app, read models, auth, config service,
  static bundle), `lib/config_store.py` (shared Redis config SDK),
  `configs/stockanalysis-ui.service`, frontend source `web/` (Vite project,
  built to `services/ui/static/`).
- Deploy: `scripts/deploy.py` already syncs `stockanalysis*.service`; adding
  the unit to `UNITS` in deploy/smoke is one line each.
- Smoke additions: `ui` unit active, `GET /healthz` 200, `config_store`
  version readable.
- Local development: `uvicorn services.ui.main:app --reload` against a local
  Redis or a snapshot fixture dump (the read-model layer accepts a
  `SnapshotSource` interface: live Redis vs captured day files).
- Snapshots for offline work: a CLI `python -m services.ui.fixtures --date
  2026-12-16` writes a JSON fixture of all read models for UI development
  without the server.


### 10.1 Unit sketch

```ini
[Unit]
Description=StockAnalysis operator UI (FastAPI + static bundle)
After=network.target redis-server.service

[Service]
Type=simple
User=hacker
WorkingDirectory=/home/hacker/StockAnalysis
EnvironmentFile=/home/hacker/StockAnalysis/.env
Environment=PYTHONPATH=/home/hacker/StockAnalysis
Environment=REDIS_URL=redis://localhost:6379
ExecStart=/home/hacker/StockAnalysis/.venv/bin/python -m services.ui.main
Restart=always
RestartSec=5
MemoryMax=300M
```
Expose once on the server: `sudo tailscale serve --bg https / 8787`.
Smoke additions: unit active, `GET /healthz` 200, config versions readable.

### 10.2 Testing strategy

- **Read models**: unit tests against fixture snapshots of Redis hashes and a
  captured day; contract test that every JSON key matches the pydantic model
  and `schema_version`; staleness flags tested at boundary ages.
- **Config store**: property tests for validation (ranges, reserved zero
  weights, threshold ordering), concurrent edit conflict (optimistic version),
  activation policy by clock, rollback, audit append-only, service ack.
- **API/auth**: TestClient tests for login rate-limit, CSRF rejection, 401/403,
  idempotency key replay, typed-confirmation required on destructive actions.
- **Frontend**: Vitest for formatters/staleness/SSE reducer; one Playwright
  smoke against the local fixture server (login → overview → open position →
  edit draft → preview → activate → audit entry).
- **Non-interference**: tests assert the UI service never writes `data:*`
  keys (`grep` rule + runtime Redis MONITOR check in integration).

---

## 11. Roadmap (UI slices)

| Slice | Scope | Effort | Exit criteria |
|---|---|---|---|
| **UI-0** | FastAPI skeleton, auth, read-model layer, SSE; **Overview, Positions, Decisions, Config (paper config edit), Audit, Logs**; Tailscale serve; systemd unit; smoke checks | 3–5 d | Operator can run a full session from the UI without SSH; paper config editable with validation + audit; no writes outside config store/commands |
| **UI-1** | **Market** (chain ladder, OI, straddle, charts), **Signals** (score breakdown), rejection analytics, **Research** (shadow ledger, lab runs), timers/capture/archive panels | ~1 week | Replaces Telegram for state inspection; chain panel matches `redis-cli` output for a sampled snapshot |
| **UI-2** | `lib/config_store.py` + config SDK adoption in scoring and paper; **Weights** editor with preview/shadow/activate/rollback; strategy registry; kill switches; version stamping in analysis/decisions | ~1 week (+ small service PRs) | A weight change can be drafted, previewed on the last 3 sessions, activated, acknowledged by workers, stamped on decisions, and rolled back — all audited |
| **UI-3** | Phase 2+ panels: vol surface/term/VRP, forecast dashboard, decision ledger/EV breakdown, risk scenarios/ES/attribution, model cards and drift | with Phases 2–5 | Each Phase 2–5 deliverable exposes a read model consumed by a panel |

Dependencies and sequencing:

- UI-0/UI-1 need no service changes (read-only + existing `paper:commands` +
  one new `pause/resume` command in paper-trading).
- UI-2 requires the `config_store` refactor and `config_versions` stamping —
  do this once, in `lib/config_store.py`, and reuse it for Phase 4's STR-2
  (`strategy` domain) and Phase 5's risk limits (`risk` domain). This is the
  most valuable non-UI piece of the design.
- Do not start UI-2 before G0 passes and before deciding D20 (weight-edit
  policy, below).

---

## 12. Risks and mitigations

| Risk | Mitigation |
|---|---|
| UI becomes an unvalidated backdoor to tune heuristics | Draft/preview/shadow/activate with reason + password re-entry; weight changes require OOS evidence (VAL-1) to be promoted to production strategies; UI shows config versions in every decision |
| Wrong numbers displayed as truth | Every panel shows data age and source; stale SLA turns amber; API returns `as_of`; read models tested against Redis fixtures |
| Redis/file load on the small box | Pipelined reads, 1 s cache, SSE push instead of polling, DuckDB partition pruning; `MemoryMax=300M`; UI failure never affects trading services |
| Security exposure | Tailnet-only bind, login + CSRF, no secrets, audit, whitelisted log units |
| Config drift between env flags and UI | Phase 0 flags move into the `config` domain (UI-2); until then Config page is read-only for them and shows where they are set |
| Scope creep delaying Phase 1 | Hard slice bounds — UI-0/1 only after G0; UI-2 only with config store; no order execution UI before Phase 6 |

---

## 13. Decisions for the owner

| # | Decision | Options | Recommendation |
|---|---|---|---|
| D20 | Weight editing policy | live free / draft+preview+activation outside session / shadow-only until Phase 4 | **draft + preview + shadow + activation (outside session by default)**; weights used for entries only after VAL evidence |
| D21 | Rendering approach | React SPA (build on laptop) / Jinja+HTMX server-rendered | **React SPA** for long-term dashboard depth; HTMX acceptable if avoiding Node is preferred |
| D22 | Exposure | Tailscale serve (private) / public with auth | **Tailscale only**; no public exposure |
| D23 | Build timing | before Phase 1 / parallel after G0 | **UI-0 immediately after G0, UI-1 parallel with Phase 1**; UI-2 with the config-store refactor |
| D24 | Pause/resume + flatten controls in UI v1 | read-only / with typed confirmation | **with typed confirmation + audit**; they are emergency risk controls and belong next to the data |
