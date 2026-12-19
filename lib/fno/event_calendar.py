"""I14: read-only scheduled event calendar status (display context only)."""
from __future__ import annotations

import csv
from datetime import date, datetime, timedelta
from pathlib import Path

from lib.logging_util import get_logger

logger = get_logger("fno.event_calendar")

DEFAULT_CSV = Path(__file__).resolve().parents[2] / "data" / "events_2027.csv"


def _as_bool(value) -> bool:
    return str(value or "").strip().lower() in {"1", "true", "yes", "y"}


def _target_iso(target_date) -> str | None:
    if isinstance(target_date, datetime):
        return target_date.date().isoformat()
    if isinstance(target_date, date):
        return target_date.isoformat()
    try:
        return date.fromisoformat(str(target_date)[:10]).isoformat()
    except (TypeError, ValueError) as exc:
        logger.debug("[event_calendar] invalid target date %r: %s", target_date, exc)
        return None


def get_event_status(target_date, csv_path: Path | None = None) -> dict:
    target_iso = _target_iso(target_date)
    result = {
        "date": target_iso,
        "tier": "NONE",
        "stand_down_intraday": False,
        "has_tentative": False,
        "events": [],
    }
    if target_iso is None:
        return result
    events = [_normalize_row(row, target_iso) for row in _read_rows(csv_path)
              if str(row.get("event_date") or "").strip() == target_iso]
    if not events:
        return result
    tiers = {e["tier"] for e in events}
    result["tier"] = "1" if "1" in tiers else ("2" if "2" in tiers else "NONE")
    result["stand_down_intraday"] = any(
        e["tier"] == "1" and e["stand_down_intraday"] and not e["is_tentative"]
        for e in events
    )
    result["has_tentative"] = any(e["is_tentative"] for e in events)
    result["events"] = events
    return result


def _read_rows(csv_path: Path | None):
    path = Path(csv_path) if csv_path is not None else DEFAULT_CSV
    try:
        with open(path, newline="", encoding="utf-8") as fh:
            reader = csv.DictReader(fh)
            if not reader.fieldnames or "event_date" not in reader.fieldnames:
                return []
            return list(reader)
    except (OSError, UnicodeError, csv.Error) as exc:
        logger.debug("[event_calendar] unreadable %s: %s", path, exc)
        return []


def _normalize_row(row: dict, event_date: str) -> dict:
    return {
        "event_date": event_date,
        "event_ts_ist": str(row.get("event_ts_ist") or "").strip(),
        "event_name": str(row.get("event_name") or "").strip(),
        "region": str(row.get("region") or "").strip(),
        "tier": str(row.get("tier") or "").strip() or "NONE",
        "stand_down_intraday": _as_bool(row.get("stand_down_intraday")),
        "is_tentative": _as_bool(row.get("is_tentative")),
        "known_since": str(row.get("known_since") or "").strip(),
        "consensus": str(row.get("consensus") or "").strip(),
        "actual": str(row.get("actual") or "").strip(),
    }


def get_upcoming_events(from_date, days: int = 14, csv_path: Path | None = None) -> list[dict]:
    start_iso = _target_iso(from_date)
    if start_iso is None:
        return []
    try:
        start = date.fromisoformat(start_iso)
        span = max(0, int(days))
    except (TypeError, ValueError) as exc:
        logger.debug("[event_calendar] invalid upcoming window %r/%r: %s", from_date, days, exc)
        return []
    end_iso = (start + timedelta(days=span)).isoformat()
    out = []
    for row in _read_rows(csv_path):
        ed = str(row.get("event_date") or "").strip()
        if not ed or ed < start_iso or ed > end_iso:
            continue
        try:
            date.fromisoformat(ed)
        except ValueError as exc:
            logger.debug("[event_calendar] invalid event date %r skipped: %s", ed, exc)
            continue
        out.append(_normalize_row(row, ed))
    out.sort(key=lambda e: (e["event_date"], e["event_ts_ist"]))
    return out[:20]
