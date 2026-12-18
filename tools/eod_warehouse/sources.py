"""Downloaders for the NSE archive endpoints (public, no auth)."""
from __future__ import annotations

import io
import time
import zipfile
from datetime import date

UDIFF_FIRST_DATE = date(2024, 1, 1)

from lib.logging_util import get_logger

logger = get_logger("eod_warehouse.sources")

BASE = "https://archives.nseindia.com"
HEADERS = {
    "User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36",
    "Accept": "*/*",
    "Referer": "https://www.nseindia.com/",
}


def fo_bhavcopy_urls(day: date) -> list[str]:
    """UDIFF from 2024-01; correct legacy archive filename before that.

    Legacy path/filename (verified 2019/2021/2023): .../DERIVATIVES/YYYY/MMM/foDDMMMYYYYbhav.csv.zip
    (the earlier DDMMMYYYY_fo.zip pattern was wrong and returned 404).
    """
    nd = day.strftime("%Y%m%d")
    mon = day.strftime("%b").upper()
    legacy = f"{BASE}/content/historical/DERIVATIVES/{day.year}/{mon}/fo{day.strftime('%d')}{mon}{day.year}bhav.csv.zip"
    if day < UDIFF_FIRST_DATE:
        return [legacy]
    return [f"{BASE}/content/fo/BhavCopy_NSE_FO_0_0_0_{nd}_F_0000.csv.zip", legacy]


def participant_oi_url(day: date) -> str:
    """NSE nsccl participant-wise OI (verified working 2024 & 2026)."""
    return f"https://nsearchives.nseindia.com/content/nsccl/fao_participant_oi_{day.strftime('%d%m%Y')}.csv"


def fetch_participant_oi_text(day: date, fetch=None) -> str | None:
    fetch = fetch or fetch_url
    payload = fetch(participant_oi_url(day))
    return payload.decode("utf-8-sig", errors="replace") if payload else None


def ind_close_url(day: date) -> str:
    return f"{BASE}/content/indices/ind_close_all_{day.strftime('%d%m%Y')}.csv"


BSE_BASE = "https://www.bseindia.com/download/Bhavcopy/Derivative"
BSE_HEADERS = {
    "User-Agent": ("Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
                   "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"),
    "Accept": "text/csv,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Referer": "https://www.bseindia.com/markets/MarketInfo/BhavCopy.aspx",
}


def bse_fo_bhavcopy_url(day: date) -> str:
    """BSE UDIFF derivatives bhavcopy: plain .CSV (NOT .zip) from 2024-07-08."""
    return f"{BSE_BASE}/BhavCopy_BSE_FO_0_0_0_{day.strftime('%Y%m%d')}_F_0000.CSV"


def fetch_bse_url(url: str, timeout: float = 25.0) -> bytes | None:
    import requests

    try:
        resp = requests.get(url, headers=BSE_HEADERS, timeout=timeout)
        if resp.status_code != 200 or not resp.content:
            logger.debug("[bse] %s -> HTTP %s", url.rsplit("/", 1)[-1], resp.status_code)
            return None
        body = resp.content
        head = body[:400].decode("utf-8-sig", errors="replace").lstrip()
        if head.startswith("<") or "TckrSymb" not in head:
            logger.warning("[bse] %s returned HTML/non-bhavcopy payload", url.rsplit("/", 1)[-1])
            return None
        return body
    except Exception as exc:
        logger.debug("[bse] %s failed: %s", url.rsplit("/", 1)[-1], exc)
        return None


def fetch_bse_fo_bhavcopy_text(day: date, fetch=None) -> str | None:
    fetch = fetch or fetch_bse_url
    payload = fetch(bse_fo_bhavcopy_url(day))
    return payload.decode("utf-8-sig", errors="replace") if payload else None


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
