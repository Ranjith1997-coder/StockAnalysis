# Overview — simplify pulse header + live world/commodity quotes after Indian hours

Status: **implemented (W1–W3)** · 2026-12-17 · Follows
[`overview-pulse-design.md`](./overview-pulse-design.md).

Owner decisions:
- **Remove** the Market Pulse header controls: cycle-time dropdown, ◀ ▶,
  "Live (hh:mm)", date picker. Overview shows the latest data only — no
  snapshot navigation in the UI (history remains in `data/pulse.db` for
  research only).
- World markets and commodities/FX trade after Indian hours; they must show
  **latest live data with open/closed status**, **without saving that data**
  (no DB/file persistence — ephemeral cache only).
- Indian-market sections are frozen after 15:30 IST (they are session data).

---

## 1. Why it behaves like this today

| Piece | Behaviour |
|---|---|
| Overview header | Scrubber across `pulse_snapshots` (cycle select, ◀ ▶, Live, date) — built for history browsing; not wanted |
| Orchestrator | Records a pulse snapshot after each 5-min intraday cycle (09:15–15:30) + a final EOD snapshot. Nothing after that → indices/movers frozen (correct), world/commodities frozen too (wrong) |
| data-gateway yfinance | `_determine_fetch_action`: fetch 5-min bars only 09:15–15:30 IST; 19:00–19:30 positional once; otherwise `sleep_until_open`/`idle`. Global indices/commodities are **not refreshed after Indian hours** |

---

## 2. Target behaviour

| Data | When Indian market open | When Indian market closed | Storage |
|---|---|---|---|
| Index tiles, top/bottom 5, breadth, paper | live pulse snapshot (5-min) | **frozen final snapshot** — label "Market closed · final values 15:30 IST" | pulse.db (session only, unchanged) |
| **World markets (USA / Europe / Asia)** | live quotes | **live quotes, refreshed after hours** | **not saved** — Redis ephemeral cache (TTL) only |
| **Commodities (Gold, Silver, Copper, Crude) & FX (USDINR)** | live quotes | **live quotes, refreshed after hours** | not saved — ephemeral only |
| Market open/closed status | per venue (zoneinfo exchange hours) | same | computed on read, not stored |

No more new pulse snapshots are written after the final EOD snapshot; the
recorder only runs during Indian session + one EOD snapshot (today the EOD
path on restart also wrote one — restrict `_build_pulse_snapshot` saving to
session/EOD only).

---

## 3. Header simplification

Replace the right-side controls of the Market Pulse card with one status pill:

- Session open: `LIVE · updated 12s ago` (green).
- After close: `Market closed · final snapshot 15:30 IST` (slate) and small
  `as of <EOD ts>`.
No dropdown, no ◀ ▶, no Live button, no date input, no cycle label. Previous
days remain available only through the API/DB (not UI).

If an old cycle was mid-step in URL, ignore; state removed.

---

## 4. Live world/commodities (no persistence)

```
yfinance (global indices + commodities + USDINR)
   │  after hours: refresh every 5 min   (during session: same cycle as today)
   ▼
data-gateway  ──► Redis `data:live_quotes`  (JSON, TTL 20 min — ephemeral, no DB/files)
                       │
stockanalysis-ui GET /api/v1/market/live-global
   ├─ reads data:live_quotes (latest values + provider as_of)
   ├─ computes open/closed per venue via lib/market_hours.py (zoneinfo, IST/UTC safe)
   └─ returns groups {USA, Europe, Asia, Commodities, FX} with per-row open flag + local time
                       │
Overview "World markets & Commodities" card — polls every 30–60 s (all day, incl. after hours)
```

### 4.1 data-gateway changes

- `_determine_fetch_action` outside 09:15–15:30: instead of pure
  `sleep_until_open`/`idle`, wake every **5 min** and run a light
  `fetch_live_global()` for the yfinance **global indices + commodity + FX**
  symbol set only (~15 tickers, period `1d`, interval `5m`/last close) —
  no stock/option fetch, no initial-history rebuild.
- During market hours the existing cycle fetch also updates the same key.
- Writes only `data:live_quotes` (single Redis string, TTL 1200 s) —
  **never** pulse.db, daily_info, or files. On Redis loss it is simply
  refetched.
- Weekend: optional same 5-min loop (or skip when all venues closed — values
  equal last close anyway; cheap either way → run always, data is tiny).

### 4.2 Venue open/closed rules (`lib/market_hours.py`)

Pure `is_market_open(venue, now_utc) -> bool` + `local_time` (zoneinfo):

| Venue | Symbols | Session (local, Mon–Fri) | TZ |
|---|---|---|---|
| India (NSE) | NIFTY/BANKNIFTY/SENSEX | 09:15–15:30 (use trading-day calendar) | Asia/Kolkata |
| USA (NYSE/NASDAQ) | SPX, DJI, NASDAQ | 09:30–16:00 | America/New_York |
| Europe — London | FTSE | 08:00–16:30 | Europe/London |
| Europe — Xetra/Euronext | DAX, CAC40 | 09:00–17:30 | Europe/Berlin / Paris |
| Asia — Tokyo | NIKKEI | 09:00–15:30 (lunch 11:30–12:30 optional flag) | Asia/Tokyo |
| Asia — Hong Kong | HSI | 09:30–16:00 | Asia/Hong_Kong |
| Asia — Shanghai | SSEC | 09:30–15:00 | Asia/Shanghai |
| Asia — Seoul | KOSPI | 09:00–15:30 | Asia/Seoul |
| Commodities (COMEX/NYMEX) | GOLD, SILVER, COPPER, CRUDEOIL | Sun 18:00 – Fri 17:00, daily break 17:00–18:00 | America/New_York |
| FX | USDINR | Sun 17:00 – Fri 17:00 | America/New_York |

- Country holidays are not modelled initially (weekend + session window only);
  add later from DAT-6 calendar. DST handled automatically by zoneinfo.
- Asia card shows **per-symbol** open/closed (Tokyo can be closed while
  Shanghai open); USA/Europe/Commodities/FX a group badge + per-row is fine.

### 4.3 API response

`GET /api/v1/market/live-global`:

```json
{"schema_version":1,"as_of":"2026-12-17T22:55:10+05:30",
 "source":"yfinance","stale":false,"age_s":42,
 "groups":{
   "USA":{"open":false,"local_time":"12:25","rows":[
      {"symbol":"SPX","price":7160.36,"chg_pct":2.67,"venue":"NYSE","open":false}, ...]},
   "Europe":{"open":false,"local_time":"17:25","rows":[...]},
   "Asia":{"open":false,"rows":[
      {"symbol":"NIKKEI","price":58033.11,"chg_pct":0.0,"venue":"TSE","open":false}, ...]},
   "Commodities":{"open":true,"local_time":"12:25 ET","rows":[
      {"symbol":"GOLD","price":3706.6,"chg_pct":1.86,"venue":"COMEX","open":true}, ...]},
   "FX":{"open":true,"rows":[{"symbol":"USDINR", ...}]}}}
```

- Reads `data:live_quotes`; if missing/stale (> 20 min) → `stale:true` and
  fallback to a short-TTL (30 s) direct yfinance fetch in the UI backend
  (still no persistence); if that fails too, return the last pulse snapshot’s
  world/commodity values flagged `stale:true`.
- `open` flags computed fresh on each request (no storage).
- Optional SSE/caching: endpoint cached 15 s server-side; UI polls every 30 s
  and hides the spinner on unchanged payloads.

### 4.4 UI — Overview

- Market Pulse card: remove scrubber/controls; show title + status pill
  (`LIVE · updated …` or `Market closed · final snapshot 15:30 IST`) and the
  as-of time of the last snapshot. Index tiles, gainers/losers, breadth
  continue to come from the latest pulse snapshot (session data; frozen after
  close, label "final").
- **World markets & Commodities card** switches from snapshot data to
  `/api/v1/market/live-global`:
  - Group headers with **Open/Closed** pill (green "Open · 12:25 ET" /
    slate "Closed · 17:25") and local time.
  - Rows: symbol, price, % change coloured; when closed show last close
    (`closed`).
  - Card header: `Live · updated 40s ago` (or `stale` amber) — refreshes
    after 15:30 and on weekends while markets trade elsewhere.
  - No saving anywhere: values vanish on reload; refetched.
- If the user opens Overview before 09:15: indices/movers show the previous
  final snapshot (or fallback from overview); world/commodities are live.

---

## 5. Changes vs current code

1. `web/src/App.tsx` OverviewPage: remove `cycleIdx/followLive/pulseDate`
   scrubber state & controls; keep fetching latest pulse day (or latest
   snapshot) for tiles/movers with no navigation; status pill from market
   phase; World/Commodities card now uses `/api/v1/market/live-global` with
   its own 30 s poll.
2. `lib/pulse.py` / orchestrator: only write snapshots during Indian session
   cycles (and one EOD snapshot already produced by the EOD flow; skip
   recording while market closed at other times, e.g. service restarts at
   midnight → no extra "c0" snapshots).
3. `lib/market_hours.py`: venue session windows + `is_market_open`.
4. `services/data_gateway/main.py` + `yfinance_fetcher.py`: after-hours
   5-min `fetch_live_global()` (global+commodity+FX symbols only) →
   `data:live_quotes` (Redis string, TTL 1200 s). Same writer called from the
   in-session cycle.
5. `services/ui/read_models.py` + `main.py`: `get_live_global()` read model
   (Redis + fallback) and `GET /api/v1/market/live-global`; tests for venue
   hours + response shape + stale fallback.
6. Tests: market-hours unit tests (DST/winter-summer US, Tokyo vs Shanghai
   split, commodity break, FX weekend), live-global API (cached/stale),
   Overview UI build.

---

## 6. Slices

| Slice | Work | Effort |
|---|---|---|
| **W1** | Remove pulse scrubber/dropdown/date/Live from Overview; status pill + "final snapshot" labelling; restrict snapshot writes to Indian session (+EOD) | ~0.5 d |
| **W2** | `lib/market_hours.py` venue calendar + tests; `data-gateway` after-hours live-global writer (Redis ephemeral); UI backend `/api/v1/market/live-global` (+ fallback, 15 s cache) + tests | ~1 d |
| **W3** | Overview World/Commodities card wired to live endpoint (open/closed pills, local time, 30 s poll, stale badge), rebuild bundle; deploy after close; verify outside hours (US/commodity rows updating, statuses correct), smoke | ~0.5 d |

Total ≈ 2 days.

## 7. Open choices

- Refresh cadence outside hours: 5 min (recommended; yfinance-friendly) vs 1 min.
- Show local market time next to Open/Closed (recommended yes).
- Keep `pulse.db` history (for research) but no UI navigation — recommended.
- Asia grouping: per-symbol status (recommended) vs single region badge.
