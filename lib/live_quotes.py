"""Live quote price/change calculation using exchange-local sessions.

Previous close must come from the exchange-local trading date or the official
daily bar. Grouping intraday bars by IST calendar date splits US/commodity/FX
sessions that cross IST midnight and produces a mid-session reference.
"""
from __future__ import annotations

from datetime import date
from typing import Any
from zoneinfo import ZoneInfo

import pandas as pd

from lib import market_hours

YF_SYMBOL_TO_KEY = {
    "^GSPC": "SPX",
    "^DJI": "DJI",
    "^IXIC": "NASDAQ",
    "^FTSE": "FTSE",
    "^GDAXI": "DAX",
    "^FCHI": "CAC40",
    "^N225": "NIKKEI",
    "^HSI": "HSI",
    "000001.SS": "SSEC",
    "^KS11": "KOSPI",
    "GC=F": "GOLD",
    "SI=F": "SILVER",
    "HG=F": "COPPER",
    "PL=F": "PLATINUM",
    "CL=F": "CRUDEOIL",
    "INR=X": "USDINR",
    "USDINR=X": "USDINR",
    "^TNX": "US10Y",
    "^TYX": "US30Y",
    "^IRX": "US13W",
    "DX-Y.NYB": "DXY",
    "^VIX": "USVIX",
    "ES=F": "ES_FUT",
    "NQ=F": "NQ_FUT",
    "^RUT": "RUT",
    "^STOXX50E": "STOXX50",
    "^AXJO": "ASX200",
    "^TWII": "TAIEX",
    "BZ=F": "BRENT",
    "NG=F": "NATGAS",
    "USDJPY=X": "USDJPY",
    "USDCNH=X": "USDCNH",
    "BTC-USD": "BTC",
    "ETH-USD": "ETH",
}
YIELD_SYMBOLS = {"US10Y", "US30Y", "US13W"}
_KEY_TZ_OVERRIDE = {
    market_hours.COMMODITY_VENUE: "America/New_York",
    market_hours.FX_VENUE: "America/New_York",
    market_hours.RATES_VENUE: "America/New_York",
    market_hours.CME_VENUE: "America/New_York",
    market_hours.CRYPTO_VENUE: "UTC",
}


def canonical_symbol(symbol: str) -> str:
    sym = str(symbol or "")
    return YF_SYMBOL_TO_KEY.get(sym, sym)


def market_timezone(symbol: str, default: str = "UTC") -> str:
    key = canonical_symbol(symbol)
    venue = market_hours.venue_for(key)
    if venue in market_hours.VENUES:
        return market_hours.VENUES[venue]["tz"]
    if venue in _KEY_TZ_OVERRIDE:
        return _KEY_TZ_OVERRIDE[venue]
    return default


def extract_ticker_frame(data: Any, symbol: str) -> pd.DataFrame | None:
    if data is None or not isinstance(data, pd.DataFrame) or data.empty:
        return None
    if isinstance(data.columns, pd.MultiIndex):
        if symbol not in data.columns.get_level_values(0):
            return None
        return data[symbol]
    return data


def _local_closes(closes: pd.Series, tz_name: str) -> dict[date, float]:
    idx = pd.to_datetime(closes.index)
    if getattr(idx, "tz", None) is None:
        idx = idx.tz_localize("UTC")
    idx = idx.tz_convert(tz_name)
    sessions: dict[date, float] = {}
    for ts, val in zip(idx, closes.tolist()):
        if pd.isna(val):
            continue
        sessions[ts.date()] = float(val)
    return sessions


def _daily_points(daily: pd.DataFrame | None, tz_name: str) -> list[tuple[date, float]]:
    if daily is None or daily.empty or "Close" not in daily.columns:
        return []
    closes = daily.dropna(how="all")["Close"].dropna()
    points: list[tuple[date, float]] = []
    for ts, val in closes.items():
        t = pd.Timestamp(ts)
        if t.tzinfo is not None:
            t = t.tz_convert(ZoneInfo(tz_name))
        points.append((t.date(), float(val)))
    points.sort(key=lambda item: item[0])
    return points


def calculate_live_quote(intraday: pd.DataFrame | None, daily: pd.DataFrame | None,
                         symbol: str, is_open: bool | None = None) -> dict[str, Any] | None:
    """Return price/prev_close/chg_pct from 15m bars plus official daily closes."""
    if intraday is None or intraday.empty or "Close" not in intraday.columns:
        return None
    closes = intraday.dropna(how="all")["Close"].dropna()
    if closes.empty:
        return None
    tz_name = market_timezone(symbol)
    sessions = _local_closes(closes, tz_name)
    if not sessions:
        return None
    ordered_days = sorted(sessions)
    intraday_price = sessions[ordered_days[-1]]
    intraday_prev = sessions[ordered_days[-2]] if len(ordered_days) >= 2 else None

    daily_points = _daily_points(daily, tz_name)
    if daily_points:
        last_daily_day, last_daily_close = daily_points[-1]
        if last_daily_day >= ordered_days[-1]:
            prev_close = daily_points[-2][1] if len(daily_points) >= 2 else intraday_prev
            price = last_daily_close if is_open is False else intraday_price
        else:
            price = intraday_price
            prev_close = last_daily_close
    else:
        price = intraday_price
        prev_close = intraday_prev

    chg = round((price - prev_close) / prev_close * 100, 2) if prev_close else None
    result = {
        "price": round(price, 2),
        "prev_close": round(prev_close, 2) if prev_close is not None else None,
        "chg_pct": chg,
    }
    if canonical_symbol(symbol) in YIELD_SYMBOLS:
        result["kind"] = "yield"
        result["chg_bp"] = round((price - prev_close) * 100, 1) if prev_close is not None else None
    return result
