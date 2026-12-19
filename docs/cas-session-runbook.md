# CAS (Closing Auction Session) Session Runbook

## Working schedule (verify official SEBI/NSE/BSE circulars before enabling flags)

| Segment / contract | Continuous close | CAS / extended window | Final close |
|---|---:|---|---:|
| Cash equities (F&O-enabled) | 15:30 | ref 15:30–15:31; entry 15:31–15:36; match 15:36–15:40 | 15:40 |
| Cash equities (non-F&O) | 15:30 | none | 15:30 |
| Index spot (constituents CAS) | 15:30 | see probe | verify |
| Index futures/options — non-expiring | 15:30 | extended 15:30–15:45 | 15:45 |
| Index futures/options — expiring today | 15:30 | **no extension** | 15:30 |

Working assumptions (from Gemini; **unverified officially**): SEBI ref HO/47/11/11(3)2025-MRD-POD2/I/23843/2026 (15-Oct-2026), BSE notice 20261125-25, effective **2026-12-07**. Expiring index options settle on underlying 15:00–15:30 CTS VWAP.

## Single source of truth

`lib/market/session.py` (`get_schedule`, `phase`, `SessionSchedule`) is the only schedule source. Phases:
`PRE_OPEN`, `OPEN`, `CAS_REFERENCE`, `CAS_ENTRY`, `CAS_MATCH`, `FNO_EXTENDED`, `POST_CLOSE`, `CLOSED`, `UNKNOWN`.
Malformed overrides or invalid dates fail closed to `UNKNOWN` (no trading/settlement).

## Flags and Monday defaults

| Flag | Default | Meaning |
|---|---|---|
| `CAS_SESSION_ENABLED` | `false` | Master switch; false = legacy 15:30 close everywhere |
| `CAS_CAPTURE_EXTENDED` | `false` | Extend capture 15:30–15:45 (also requires master flag) |
| `CAS_MTM_EXTENDED` | `false` | Positional MTM/stops for non-expiring contracts 15:30–15:45 |
| `CAS_SETTLEMENT_VALIDATION` | `true` | Reject pre-cutoff/stale official close; non-blocking retry + state file |

`CAS_SESSION_ENABLED=false` on deploy Monday; service code is dark/legacy until probe review.

## Overrides

- Template: `data/market/session_overrides.yaml.example`
- Active file: `data/market/session_overrides.yaml` (`version: 1`, `days: {}`).
- Supported day keys: `closed`, `cas`, `cash_cas_end`, `fno_close`, `expiry_close`, `index_close_publish_after`, `expiry_day`, `regime` (`PRE_CAS_2026_12_07`/`CAS_2026_12_07`), `reason`.
- Owner-controlled edits only; malformed files/times fail closed.

## Monday 2026-12-21 probe (15:29–15:50 IST)

1. Confirm services healthy, `CAS_SESSION_ENABLED=false` (legacy behavior), `CAS_SETTLEMENT_VALIDATION=true`.
2. Run passive probe (no new Kite WS):
   `cd ~/StockAnalysis && .venv/bin/python -m tools.market.cas_probe --date 2026-12-21`
   Output: `data/ops/cas_probe_2026-12-21.jsonl` (5s rows; close check ~90s from 15:35–15:50).
3. Verify:
   - Do spot/index or non-expiring option `recv_ts`/`touch` change after 15:30?
   - Do futures/non-expiring options still update during 15:30–15:45?
   - When does ClosingIndexProvider return a fresh value?
4. Record evidence in the runbook/journal and review before flipping any flag.

## Activation checklist (after probe + official verification)

1. Verify circular dates/timings & settlement VWAP basis; update runbook/overrides if different.
2. Set `CAS_SESSION_ENABLED=true` first (legacy capture/MTM still bounded by their own flags); restart services during off-market.
3. Verify UI phase labels (`CAS · F&O EXT` / `POST-CLOSE`), watchdog observe-only in CAS, orchestrator/session windows, manifest split counts.
4. Enable `CAS_CAPTURE_EXTENDED=true`; confirm manifest `expected_chain_snapshots = (748+30)*live` and Ops completeness uses base+CAS counts.
5. Enable `CAS_MTM_EXTENDED=true` only after verifying fresh non-expiring quotes arrive during 15:30–15:45.
6. Confirm settlement validation waits until 15:35 expiry/15:46 non-expiry, retries 30→60→120→300s, and persists `data/paper/settlement_state.json`; fallback last tick only at ≥16:30 with single warning.
7. Add holiday/early-close/Muhurat overrides in `data/market/session_overrides.yaml` after exchange confirmation.

## Rollback

Set `CAS_SESSION_ENABLED=false` (and `CAS_CAPTURE_EXTENDED=false`, `CAS_MTM_EXTENDED=false`), restart services off-market. Legacy 15:30 behavior resumes; keep `CAS_SETTLEMENT_VALIDATION=true` for stale-close protection.

## Implementation map

- Schedule: `lib/market/session.py`
- UI: `services/ui/read_models.py`, `web/src/App.tsx`
- Feeds: `services/market_data/chain_recorder.py`, `tools/options_backtest/loader.py`, `tools/options_backtest/data_quality.py`, `services/analysis_engine/analyser/LiveOptionsHistory.py`
- Execution/ops: `lib/zerodha/ws_watchdog.py`, `services/orchestrator/main.py`, `services/data_gateway/main.py`, `services/volatility_engine/main.py`, `lib/notification/commands/system.py`
- Settlement/paper: `lib/market/closes.py`, `services/paper_trading/engine.py`, `services/paper_trading/main.py`, `services/market_data/contract_roller.py`
- Probe: `tools/market/cas_probe.py`, `scripts/cas_probe.py`
