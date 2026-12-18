"""Daily EOD warehouse helpers.

Two entry points:
- ``main()``: systemd timer (research-eod.timer, 18:30 IST) appends options/indices
  with a 2-day lookback for late bhavcopy publication.
- ``update_sector_indices()``: called from the orchestrator's 20:00 positional
  phase as a background task; ensures recent trading days have NSE
  ``sector_indices`` parquet files for the Sector Rotation RRG view.
"""
from __future__ import annotations

import time
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Callable
from zoneinfo import ZoneInfo

from lib.logging_util import get_logger

from .backfill import backfill
from .parsers import parse_sector_indices
from .sources import fetch_ind_close_text
from .store import has_day, write_dataset

logger = get_logger("eod_warehouse.daily")

IST = ZoneInfo("Asia/Kolkata")
DEFAULT_RETRIES = (0, 300, 900, 1800)   # seconds delays: 20:00, 20:05, 20:15, 20:30
SECTOR_DATASET = "sector_indices"


def main(argv: list[str] | None = None) -> int:
    today = date.today()
    stats = backfill(today - timedelta(days=2), today,
                     datasets=("options", "indices", "participant_oi", "options_bse"), pause=0.2)
    print(stats)
    return 0


def _default_trading_day_fn(day: date) -> bool:
    try:
        from common.market_calendar import is_trading_day
        return bool(is_trading_day(day))
    except Exception as exc:
        logger.warning("[sector-daily] trading-day check failed for %s: %s — falling back to weekdays", day, exc)
        return day.weekday() < 5


def recent_weekdays(today: date, days_back: int = 5) -> list[date]:
    days: list[date] = []
    cursor = today
    while len(days) < max(1, days_back):
        if cursor.weekday() < 5:
            days.append(cursor)
        cursor -= timedelta(days=1)
    return sorted(days)


def _validate_frame(df, target_iso: str) -> str | None:
    """Return error reason if parsed frame is unusable for the target date."""
    if df is None or getattr(df, "empty", True):
        return "empty frame"
    if "date" not in df.columns:
        return "missing date column"
    dates = {str(d) for d in df["date"].dropna().unique().tolist()}
    if dates != {target_iso}:
        return f"date mismatch (got {sorted(dates)[:3]}, expected {target_iso})"
    if "symbol" not in df.columns or "close" not in df.columns or df["close"].notna().sum() == 0:
        return "missing sector rows"
    return None


def update_sector_indices(*, days_back: int = 5, today: date | None = None,
                          retries: tuple[int, ...] = DEFAULT_RETRIES,
                          fetch: Callable[[date], str | None] = fetch_ind_close_text,
                          parser: Callable[[str], object] = parse_sector_indices,
                          writer: Callable = write_dataset,
                          root: str | Path | None = None,
                          sleep_fn: Callable[[float], None] = time.sleep,
                          trading_day_fn: Callable[[date], bool] | None = None,
                          force: bool = False) -> dict:
    """Ensure recent trading days have sector_indices data. Never raises."""
    trading_day_fn = trading_day_fn or _default_trading_day_fn
    today = today or datetime.now(IST).date()
    summary: dict = {
        "date": today.isoformat(),
        "written": [],
        "skipped": [],
        "holidays": [],
        "failed": [],
        "attempts": 0,
    }
    for day in recent_weekdays(today, days_back):
        try:
            if not trading_day_fn(day):
                summary["holidays"].append(day.isoformat())
                continue
            ds = day.isoformat()
            if not force and has_day(SECTOR_DATASET, ds, root):
                summary["skipped"].append(ds)
                continue
            written = False
            last_error = "not attempted"
            for delay in retries:
                if delay:
                    sleep_fn(delay)
                summary["attempts"] += 1
                try:
                    text = fetch(day)
                except Exception as exc:  # noqa: BLE001 - retryable network failure
                    last_error = f"fetch error: {exc}"
                    logger.debug("[sector-daily] fetch %s failed: %s", ds, exc)
                    continue
                if not text:
                    last_error = "archive missing"
                    continue
                try:
                    df = parser(text)
                except Exception as exc:  # noqa: BLE001 - retryable parse/temporary format
                    last_error = f"parse error: {exc}"
                    logger.debug("[sector-daily] parse %s failed: %s", ds, exc)
                    continue
                reason = _validate_frame(df, ds)
                if reason:
                    last_error = reason
                    logger.debug("[sector-daily] rejected %s: %s", ds, reason)
                    continue
                writer(SECTOR_DATASET, ds, df, root)
                summary["written"].append(ds)
                logger.info("[sector-daily] wrote %s (%d rows)", ds, len(df))
                written = True
                break
            if not written:
                summary["failed"].append(ds)
                logger.warning("[sector-daily] %s not written after %d attempt(s): %s",
                               ds, len(retries), last_error)
        except Exception as exc:  # noqa: BLE001 - daily capture must never break the caller
            summary["failed"].append(day.isoformat())
            logger.error("[sector-daily] unexpected error for %s: %s", day, exc, exc_info=True)
    return summary


if __name__ == "__main__":
    raise SystemExit(main())
