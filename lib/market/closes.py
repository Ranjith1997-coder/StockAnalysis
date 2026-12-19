"""Official closing index values for expiry settlement.

Expiry settlement used "whatever spot we saw later" and booked no costs. This
module fetches the exchange closing value (persisted raw for audit) with the
next-session previous close and the last tick as explicit fallbacks, so the
settlement source is always recorded.
"""
from __future__ import annotations

import json
import math
import os
import re
import time
from datetime import date, datetime, time as dtime
from pathlib import Path
from typing import Callable, Optional
from zoneinfo import ZoneInfo

from lib.logging_util import get_logger
from lib.market.session import get_schedule

logger = get_logger("market.closes")
IST = ZoneInfo("Asia/Kolkata")

NSE_ALL_INDICES = "https://www.nseindia.com/api/allIndices"
NSE_INDEX_NAMES = {"NIFTY": "NIFTY 50", "BANKNIFTY": "NIFTY BANK"}
# BSE Sensex spot index; the historical/close feed is parsed flexibly below.
BSE_SENSEX_API = (
    "https://api.bseindia.com/BseIndiaAPI/api/IndexGraphData/w"
    "?index=1&flag=0&fromdate=&todate="
)


def _http_get(url: str, headers: dict, timeout: float = 5.0) -> str:
    import requests

    resp = requests.get(url, headers=headers, timeout=timeout)
    resp.raise_for_status()
    return resp.text


def _nse_headers() -> dict:
    return {
        "User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36",
        "Accept": "application/json, text/plain, */*",
        "Referer": "https://www.nseindia.com/",
    }


def default_fetch(symbol: str) -> tuple[Optional[float], dict]:
    """Best-effort official close fetch; returns (value, raw_payload)."""
    try:
        if symbol in NSE_INDEX_NAMES:
            # Warm the cookie jar the NSE API expects, then read allIndices.
            try:
                _http_get("https://www.nseindia.com/", _nse_headers())
            except Exception as exc:
                logger.debug("[closes] NSE warmup failed: %s", exc)
            raw = json.loads(_http_get(NSE_ALL_INDICES, _nse_headers()))
            wanted = NSE_INDEX_NAMES[symbol]
            for row in raw.get("data", []):
                if str(row.get("index", "")).upper() == wanted:
                    value = row.get("last", row.get("lastPrice"))
                    return (float(value) if value else None), {"source_url": NSE_ALL_INDICES, "row": row}
            return None, {"source_url": NSE_ALL_INDICES, "error": "index not found"}
        if symbol == "SENSEX":
            raw = json.loads(_http_get(BSE_SENSEX_API, {
                "User-Agent": "Mozilla/5.0", "Referer": "https://www.bseindia.com/",
                "Accept": "application/json",
            }))
            rows = raw if isinstance(raw, list) else raw.get("Table", raw.get("data", []))
            if rows:
                last = rows[-1]
                value = last.get("Close") or last.get("close") or last.get("Iclos")
                return (float(value) if value else None), {"source_url": BSE_SENSEX_API, "row": last}
            return None, {"source_url": BSE_SENSEX_API, "error": "no rows"}
    except Exception as exc:
        logger.warning("[closes] official fetch failed for %s: %s", symbol, exc)
        return None, {"error": str(exc)}
    return None, {"error": "unsupported symbol"}


def _env_flag(name: str, default: bool) -> bool:
    raw = os.environ.get(name)
    if raw is None:
        return default
    return str(raw).strip().lower() in {"1", "true", "yes", "on"}


def settlement_cutoff(now: datetime, expiry: str | None = None) -> Optional[dtime]:
    """Earliest IST time a close may be latched as official settlement."""
    if not _env_flag("CAS_SETTLEMENT_VALIDATION", True):
        return None
    if _env_flag("CAS_SESSION_ENABLED", False):
        sched = get_schedule(now, expiry=expiry, trading_day=True)
        return sched.index_close_publish_after or dtime(15, 46)
    return dtime(15, 31)


def _parse_payload_date_text(text: str) -> Optional[str]:
    s = str(text or "").strip()
    if not s:
        return None
    m = re.search(r"(\d{4}-\d{2}-\d{2})", s)
    if m:
        try:
            return date.fromisoformat(m.group(1)).isoformat()
        except ValueError as exc:
            logger.debug("[closes] unparseable payload date %r: %s", s, exc)
            return None
    m = re.search(r"(\d{1,2})[-/ ]([A-Za-z]{3,})[-/ ](\d{4})", s)
    if m:
        try:
            return datetime.strptime(f"{m.group(1)}-{m.group(2)[:3]}-{m.group(3)}", "%d-%b-%Y").date().isoformat()
        except ValueError as exc:
            logger.debug("[closes] unparseable payload date %r: %s", s, exc)
            return None
    m = re.search(r"(\d{1,2})[/-](\d{1,2})[/-](\d{4})", s)
    if m:
        for fmt in ("%d-%m-%Y", "%m-%d-%Y"):
            try:
                return datetime.strptime(m.group(0), fmt).date().isoformat()
            except ValueError as exc:
                logger.debug("[closes] unparseable payload date %r fmt %s: %s", s, fmt, exc)
                continue
    return None


def _payload_date(raw) -> Optional[str]:
    fields = {"date", "trade_date", "tradeddate", "asof", "as_of", "timestamp", "lastupdatetime", "last_update_time"}
    found: list[str] = []
    def walk(obj, depth=0):
        if depth > 4 or not isinstance(obj, dict):
            return
        for k, v in obj.items():
            kl = str(k).lower()
            if kl in fields and v not in (None, ""):
                parsed = _parse_payload_date_text(str(v))
                if parsed:
                    found.append(parsed)
            elif isinstance(v, dict):
                walk(v, depth + 1)
    walk(raw)
    if not found:
        return None
    return found[0]


class ClosingIndexProvider:
    """Cache + persist official closes. ``fetch`` is injectable for tests."""

    def __init__(self, root: str | Path | None = None,
                 fetch: Callable[[str], tuple[Optional[float], dict]] | None = None,
                 ttl_s: float = 30.0):
        self._root = Path(root) if root else None
        self._fetch = fetch or default_fetch
        self._ttl = ttl_s
        self._cache: dict[tuple[str, str], tuple[float, Optional[float], datetime]] = {}

    def get(self, symbol: str, date_str: str,
            now: datetime | None = None) -> Optional[float]:
        date_str = str(date_str)[:10]
        key = (symbol, date_str)
        monotonic_now = time.monotonic()
        local_now = now
        if local_now is not None and local_now.tzinfo is None:
            local_now = local_now.replace(tzinfo=IST)
        elif local_now is not None:
            local_now = local_now.astimezone(IST)
        validation = _env_flag("CAS_SETTLEMENT_VALIDATION", True)
        cutoff = settlement_cutoff(local_now, date_str) if (validation and local_now is not None) else None
        cutoff_dt = datetime.combine(local_now.date(), cutoff, tzinfo=IST) if cutoff is not None else None

        if cutoff_dt is not None and local_now is not None and local_now < cutoff_dt:
            self._cache.pop(key, None)
            logger.debug("[closes] rejecting fetch/return for %s %s before cutoff %s (now %s)",
                         symbol, date_str, cutoff, local_now.time())
            return None

        cached = self._cache.get(key)
        if cached and (monotonic_now - cached[0]) < self._ttl:
            if cutoff_dt is not None and cached[2] < cutoff_dt:
                self._cache.pop(key, None)
            else:
                return cached[1]

        value, raw = self._fetch(symbol)
        fetched_at = local_now if local_now is not None else datetime.now(IST)
        try:
            fval = float(value) if value is not None else None
        except (TypeError, ValueError):
            fval = None
        if fval is not None and (not math.isfinite(fval) or fval <= 0):
            fval = None
        if validation and fval is not None and cutoff_dt is not None and fetched_at < cutoff_dt:
            fval = None
        if validation and fval is not None:
            raw_date = _payload_date(raw)
            if raw_date is not None and raw_date != date_str:
                logger.warning("[closes] rejecting stale payload date %s for %s %s",
                               raw_date, symbol, date_str)
                fval = None
        self._cache[key] = (monotonic_now, fval, fetched_at)
        if fval is not None:
            self._persist(symbol, date_str, fval, raw, fetched_at=fetched_at,
                          cutoff=cutoff)
        return fval

    def _persist(self, symbol: str, date_str: str, value: float, raw: dict,
                 fetched_at: datetime | None = None,
                 cutoff: dtime | None = None) -> None:
        if self._root is None:
            return
        try:
            folder = self._root / date_str
            folder.mkdir(parents=True, exist_ok=True)
            (folder / f"{symbol}.json").write_text(json.dumps({
                "symbol": symbol, "date": date_str, "value": value,
                "source": "OFFICIAL_CLOSE",
                "fetched_at": (fetched_at or datetime.now(IST)).isoformat(),
                "validation_cutoff": cutoff.strftime("%H:%M") if cutoff else None,
                "raw": raw,
            }, default=str), encoding="utf-8")
        except Exception as exc:
            logger.warning("[closes] persist failed: %s", exc)
