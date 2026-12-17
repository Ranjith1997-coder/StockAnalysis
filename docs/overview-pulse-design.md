# Overview revamp — Market Pulse on the home page

Status: **implemented (O1–O3)** · 2026-12-17 · Replaces the separate "Pulse" tab
idea: the 5-minute market snapshot (indices, top 5 / bottom 5 stocks, world
markets, commodities) lives on **Overview**, and the **Latest decisions** and
**Data & Ops** cards are removed from Overview (Decisions and Ops tabs already
cover them).

---

## 1. Where the intraday 5-min data is today

`services/orchestrator/main.py` runs four reporters every intraday 5-min cycle
(`:1451-1454`) and they only emit **alerts** (4 alerts/cycle ≈ 300/day in the
Alerts → Timeline, no symbol, no structure, not persisted):

| Reporter | Source |
|---|---|
| `report_index_data()` | `index_token_obj_dict` (NIFTY, BANKNIFTY, FINNIFTY… live LTP/%chg) + open paper positions |
| `report_top_gainers_and_losers()` | `stock_token_obj_dict` top 5 / bottom 5 by % change |
| `report_commodity_data()` | yfinance commodities (`USDINR`, Gold, Silver, Crude…) |
| `report_global_indices_data()` | yfinance global indices grouped USA / Europe / Asia |

None of this reaches Overview or Day Info; it must first be recorded as
structured snapshots.

---

## 2. Data capture (new)

Refactor the four reporters into `collect_*()` helpers returning dicts; add
`lib/pulse.py`:

```sql
-- data/pulse.db (SQLite, 365-day retention; covered by data/*.db backup)
pulse_snapshots(id INTEGER PRIMARY KEY, ts TEXT, date TEXT, cycle INTEGER, payload_json TEXT)
```

One snapshot per 5-min cycle (+ one final EOD snapshot):

```json
{"ts":"2026-12-17T10:05:00+05:30","cycle":12,
 "indices":[{"symbol":"NIFTY","ltp":25660.2,"chg_pct":-0.10,"expiry":"2026-12-22",
             "dte":5,"dq":"OK"}, ...],
 "gainers":[{"symbol":"XYZ","ltp":412.5,"chg_pct":2.41}, ...5],
 "losers":[{"symbol":"ABC","ltp":118.0,"chg_pct":-2.05}, ...5],
 "breadth":{"advances":120,"declines":80,"unchanged":11},
 "commodities":[{"symbol":"USDINR","price":83.12,"chg_pct":0.08}, ...],
 "global":{"USA":[...],"Europe":[...],"Asia":[...]},
 "paper":{"positions":1,"unrealized":-205.0,"margin_used":68000}}
```

- Written to `pulse.db`; `data:pulse:latest` JSON cached in Redis; publish
  Redis `pulse:new` (id/ts) so the UI knows a new cycle exists.
- Orchestrator intraday cycle: **stop sending the 4 routine alerts**; call
  `record_pulse(...)` instead. EOD cycle: record the final snapshot; keep a
  single consolidated EOD digest alert (optional) instead of four separate
  ones.
- `dq` per index comes from the current options aggregate (expiry, DQ state)
  so the Overview index tiles stay truthful.

---

## 3. API

- `GET /api/v1/pulse/latest` → latest snapshot (fallback: none yet)
- `GET /api/v1/pulse/day?date=YYYY-MM-DD` → `{date, snapshots: [...]}` (one
  day = ~75 small snapshots ≈ 100 KB — used for the scrubber + sparklines;
  fetched only when `pulse_latest_id` changes or date changes)
- `GET /api/v1/pulse/snapshots/{id}` → single snapshot
- Overview response adds `pulse_meta: {latest_id, ts, cycle, date}` (small,
  travels with the existing 1.5 s SSE snapshot) — UI refetches `latest`/`day`
  only when `latest_id` changes (every 5 min).
- Empty state before first snapshot: tiles fall back to `overview.indices`
  (spot, change) with "Pulse starts from the next 5-min cycle".

---

## 4. Overview page — new layout

Removed cards: **Latest decisions** and **Data & Ops** (available in Decisions
and Ops tabs). Everything else stays. New structure (desktop 12-col):

```
┌──────────────────────────────────────────────────────────────────────────────┐
│ ① MARKET PULSE  (hero, full width)          cycle 10:05 · 2s old · LIVE     │
│    [◀] [10:05 ▼ scrubber] [▶] [Live]  [date: today]   ← scrub day's cycles   │
├──────────────────────────────────────────────────────────────────────────────┤
│ ② INDEX TILES (merge old Market/DQ card here)                                │
│  ┌ NIFTY ──────────────┐ ┌ BANKNIFTY ─────────┐ ┌ FINNIFTY ─────────┐ …     │
│  │ 25,660.2  -0.10%    │ │ 57,810.5  +0.22%    │ │ 23,100.0  -0.05%  │       │
│  │ ▁▂▃▅▆▅▇  sparkline  │ │ ▂▃▃▅▅▆▆             │ │ ▃▃▂▁▂▂▃            │       │
│  │ exp 12-22 · D5 · OK │ │ exp 12-29 · D8 · OK │ │ exp 12-22 · D5 · OK│      │
│  └─────────────────────┘ └─────────────────────┘ └────────────────────┘      │
│    Breadth: Advances 120 · Declines 80 · Unchanged 11   [bar]                │
├──────────────────────────────┬──────────────────────────────┬───────────────┤
│ ③ TOP 5 GAINERS              │ ④ BOTTOM 5 LOSERS            │ ⑤ WORLD & FX  │
│  1 XYZ 412.5 +2.41% ███      │  1 ABC 118.0 -2.05% ███      │ USA: SPX +0.4 │
│  2 …  ▲ new                   │  2 …                          │ DJI -0.1 · NASDAQ +0.6
│  (rank change vs prev cycle)  │                              │ Europe: FTSE… │
│                               │                              │ Asia: NIKKEI… │
│                               │                              │ Commodities: USDINR, Gold,
│                               │                              │ Silver, Crude  │
├──────────────────────────────┴──────────────────────────────┴───────────────┤
│ ⑥ PAPER ACCOUNT (capital, realized/unrealized, open R, margin) │ ⑦ OPEN   │
│                                                                │ POSITIONS│
├──────────────────────────────────────────────────────────────────────────────┤
│ ⑧ SERVICES (compact status pills: name · healthy/red · age)                 │
└──────────────────────────────────────────────────────────────────────────────┘
```

### 4.1 Market Pulse header + scrubber

- Shows selected cycle time, age, live indicator; **◀ / ▶** step through the
  day's snapshots, plus a dropdown/slider of cycle times.
- **Live** mode follows the newest snapshot; after scrubbing back, a badge
  "new snapshot at 10:10 — jump to live" appears instead of auto-jumping.
- Date selector (Today + prev date) for past days; state in URL hash
  (`#overview?cycle=10:05`).
- Keyboard ← → when the page is focused.

### 4.2 Index tiles (replaces old Market/DQ table)

Each tile merges Pulse data (LTP, % change, day **sparkline** built from the
day's snapshot series) with options context from the existing overview
indices (expiry, DTE business, chain `DQ` pill, agg age). Click → Market tab
for that index. The old "Market / data quality" table is removed (its content
lives in the tiles).

### 4.3 Top 5 / Bottom 5

- Two cards, one row: rank, symbol, LTP, % change coloured + horizontal % bar.
- Comparison with the **previous cycle**: `▲ new` entrants, rank up/down
  arrows, dropped-out names greyed at bottom (optional toggle "vs prev cycle").
- Clicking a stock opens a small **stock pulse drawer**: its LTP/% sparkline
  across the day's snapshots + its alerts for the date (reuses existing
  `/alerts/stock/{symbol}`).
- Empty state ("no gainers data in this snapshot").

### 4.4 World & FX / Commodities

- One card: **USA / Europe / Asia** rows (symbol · level · % change, green/red)
  and **Commodities & FX** (USDINR, Gold, Silver, Crude) beneath, with a
  symbol → tab filter (world data isn't in Market tab; display here).
- Compact 2-column inside the card on wide screens.

### 4.5 Paper Account + Open Positions

Keep existing cards (account KPIs + positions mini-table; full detail still in
Positions tab). Optionally add the snapshot's paper P&L/time when scrubbing
past cycles (show historical snapshot values in scrub mode, live in Live
mode).

### 4.6 Services

Shrunk to a compact status strip (pills: unit name + healthy/red + age;
click → Ops tab) instead of the full list card.

### 4.7 Removed from Overview

- **Latest decisions** → use Decisions tab (and alerts/toast for entry/exit).
- **Data & Ops** → use Ops tab (timers, capture, archive, shadow, backup).

---

## 5. Data flow / performance

- Overview SSE snapshot stays small: adds only `pulse_meta {latest_id, ts,
  cycle, date}`.
- On `latest_id` change (every 5 min): fetch `/api/v1/pulse/latest` +
  `/api/v1/pulse/day?date=`; update sparklines, tiles, movers, world.
- Scrub is client-side over the loaded day snapshots (no extra requests).
- `pulse.db` read via SQLite read-only, indexed by `(date, id)`; retention
  365 days; monthly prune in archive job.
- Before first snapshot of the day the tiles fall back to overview indices;
  movers/world show "waiting for next 5-min cycle".

---

## 6. Implementation slices

| Slice | Work | Effort |
|---|---|---|
| **O1** pulse capture | `lib/pulse.py` (SQLite + Redis latest + `pulse:new`), orchestrator `collect_*` refactor + `record_pulse` per cycle/EOD, stop 4 routine alerts, tests | ~1 d |
| **O2** API | `/api/v1/pulse/latest`, `/day`, `/snapshots/{id}`, `pulse_meta` in overview, read models + tests | ~0.5 d |
| **O3** Overview UI | New layout: Pulse hero + scrubber, merged index tiles with sparklines + DQ, top/bottom 5 with rank-change & stock drawer, world & commodities, compact services, remove latest-decisions/data-ops cards; rebuild bundle | ~1–1.5 d |
| **O4** verify | Deploy after close; first snapshots next 09:15 cycle; smoke; check alerts inbox no longer receives 4×5-min pings; EOD digest alert optional | ~0.5 d |

Total ≈ 3–3.5 days.

## 7. Open choices

- Keep EOD consolidated digest alert (one positional alert) or none —
  recommended one short digest.
- Show "vs previous cycle" rank changes by default (recommended on).
- Stock drawer from movers: inline panel (recommended) vs jump to Alerts
  Timeline.
- Index tile set: NIFTY, BANKNIFTY, FINNIFTY (whatever `index_token_obj_dict`
  carries) — same as current Index report.
