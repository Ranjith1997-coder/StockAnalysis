"""Downloaders for the NSE archive endpoints (public, no auth)."""
from __future__ import annotations

import io
import time
import zipfile
from datetime import date

from lib.logging_util import get_logger

logger = get_logger("eod_warehouse.sources")

BASE = "https://archives.nseindia.com"
HEADERS = {
    "User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36",
    "Accept": "*/*",
    "Referer": "https://www.nseindia.com/",
}


def fo_bhavcopy_urls(day: date) -> list[str]:
    """UDIFF first (observed 2024-01 onward), then the legacy zip path."""
    nd = day.strftime("%Y%m%d")
    mon = day.strftime("%b").upper()
    legacy = f"{day.strftime('%d')}{mon}{day.year}"
    return [
        f"{BASE}/content/fo/BhavCopy_NSE_FO_0_0_0_{nd}_F_0000.csv.zip",
        f"{BASE}/content/historical/DERIVATIVES/{day.year}/{mon}/{legacy}_fo.zip",
    ]


def ind_close_url(day: date) -> str:
    return f"{BASE}/content/indices/ind_close_all_{day.strftime('%d%m%Y')}.csv"


def fetch_url(url: str, timeout: float = 25.0) -> bytes | None:
    """GET a URL; None on 404/network error (logged)."""
    try:
        from curl_cffi import requests as curl_requests
        resp = curl_requests.get(url, headers=HEADERS, timeout=timeout, impersonate="chrome")
        if resp.status_code == 200 and resp.content:
            return resp.content
        logger.debug("[eod] %s -> HTTP %s", url.rsplit("/", 1)[-1], resp.status_code)
        return None
    except ImportError:
        pass
    except Exception as exc:
        logger.debug("[eod] %s curl_cffi failed: %s", url.rsplit("/", 1)[-1], exc)

    import requests

    try:
        resp = requests.get(url, headers=HEADERS, timeout=timeout)
        if resp.status_code == 200 and resp.content:
            return resp.content
        logger.debug("[eod] %s -> HTTP %s", url.rsplit("/", 1)[-1], resp.status_code)
    except Exception as exc:
        logger.debug("[eod] %s failed: %s", url.rsplit("/", 1)[-1], exc)
    return None


def _unzip_csv(payload: bytes) -> str | None:
    try:
        with zipfile.ZipFile(io.BytesIO(payload)) as zf:
            names = [n for n in zf.namelist() if n.lower().endswith(".csv")]
            if not names:
                return None
            return zf.read(names[0]).decode("utf-8-sig", errors="replace")
    except zipfile.BadZipFile as exc:
        logger.debug("[eod] bad zip payload: %s", exc)
        return None


def fetch_fo_bhavcopy_text(day: date, fetch=fetch_url) -> str | None:
    for url in fo_bhavcopy_urls(day):
        payload = fetch(url)
        if not payload:
            continue
        text = _unzip_csv(payload) if url.endswith(".zip") else payload.decode("utf-8-sig", errors="replace")
        if text and text.strip():
            return text
    return None


def fetch_ind_close_text(day: date, fetch=fetch_url) -> str | None:
    payload = fetch(ind_close_url(day))
    return payload.decode("utf-8-sig", errors="replace") if payload else None


def polite_pause(seconds: float = 0.25) -> None:
    time.sleep(seconds)
