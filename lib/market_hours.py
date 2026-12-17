"""Exchange-hours helpers for world/commodity/FX live quotes (no persistence)."""
from __future__ import annotations

from datetime import datetime, time as dtime
from zoneinfo import ZoneInfo

VENUES = {
    "INDIA": {"tz": "Asia/Kolkata", "open": dtime(9, 15), "close": dtime(15, 30)},
    "NYSE": {"tz": "America/New_York", "open": dtime(9, 30), "close": dtime(16, 0)},
    "NASDAQ": {"tz": "America/New_York", "open": dtime(9, 30), "close": dtime(16, 0)},
    "CBOE": {"tz": "America/New_York", "open": dtime(9, 30), "close": dtime(16, 15)},
    "LSE": {"tz": "Europe/London", "open": dtime(8, 0), "close": dtime(16, 30)},
    "XETRA": {"tz": "Europe/Berlin", "open": dtime(9, 0), "close": dtime(17, 30)},
    "EURONEXT": {"tz": "Europe/Paris", "open": dtime(9, 0), "close": dtime(17, 30)},
    "TSE": {"tz": "Asia/Tokyo", "open": dtime(9, 0), "close": dtime(15, 30)},
    "HKEX": {"tz": "Asia/Hong_Kong", "open": dtime(9, 30), "close": dtime(16, 0)},
    "SSE": {"tz": "Asia/Shanghai", "open": dtime(9, 30), "close": dtime(15, 0)},
    "KRX": {"tz": "Asia/Seoul", "open": dtime(9, 0), "close": dtime(15, 30)},
    "ASX": {"tz": "Australia/Sydney", "open": dtime(10, 0), "close": dtime(16, 0)},
    "TWSE": {"tz": "Asia/Taipei", "open": dtime(9, 0), "close": dtime(13, 30)},
}

SYMBOL_VENUE = {
    "SPX": "NYSE", "DJI": "NYSE", "NASDAQ": "NASDAQ", "RUT": "NYSE",
    "ES_FUT": "CME", "NQ_FUT": "CME", "USVIX": "CBOE",
    "FTSE": "LSE", "DAX": "XETRA", "CAC40": "EURONEXT", "STOXX50": "XETRA",
    "NIKKEI": "TSE", "HSI": "HKEX", "SSEC": "SSE", "KOSPI": "KRX",
    "ASX200": "ASX", "TAIEX": "TWSE",
    "US10Y": "RATES", "US30Y": "RATES", "US13W": "RATES", "DXY": "RATES",
}
COMMODITY_SYMBOLS = {
    "GOLD", "SILVER", "COPPER", "PLATINUM", "CRUDEOIL", "CRUDE",
    "BRENT", "NATGAS",
}
FX_SYMBOLS = {"USDINR", "USDJPY", "USDCNH"}
CRYPTO_SYMBOLS = {"BTC", "ETH"}
COMMODITY_VENUE = "COMEX/NYMEX"
FX_VENUE = "FX"
RATES_VENUE = "RATES"
CME_VENUE = "CME"
CRYPTO_VENUE = "CRYPTO"

_US_GROUPS = {"NYSE", "NASDAQ", "CBOE", "CME"}
_EUROPE_GROUPS = {"LSE", "XETRA", "EURONEXT"}


def venue_for(symbol: str) -> str:
    sym = str(symbol or "").upper()
    if sym in FX_SYMBOLS:
        return FX_VENUE
    if sym in COMMODITY_SYMBOLS:
        return COMMODITY_VENUE
    if sym in CRYPTO_SYMBOLS:
        return CRYPTO_VENUE
    return SYMBOL_VENUE.get(sym, "")


def quote_group(symbol: str) -> str:
    venue = venue_for(symbol)
    if venue == FX_VENUE:
        return "FX"
    if venue == COMMODITY_VENUE:
        return "Commodities"
    if venue == CRYPTO_VENUE:
        return "Crypto"
    if venue == RATES_VENUE:
        return "Rates & Dollar"
    if venue in _US_GROUPS:
        return "USA"
    if venue in _EUROPE_GROUPS:
        return "Europe"
    return "Asia"


def _simple_status(venue: str, now: datetime) -> dict:
    info = VENUES.get(venue)
    if not info:
        return {"venue": venue, "open": False, "local_time": ""}
    local = now.astimezone(ZoneInfo(info["tz"]))
    clock = local.time().replace(tzinfo=None)
    is_open = local.weekday() <= 4 and info["open"] <= clock < info["close"]
    return {"venue": venue, "open": is_open, "local_time": local.strftime("%H:%M")}


def _futures_status(venue: str, now: datetime) -> dict:
    local = now.astimezone(ZoneInfo("America/New_York"))
    wd = local.weekday()  # Mon=0 .. Sun=6
    clock = local.time().replace(tzinfo=None)
    if wd == 5:
        is_open = False
    elif wd == 6:
        is_open = clock >= dtime(18, 0)
    elif wd == 4:
        is_open = clock < dtime(17, 0)
    else:
        is_open = not (dtime(17, 0) <= clock < dtime(18, 0))
    return {"venue": venue, "open": is_open, "local_time": local.strftime("%H:%M")}


def commodity_status(now: datetime) -> dict:
    """COMEX/NYMEX: Sun 18:00 → Fri 17:00 America/New_York, daily break 17:00–18:00."""
    return _futures_status(COMMODITY_VENUE, now)


def fx_status(now: datetime) -> dict:
    """USDINR: Sun 17:00 → Fri 17:00 America/New_York."""
    local = now.astimezone(ZoneInfo("America/New_York"))
    wd = local.weekday()
    clock = local.time().replace(tzinfo=None)
    if wd == 5:
        is_open = False
    elif wd == 6:
        is_open = clock >= dtime(17, 0)
    elif wd == 4:
        is_open = clock < dtime(17, 0)
    else:
        is_open = True
    return {"venue": FX_VENUE, "open": is_open, "local_time": local.strftime("%H:%M")}


def crypto_status(now: datetime) -> dict:
    return {"venue": CRYPTO_VENUE, "open": True, "local_time": "24/7"}


def venue_status(venue: str, now: datetime) -> dict:
    if venue in (COMMODITY_VENUE, RATES_VENUE, CME_VENUE):
        return _futures_status(venue, now)
    if venue == FX_VENUE:
        return fx_status(now)
    if venue == CRYPTO_VENUE:
        return crypto_status(now)
    return _simple_status(venue, now)
