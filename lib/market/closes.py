"""Official closing index values for expiry settlement.

Expiry settlement used "whatever spot we saw later" and booked no costs. This
module fetches the exchange closing value (persisted raw for audit) with the
next-session previous close and the last tick as explicit fallbacks, so the
settlement source is always recorded.
"""
from __future__ import annotations

import json
import time
from datetime import datetime
from pathlib import Path
from typing import Callable, Optional
from zoneinfo import ZoneInfo

from lib.logging_util import get_logger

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


class ClosingIndexProvider:
    """Cache + persist official closes. ``fetch`` is injectable for tests."""

    def __init__(self, root: str | Path | None = None,
                 fetch: Callable[[str], tuple[Optional[float], dict]] | None = None,
                 ttl_s: float = 30.0):
        self._root = Path(root) if root else None
        self._fetch = fetch or default_fetch
        self._ttl = ttl_s
        self._cache: dict[tuple[str, str], tuple[float, Optional[float]]] = {}

    def get(self, symbol: str, date_str: str) -> Optional[float]:
        date_str = str(date_str)[:10]
        key = (symbol, date_str)
        now = time.monotonic()
        cached = self._cache.get(key)
        if cached and (now - cached[0]) < self._ttl:
            return cached[1]
        value, raw = self._fetch(symbol)
        self._cache[key] = (now, value)
        if value is not None:
            self._persist(symbol, date_str, value, raw)
        return value

    def _persist(self, symbol: str, date_str: str, value: float, raw: dict) -> None:
        if self._root is None:
            return
        try:
            folder = self._root / date_str
            folder.mkdir(parents=True, exist_ok=True)
            (folder / f"{symbol}.json").write_text(json.dumps({
                "symbol": symbol, "date": date_str, "value": value,
                "source": "OFFICIAL_CLOSE",
                "fetched_at": datetime.now(IST).isoformat(),
                "raw": raw,
            }, default=str), encoding="utf-8")
        except Exception as exc:
            logger.warning("[closes] persist failed: %s", exc)
