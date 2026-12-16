# Intraday options data capture (M2)

Status: **implemented** 2026-11-23 (chain/context/futures/index + manifest).
Updated 2026-12-16 (Phase 0): quote metadata columns, expiry-keyed live chains,
daily contract roll, verified archive before retention deletion, official
close files. Remaining: GIFT Nifty subscription, signal/trade export, EOD
summary, second expiry and raw tick log (Phase 1).
Code: `services/market_data/chain_recorder.py`.

## Why

The live chain is overwritten every second, so nothing could be backtested or
measured beyond EOD Bhavcopy. This records what the pipeline currently throws
away, point-in-time, so strategies and signals can be evaluated on history.

## Choices (approved)

| Choice | Value |
|---|---|
| Chain snapshot cadence | **30 s** |
| Depth | L5 for **CORE** legs (\|strike−spot\| ≤ 1 %), L5 for futures 1 s |
| Retention | **180 days** hot, then verified archive (`data/archive/options_history/`) |
| Format | **Parquet, zstd**, written directly on the server (`pyarrow`) |

## What is captured

| Tier | Rows | Cadence | Key columns |
|---|---|---|---|
| **chain** | one per option leg | 30 s | `snapshot_id, ts, ts_exchange, symbol, expiry, dte, strike, side, ltp, bid, ask, bid_qty, ask_qty, bid_qty1, ask_qty1, last_trade_ts, recv_ts, oi, open_oi, prev_oi, has_oi, volume, iv, iv_src, delta, gamma, theta, vega, iv_change, spot, is_core` + flattened `bid/ask_px_1..5, _qty_1..5, _ord_1..5`. The four quote-metadata columns (`bid_qty1, ask_qty1, last_trade_ts, recv_ts`) exist only in captures written after 2026-12-16; the loader treats them as optional |
| **context** | one per symbol snapshot | 30 s | `snapshot_id, ts, symbol, spot, future_price, fut_oi, fut_volume, vix, atm_strike, atm_straddle, live_pcr, pcr_window_pct, max_pain_strike, expiry, dte, option_tick_count` + Sensibull vol fields (`atm_iv_percentile, atm_iv_near, atm_iv_next, next_expiry, term_slope`, nullable on older days) |
| **futures** | one per contract | 1 s | `ts, symbol, expiry_key, ltp, oi, volume, change` + L5 depth columns |
| **index** | one per symbol | 10 s | `ts, symbol, ltp` (NIFTY/BANKNIFTY/SENSEX, INDIA_VIX, GIFTNIFTY when subscribed) |
| **eod manifest** | one per day | per flush | file/row counts, snapshots taken, expected snapshots |

Not captured (deliberate): every option tick, order-level data (unavailable),
full depth for all legs every second.

## Layout

```
data/options_history/
  chain/{SYM}/{YYYY-MM-DD}/{HHMM}.parquet
  context/{SYM}/{YYYY-MM-DD}/{HHMM}.parquet
  futures/{SYM}/{YYYY-MM-DD}/{HHMM}.parquet
  index/{YYYY-MM-DD}/{HHMM}.parquet
  eod/{YYYY-MM-DD}/manifest.json
data/archive/options_history/{YYYY-MM}/{YYYY-MM-DD}.tar.xz
data/archive/options_history/{YYYY-MM}/{YYYY-MM-DD}.manifest.json
data/eod/closes/{YYYY-MM-DD}/{SYMBOL}.json      # official closing index value (expiry settlement)
```

- One file per 5-minute flush; atomic write (`*.tmp` → rename).
- 30 s × 600 legs × 750 snapshots ≈ **40–60 MB/day/index** compressed;
  futures ~2 MB/day; ~150–200 MB/day total. 180 days ≈ 30 GB (112 GB free).
- `data/options_history/` is git-ignored and pulled by `make backup`.

## Interpretation rules

- `has_oi = false` → quote-mode peripheral leg; `oi` is last-known. Exclude
  from OI-flow calculations.
- `open_oi` is the session baseline; a mid-session restart resets it (no
  `open_oi_source` column yet — assume session start when capture began before
  09:15, otherwise note the restart).
- `iv_src = "sensibull"` when enriched; empty means no IV was present (compute
  from mid offline if needed).
- `ts_exchange` vs `ts`: feed latency; use `ts_exchange` for event studies and
  flag gaps > 5 s.
- **Expiry discipline:** `expiry` must be >= the capture date. A symbol-day
  with `expiry < date` is a stale-expiry day (the chain was not rolled) and is
  excluded from the strategy lab (`stale_expiry`). The contract roller now
  rolls at 08:30 and pre-rolls at 15:36 on expiry day; start-up selects the
  nearest unexpired expiry.
- **Quote metadata:** `bid_qty1`/`ask_qty1` are depth level-0 sizes (top of
  book). `bid_qty`/`ask_qty` remain cumulative day quantities — do not use them
  as depth. `last_trade_ts` is the epoch of the last trade; `recv_ts` is when
  market-data stored the tick. Quote age = `ts - recv_ts`, not the exchange
  timestamp. Policies: `lib/fno/quotes.py`.
- **Contaminated days** (power loss, WS stall, phantom credit) are listed in
  `tools/options_backtest/data_quality.py::CONTAMINATED_DAYS`; the backtester
  refuses them and the STR-0 shadow runner skips them.
- A leg missing from a snapshot means "not subscribed / no tick", not zero OI.
- Group analysis by `(date, expiry)`; moneyness is derived as
  `k = ln(strike / future_price)` from the context row.
- DTE 0 = expiry day; treat gamma/beta separately and exclude from
  multi-day statistics.
- 60 s/30 s cadence means intra-minute paths are not recoverable; only futures
  (1 s) have sub-minute resolution.

## How it runs

- Daemon thread inside `market-data`, active 09:15–15:30 on trading days.
- Reads in-process `TickStore` state (no Redis round-trip, no extra staleness)
  under the tick lock; never blocks the tick path.
- Flushes every 5 min and on shutdown/session end; stops itself below 5 GB free.
- Retention: directories older than 180 days are **archived before deletion**
  (`lib/archive.py`: one `.tar.xz` per day + manifest with file list, sizes,
  parquet row counts and SHA-256; the archive is re-opened and verified before
  the source is removed). On failure the source is kept and an error is logged.
  `research-archive.timer` runs `python -m scripts.archive_data --store all` at
  17:00 daily (options 180 d, analysis 365 d, decisions 730 d hot). Off-box copy
  is `scripts/backup_push.sh` + `research-backup.timer` (needs `BACKUP_TARGET`).
- The chain recorded is whatever expiry the market-data service has registered;
  keyed Redis hashes are `data:options_live:{SYM}:{EXP}` (legacy alias
  `data:options_live:{SYM}` is COPY-mirrored).
- `manifest.json` exposes capture quality (rows/files/snapshots vs expected).
- Pathological cases are caught and logged; capture failure never affects the
  live pipeline.

## Operations

- **Dependency:** `pyarrow==23.0.1`. `scripts/deploy.py` now runs
  `pip install -r requirements*.txt` on the server when a pull changes them.
- Disk: stop threshold 5 GB; alert via log (resource-monitor also watches disk).
- `make backup` pulls the tree; schedule it daily.

## How the data is used

1. **Signal outcome measurement** — forward returns at +15 m / +60 m / EOD and
   ATM-straddle change per signal → hit rate, expectancy; labels for X8.
2. **Strategy backtests** — delta condors, strangles, debit spreads, calendars
   with bid/ask fills and the paper-trading cost model.
3. **Indicator calibration** — IV rank, VRP, term structure, 25Δ skew, OI
   build-up, expected move vs realised.
4. **Execution research** — modelled vs book-walk fills, slippage by strike,
   liquidity band and time of day.
5. **Risk/stress** — reprice books on recorded paths; max adverse excursion.
6. **Model monitoring** — PINN/SSVI fair-vs-market IV and arbitrage audits.

## Remaining work

- **GIFT Nifty subscription**: recorder already captures it when the tick
  object exists; the NSEIX token registration/subscription is still to wire.
- **Signal/trade export (Tier E)**: signals live in Redis streams and trades in
  SQLite; add a daily exporter so outcomes can be joined to `signal_id`.
- **EOD summary (Tier F)**: daily per-symbol summary (ATM IV, IV rank, PCR,
  max pain, VIX) derived from the raw files.
| `atm_iv_percentile` | nearest expiry's vendor 252-day IV percentile (0-100) |
| `atm_iv_near` | nearest expiry ATM IV (%) |
| `atm_iv_next` | next expiry ATM IV (%) |
| `next_expiry` | ISO date of the expiry used for `atm_iv_next` |
| `term_slope` | `atm_iv_next - atm_iv_near` (vol points) |
