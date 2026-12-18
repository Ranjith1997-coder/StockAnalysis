"""Backfill loop: iterate weekdays, download, parse, store (idempotent)."""
from __future__ import annotations

from datetime import date, timedelta

from lib.logging_util import get_logger

from .parsers import parse_fo_bhavcopy, parse_ind_close, parse_participant_oi, parse_sector_indices
from .sources import (
    fetch_bse_fo_bhavcopy_text,
    fetch_fo_bhavcopy_text,
    fetch_ind_close_text,
    fetch_participant_oi_text,
    fetch_url,
    polite_pause,
)
from .store import has_day, write_dataset

logger = get_logger("eod_warehouse.backfill")


def _as_date(value) -> date:
    return value if isinstance(value, date) else date.fromisoformat(str(value)[:10])


def iter_weekdays(start: date, end: date):
    day = start
    while day <= end:
        if day.weekday() < 5:
            yield day
        day += timedelta(days=1)


def backfill(start, end, datasets=("options", "indices"), root=None, force: bool = False,
             dry_run: bool = False, fetch_fo=fetch_url, fetch_ind=fetch_url,
             fetch_poi=fetch_url, fetch_bse=fetch_url, pause: float = 0.0, progress=None) -> dict:
    """Download and store each weekday in [start, end]. Holidays simply miss."""
    start, end = _as_date(start), _as_date(end)
    stats = {
        "written": {d: 0 for d in datasets},
        "missing": {d: 0 for d in datasets},
        "skipped": {d: 0 for d in datasets},
        "would_write": {d: 0 for d in datasets},
    }
    for day in iter_weekdays(start, end):
        ds = day.isoformat()
        for dataset in datasets:
            if not force and has_day(dataset, ds, root):
                stats["skipped"][dataset] += 1
                continue
            if dry_run:
                stats["would_write"][dataset] += 1
                continue
            if dataset == "options":
                text = fetch_fo_bhavcopy_text(day, fetch=fetch_fo)
                if not text:
                    stats["missing"][dataset] += 1
                    continue
                try:
                    df = parse_fo_bhavcopy(text)
                except Exception as exc:
                    logger.warning("[eod] %s parse failed: %s", ds, exc)
                    stats["missing"][dataset] += 1
                    continue
                if df.empty:
                    stats["missing"][dataset] += 1
                    continue
                write_dataset("options", ds, df, root)
            elif dataset == "options_bse":
                text = fetch_bse_fo_bhavcopy_text(day, fetch=fetch_bse)
                if not text:
                    stats["missing"][dataset] += 1
                    continue
                try:
                    df = parse_fo_bhavcopy(text)
                except Exception as exc:
                    logger.warning("[eod] %s BSE parse failed: %s", ds, exc)
                    stats["missing"][dataset] += 1
                    continue
                df = df[df["symbol"] == "SENSEX"]
                if df.empty:
                    stats["missing"][dataset] += 1
                    continue
                write_dataset("options_bse", ds, df, root)
            elif dataset == "participant_oi":
                text = fetch_participant_oi_text(day, fetch=fetch_poi)
                if not text:
                    stats["missing"][dataset] += 1
                    continue
                try:
                    df = parse_participant_oi(text, ds)
                except Exception as exc:
                    logger.warning("[eod] %s participant OI parse failed: %s", ds, exc)
                    stats["missing"][dataset] += 1
                    continue
                if df.empty:
                    stats["missing"][dataset] += 1
                    continue
                write_dataset("participant_oi", ds, df, root)
            else:
                text = fetch_ind_close_text(day, fetch=fetch_ind)
                if not text:
                    stats["missing"][dataset] += 1
                    continue
                try:
                    parser = parse_sector_indices if dataset == "sector_indices" else parse_ind_close
                    df = parser(text)
                except Exception as exc:
                    logger.warning("[eod] %s index parse failed: %s", ds, exc)
                    stats["missing"][dataset] += 1
                    continue
                if df.empty:
                    stats["missing"][dataset] += 1
                    continue
                write_dataset(dataset, ds, df, root)
            stats["written"][dataset] += 1
            if progress and stats["written"][dataset] % 25 == 0:
                progress(dataset, ds, stats)
            if pause:
                polite_pause(pause)
    return stats
