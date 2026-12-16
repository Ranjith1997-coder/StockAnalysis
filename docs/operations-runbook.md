# Operations runbook (Phase 0)

| Item | Where | Setup / verify |
|---|---|---|
| WS watchdog | `configs/stockanalysis-market-data.service` env `WS_WATCHDOG_MODE` | `observe` default; set `enforce` after a clean session |
| Research archive | `research-archive.timer` (17:00) | `systemctl enable --now research-archive.timer`; dry-run: `.venv/bin/python -m scripts.archive_data --store all --dry-run` |
| Off-box backup | `research-backup.timer` (19:00) → `scripts/backup_push.sh` | set `BACKUP_TARGET=user@host:/path` in `.env`; run once manually and diff file counts |
| External heartbeat | `HEALTHCHECK_PING_URL` in `.env`; market-data heartbeat pings every 30 s | healthchecks.io check with 5 min grace, alerts to phone/email; stop the service once to confirm the alert fires |
| UPS | physical | UPS for box + router, clean-shutdown hook (nut); test by pulling mains |

## Monthly restore drill

1. Pick the latest archive: `ls data/archive/options_history/*/`.
2. Restore into a temp dir: `.venv/bin/python -c "from lib.archive import restore_archive; from pathlib import Path; restore_archive(Path('<archive>.tar.xz'), Path('/tmp/restore'))"`.
3. Verify the manifest row counts against `pyarrow.parquet` on the restored files.
4. Restore the ledger DB from the backup target into a temp dir and open it read-only.
5. Record date, operator and outcome in the programme plan.
