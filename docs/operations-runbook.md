# Operations runbook (Phase 0)

| Item | Where | Setup / verify |
|---|---|---|
| WS watchdog | `configs/stockanalysis-market-data.service` env `WS_WATCHDOG_MODE` | `observe` default; set `enforce` after a clean session |
| Research archive | `research-archive.timer` (17:00) | `systemctl enable --now research-archive.timer`; dry-run: `.venv/bin/python -m scripts.archive_data --store all --dry-run` |
| Off-box backup | `research-backup.timer` (19:00) → `scripts/backup_push.sh` | set `BACKUP_TARGET=user@host:/path` in `.env`; run once manually and diff file counts |
| External heartbeat | `HEALTHCHECK_PING_URL` in `.env`; market-data heartbeat pings every 30 s | healthchecks.io check with 5 min grace, alerts to phone/email; stop the service once to confirm the alert fires |
| UPS | physical | UPS for box + router, clean-shutdown hook (nut); test by pulling mains |
| Sector Rotation · RRG | Day Info → **Sector Rotation · RRG** sub-tab. EOD warehouse dataset `sector_indices` (NSE `ind_close_all`: curated Nifty sector indices + NIFTY benchmarks, 36 sectors) → `lib/sector_rrg.py` → `/api/v1/sector-rotation/rrg?benchmark=NIFTY&timeframe=daily\|weekly&tail=6&lookback=20`. Backfill/refresh: `.venv/bin/python -m tools.eod_warehouse backfill --from <start> --to <end> --datasets sector_indices`. | Verify `python -m tools.eod_warehouse status` shows `sector_indices` days; API returns sectors with `current.quadrant`/`tail`; RRG Settings (benchmark, daily/weekly, tail, date, sector toggles) render; stock detail/Day Info unaffected. |
| Alerts grouped performance | Daily compact score index at `data/analysis_history/_scores/<date>.json` (written incrementally by `ResultRecorder.flush()`; backfill with `.venv/bin/python scripts/score_index.py --data-dir data`). `/api/v1/alerts/grouped` returns compact `spark` (≤24 numbers) instead of full `score_series`; full series stays on `/api/v1/alerts/stock/{symbol}`. UI caches grouped responses 15s keyed by an alerts-DB version tuple; GZip enabled (≥1 KB); SQLite indexes `(kind, ts, id)` and `(UPPER(symbol), ts)`. | Verify index files exist for trading dates; `GET /api/v1/alerts/grouped?date=<today>&kind=intraday` returns `<200 ms` warm; new alert/mark-read invalidates cache immediately; stock detail chart unchanged. |
| Alerts + ops-only Telegram | `notification-service` alert hub → `data/alerts.db` stores structured `payload_json` v2 only (no rendered text); Telegram is ops-only (`system` CRITICAL/HIGH + ops action_required; trading/signal/paper/session never) via the single **Stock Notification Channel** (`TELEGRAM_OPS_TOKEN/CHAT_ID`, fallback `TELEGRAM_ALERTS_*`). Legacy intraday/positional/live-options bot tokens are not used for alerts. `ALERT_TELEGRAM_MODE=ops_only|off`, `TELEGRAM_OPS_ENABLED=true|false`. | Verify `redis-cli HGET service:registry:notification-service alert_mode`; routine trading alert appears in dashboard inbox with no Telegram send; `POST /api/v1/alerts/test-escalation` reaches the Stock Notification Channel. Maintenance: `scripts/alert_maintenance.py --backfill --clear-text --purge --vacuum`. |
| Operator UI (UI-0) | `stockanalysis-ui.service` on 127.0.0.1:8787 | `.venv/bin/python -m services.ui.auth hash-password` -> `UI_PASSWORD_HASH=` and `gen-secret` -> `UI_SESSION_SECRET=` in server `.env`; `sudo -n systemctl link /home/hacker/StockAnalysis/configs/stockanalysis-ui.service && sudo -n systemctl enable --now stockanalysis-ui`; expose privately: `sudo tailscale serve --bg 8787` (or `--bg http://127.0.0.1:8787`); open `https://<host>.<tailnet>.ts.net`. Never expose publicly |

## Monthly restore drill

1. Pick the latest archive: `ls data/archive/options_history/*/`.
2. Restore into a temp dir: `.venv/bin/python -c "from lib.archive import restore_archive; from pathlib import Path; restore_archive(Path('<archive>.tar.xz'), Path('/tmp/restore'))"`.
3. Verify the manifest row counts against `pyarrow.parquet` on the restored files.
4. Restore the ledger DB from the backup target into a temp dir and open it read-only.
5. Record date, operator and outcome in the programme plan.
