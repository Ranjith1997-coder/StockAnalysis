# Alerting & Day-Info revamp — design

> **Status 2026-12-18 — superseded in part.** Dashboard renders from structured `payload_json` v2 (`factors`, `setup_data`, `text_lines` for free-form kinds); raw `body_text` is no longer stored or displayed. Legacy-text parser and raw-message toggles removed. Telegram is ops-only to the single Stock Notification Channel — no alert/signal/positional notifications go to Telegram. Dashboard Intraday/Positional tabs remain.

Status (historical): **R1–R4 implemented (2026-12-17)** · Builds on the live alert hub
(`docs/alerts-design.md`) and UI-1/UI-2 dashboard.

---

## 1. Current state (facts)

- **Alerts**: `notification-service` hub persists every `notification:jobs`
  message to `data/alerts.db` (`kind` intraday|positional|live_options|paper|system,
  `priority`, `symbol`, `title`, `body_text`, `payload_json`, `link_json`,
  `telegram_*`, `dup_count`, `read`). UI Alerts tab has filter chips,
  date-grouped cards (plain text body), mark-read, open deep links, alert
  settings. Telegram receives only system CRITICAL/HIGH + action_required.
- **Session messages**: orchestrator sends "Intraday Analysis Started"
  (`orchestrator/main.py:1369`) and "EOD Analysis Started" (`:1462`) via
  `send_notification` without tags → inferred as routine dashboard alerts; no
  session timeline.
- **Message content**: intraday alert HTML is rich (score, priority, setup,
  BULLISH/BEARISH trigger lines, box/straddle, score) but the hub only stores
  stripped plain text; per-stock aggregation/visualisation is not possible
  without parsing.
- **Analysis history**: `data/analysis_history/{SYMBOL}/{DATE}/*.parquet`
  has `analysis_json` and `score_result_json` per cycle — a ready-made score
  time-series per stock (now includes `total_score`, `priority`,
  `breakdown`, `shadow`, `weights_version`).
- **Day data**: `services/orchestrator/post_market_analysis/` fetches
  FII/DII activity (StockEdge API), participant-wise OI, sector performance
  and index returns, computes analyses + Telegram summary at EOD
  (`run_and_summarize` → `orchestrator/main.py:1492`) but **raw inputs and
  analyses are not saved** (`runner.py` CSV writes commented out). Premarket
  global/FII context is fetched separately in `premarket_report.py`.
- **Paper ledger/decisions** are per-symbol queryable (trade history, decision
  trace) — can enrich a stock's alert view.

---

## 2. Goals

1. Morning session notification: "Intraday analysis started" (and other
   lifecycle events) as a first-class dashboard notification + session
   timeline; never Telegram (unless critical).
2. Alerts tab revamped: **Intraday | Positional toggle**, **By stock / Timeline
   / Activity** views, rich structured alert cards, per-stock drill-down with
   score timeline and related trades.
3. Positional mirror of the same experience (daily reports + positional
   stock alerts grouped by date).
4. New **Day Info** tab: daily market information (FII/DII, participant OI,
   sector/index returns, options internals, global/premarket) persisted per
   date and shown in **date-divided sections**.

---

## 3. Alert model revamp

### 3.1 New alert kinds and fields

- Kinds: add **`session`** → `system | session | paper | live_options |
  positional | intraday`.
- Optional structured `meta` (stored as `payload_json`, plus indexed columns
  for fast grouping): `score` (numeric), `setup` (e.g. RANGE_BOUND_SETUP),
  `direction` (BULLISH/BEARISH/NEUTRAL), `level` (HIGH/MEDIUM), `mode`,
  `alert_type` (analysis/setup/session/report/exit…).
  - `notify_alert(..., meta={...})` and `send_notification(...,
    alert_meta=...)` pass `meta_json`; hub stores `meta` in payload and
    migrates `alerts` with columns `score REAL`, `setup TEXT`,
    `direction TEXT` (ALTER TABLE if missing).
  - Producers to enrich: orchestrator intraday notification builder (pass
    score, priority, setup keys), positional reports (section list), paper
    entry/exit (pnl, strategy, reason), session events (phase name).
  - Legacy rows: UI parses `body_text` fallback (score regex `Score: ...`,
    priority from title) so old alerts still render.
- Session notifications (dashboard-only, `kind=session`, priority INFO or
  HIGH for EOD? keep INFO/MEDIUM):
  - 08:00/08:30 premarket ready (optional)
  - **09:15 "Intraday analysis started"** (replaces untagged send at
    `orchestrator/main.py:1369`)
  - "EOD / positional analysis started" (`:1462`)
  - "Post-market report ready" after `run_and_summarize`
  - "Positional report ready" if separate
  - Emitted via `notify_alert(msg, kind="session", priority="INFO",
    title="Intraday analysis started", meta={"phase": "intraday_start"})`.
- Keep Telegram routing unchanged (session never escalates).

### 3.2 Hub queries / API additions

- `GET /api/v1/alerts/grouped?date=&kind=&unread=` → per-symbol summaries for
  a date & kind: `{symbol, count, unread, highest_priority, first_ts,
  last_ts, latest_title, latest_score, first_score, setups[], kinds{}}`,
  ordered by last_ts desc (or count/priority via query param).
- `GET /api/v1/alerts/stock/{symbol}?date=&kind=` → `{alerts:[...],
  score_series:[{ts, total_score, priority, shadow_score, weights_version}]
  (from analysis_history parquet for that date), trades:[...ledger rows for
  the date/symbol], decisions_count}` — powers the stock drawer.
- `GET /api/v1/alerts/activity?date=&kind=` → time buckets (5-min or 15-min)
  with counts by priority/kind for the heat strip/heatmap.
- `GET /api/v1/alerts/session?date=` → session lifecycle events in order
  (for the top timeline strip).
- `GET /api/v1/alerts?date=&kind=intraday|positional&view=timeline` — existing
  list gains `date` filter (already have) and uses new meta fields.

---

## 4. Alerts tab UI revamp

### 4.1 Header

- **Segmented toggle: `Intraday | Positional`** (primary; persisted in URL
  hash) + secondary chips: All, System, Paper, Session, Unread, Escalated.
- Date picker (Today + prev-day buttons) — intraday defaults today;
  positional defaults latest date with data.
- View switcher: **By stock | Timeline | Activity**.
- **Session timeline strip** (top card): horizontal stepper for the selected
  date — Premarket 08:30 ✓ · Intraday started 09:15 ✓ · Market close 15:30 ·
  EOD/positional started ✓ · Post-market ready ✓ — each pill links to that
  alert; missing events greyed.

### 4.2 View: By stock (default intraday)

- Summary KPI row: alerts total, unread, stocks alerted, top priority count,
  top setup.
- Responsive grid of **stock cards** (one per symbol, for selected date+kind):
  - symbol (large), unread dot, alert count badge, highest-priority pill.
  - **latest score + delta** (`118.0 ▲ +12`), setup chips (e.g.
    `RANGE_BOUND_SETUP`, `OI_WALL`), direction arrow.
  - **mini score sparkline** across the day (from `score_series`,
    inline SVG or Lightweight/ECharts).
  - latest alert title + time; click card → **stock drawer** (right side on
    desktop, full-screen sheet on mobile) with:
    * header: symbol, expiry/mode, links "Open Market", "Open Decisions".
    * **score timeline chart** (ECharts/Lightweight line; active score +
      optional shadow score) with markers for each alert time.
    * all alerts for the stock that day (chronological cards, full text,
      priority/setup pills, duplicates expanded).
    * related paper trades/positions for the symbol (from ledger/trades API).
- Sort control (recent / priority / alert count / score); search box filters
  symbols.

### 4.3 View: Timeline

- Existing chronological feed, improved card:
  - top row: priority pill, kind pill, **score badge**, symbol chip, setup
    chip, time, Telegram status, duplicate `×N` with expandable timestamps.
  - body: structured sections when `meta` exists — `Why` bullets (triggers/
    criteria parsed from meta or message), otherwise wrapped plain text with
    show-more.
  - actions: Mark read, Open (deep link Market/Positions/Decisions), Copy.

### 4.4 View: Activity (visual "what happened")

- **Heatmap**: 15-min time buckets (x) × stocks (y, top N or all filtered)
  coloured by alert count/priority intensity; hover shows count; click a cell
  filters the timeline to that stock+window.
- Side summary: alerts by priority (stacked bar), by setup, by hour; list of
  first→last alert per stock.
- For positional (single run per day) Activity reduces to a **date × setup /
  priority matrix** across the last N days.

### 4.5 Positional view

- Same layout with `kind=positional`: By stock cards for the selected date;
  long report alerts (`message_type=report`, e.g. EOD/premarket/FII-DII
  summaries) shown as wide **Report cards** at the top with structured
  sections (if `meta.sections` supplied) and collapse/expand; stock-specific
  positional alerts below grouped per symbol with the same drawer (score
  timeline is a single point/day, trades link).
- Date sidebar/list of dates with data (positional is daily), each date
  section collapsible.

### 4.6 Notifications (in-app)

- Toast: shows symbol + score + priority + kind; click opens the stock
  drawer (or alert). Session toasts (intraday started) use a subtle info
  style. Bell badge unchanged; add per-view unread filtering.
- Optional sound toggle (existing pref) applies to HIGH/CRITICAL or all.

---

## 5. Day Info tab

### 5.1 Data model & persistence

`data/daily_info/{YYYY-MM-DD}.json` (human-readable, backed up by existing
archive) written by a new `DailyInfoStore` called at the end of the EOD
post-market pipeline (`run_and_summarize`, `orchestrator/main.py:1492`):

```json
{
  "date": "2026-12-17",
  "generated_at": "…",
  "market": {
    "indices": [{"symbol": "NIFTY", "close": 25660.25, "change_pct": -0.1},
                {"symbol": "BANKNIFTY", ...}, {"symbol": "SENSEX", ...}],
    "india_vix": {"close": 14.18, "change_pct": ...},
    "advance_decline": {"advances": 0, "declines": 0}        // if available
  },
  "fii_dii": {                                                  // FiiDiiActivitySource + analysis
    "latest": {"fii_cash": -1234.5, "dii_cash": 987.0,
               "fii_index_fut": ..., "fii_index_opt": ...},
    "last5": [{"date": "...", "fii_cash": ..., "dii_cash": ..., ...}],
    "fii_cash_5d_sum": ..., "fii_index_fut_net": ...,
    "raw_categories": [...]                                     // normalized rows
  },
  "participant_oi": {                                           // FoParticipantOISource
    "rows": [{"participant": "FII", "index_fut_long": ..., "index_fut_short": ...,
              "index_call_long": ..., ...}],
    "changes_vs_prev": {...}
  },
  "sector_performance": {"rows": [{"sector": "NIFTY IT", "change_pct": ...}]},
  "index_returns": {"rows": [{"index": "NIFTY", "d1": ..., "w1": ..., "m1": ...}]},
  "options_internals": {                                        // from context capture at close
    "NIFTY": {"pcr": 0.89, "atm_iv": 13.5, "max_pain": 25700},
    "BANKNIFTY": {...}, "SENSEX": {...}
  },
  "premarket": {"global": [...], "gift_nifty": ...},            // from premarket_report snapshot (optional)
  "sources": [{"name": "stockedge_fii_dii", "ok": true, "fetched_at": ...}, ...]
}
```

- Modify `post_market_analysis/runner.py`: un-comment/replace CSV saving with
  `DailyInfoStore.save(date, outputs, summary)`: persist raw normalized rows
  per source + analyzer outputs + summary. Partial failures are recorded in
  `sources`; whatever succeeded is saved.
- Add `options_internals` from close capture context (already stored per
  day in `data/options_history/context/...` for NIFTY/BANKNIFTY/SENSEX).
- Backfill: the FII/DII API returns several recent days — backfill those
  dates where available; later DAT-5/DAT-9 (NSE archives) replaces the
  third-party sources and backfills history (FII/DII cash, participant OI,
  index closes, VIX).
- Also emit a `session` alert "Post-market report ready" after saving.

### 5.2 API

- `GET /api/v1/daily` → list of dates with data (`[{date, has_fii_dii,
  has_participant_oi, has_sectors, ...}]`) newest first.
- `GET /api/v1/daily/{date}` → full JSON (404 if missing; 422 bad date).
- Optionally `GET /api/v1/daily/{date}/section/{name}` (not needed initially).

### 5.3 UI — **Day Info** tab (new, after Research)

- Layout: two-pane: left narrow **date list** (available dates, newest first,
  each with mini chips: FII net sign, VIX) or simply date sections stacked
  newest-first; **divided by date** as requested:
  - Header per date: `Thu, 17 Dec 2026` + market chips (NIFTY −0.10%,
    BANKNIFTY, SENSEX, India VIX) + "generated at".
  - Cards inside each date section:
    1. **FII / DII flows**: latest values with green/red arrows, 5-day
       grouped bar chart (ECharts: FII cash vs DII cash per day), index
       futures/options net line, expandable table of categories.
    2. **Participant-wise OI**: table (FII/DII/Pro/Client × index futures,
       options long/short/net) with day-change colouring; bar chart of net
       index futures by participant.
    3. **Sector performance**: bar/heat strip sorted by % change.
    4. **Index returns**: table 1D/1W/1M.
    5. **Options internals**: NIFTY/BANKNIFTY/SENSEX PCR, ATM IV, max pain.
    6. **Premarket / global** (optional section): GIFT Nifty, overnight US,
       USDINR, crude.
  - Empty state: "No day data recorded for this date yet (written after EOD
    post-market run ~16:30 IST)".
  - Expandable "Raw sources" per date for audit (source status, fetched_at).
- Date navigation: Today quick button, prev/next day; dates without data
  disabled.
- Data freshness badge; auto-refresh once after 17:00 if page open.

---

## 6. Suggested extras (nice to have)

- **Alert → outcome linkage**: for paper entries/exits show mini P&L chip on
  the stock card; link alerts to the decision trace row.
- **Score movers**: top 5 stocks by score change on the selected date (from
  `analysis_history`, no alerts required).
- **Digest**: a daily "what happened" summary card (alerts count by setup,
  top movers, FII/DII, VIX) generated from alerts + daily_info.
- **Anomaly badges**: flag stocks with repeated alerts (`×N`) or
  priority escalation (MEDIUM→HIGH on same day).
- **Live intraday watcher**: auto-refreshing stock cards ordered by latest
  alert (works during session via SSE latest-id signal already present).
- **Export**: CSV/JSON download for alerts (filtered) and daily info.
- **Read-state by view**: "Mark all Intraday read" / "Mark all Positional
  read" buttons.

---

## 7. Implementation slices

| Slice | Scope | Effort |
|---|---|---|
| **R1 — alert model + APIs** | `session` kind; structured `meta` (score/setup/direction) in `notify_alert`/hub + DB migration; enrich orchestrator intraday + paper + session producers; APIs `/alerts/grouped`, `/alerts/stock/{symbol}`, `/alerts/activity`, `/alerts/session`; tests | 1.5–2 d |
| **R2 — Alerts tab revamp** | Intraday/Positional segmented toggle; By stock cards with sparkline + drawer (score timeline chart, alerts, trades); Activity heatmap; improved timeline cards with structured sections, duplicate expansion; session timeline strip; toast upgrades | 2–2.5 d |
| **R3 — Day info persistence** | `DailyInfoStore` (`data/daily_info/{date}.json`), hook in `post_market_analysis/runner.py` + options internals from context + source status; session alert "Post-market report ready"; `/api/v1/daily` endpoints; tests | 1 d |
| **R4 — Day Info tab** | Date-divided sections with FII/DII cards + 5-day chart, participant OI, sector, index returns, options internals, premarket/global; date navigation; empty states; tests | 1.5 d |

Total ≈ 6–7 days; R1+R3 backend can be deployed first (no visible break),
then R2/R4 UI. Data source replacement with NSE official files remains part
of Phase 1 (DAT-9) and will simply populate the same `daily_info` schema.

---

## 8. Open choices

- Session alerts unread/notification behaviour: count in bell unread vs
  silent timeline-only (recommended: count but allow "Session" filter /
  auto-read when timeline viewed).
- Heatmap bucket size: 15 min (recommended) vs 5 min.
- FII/DII archive backfill depth before switching to NSE official data.
- Whether positional stock alerts include full daily report as a single
  digest card (recommended) or split per section.
