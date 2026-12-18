"""Single source of truth for option-pricing conventions.

Everything that used to be duplicated (risk-free rate, day counts, IV units,
tick sizes, fallback lot sizes) lives here. Import from this module instead of
redeclaring constants: the analyser that suggests a trade, the paper engine that
prices it and the backtester that scores it must share one convention.
"""

from __future__ import annotations

import os
from datetime import date, datetime, time as dtime
from typing import Callable, Optional

# Day-count conventions. IV is always a decimal (0.13 = 13 %).
DELTA_YEAR_DAYS = 365.0  # calendar (BS pin-risk convention)
BUSINESS_YEAR_DAYS = 252.0  # trading sessions (probability/POP gates)
MARKET_CLOSE = dtime(15, 30)

DEFAULT_RISK_FREE = 0.065


def _env_float(name: str, default: float) -> float:
    try:
        return float(os.environ.get(name, default))
    except (TypeError, ValueError):
        return default


# One definition. Override per environment, never in a module default.
RISK_FREE = _env_float("RISK_FREE_RATE", DEFAULT_RISK_FREE)

TICK_SIZES = {
    "NIFTY": 0.05,
    "BANKNIFTY": 0.05,
    "SENSEX": 0.05,
}
DEFAULT_TICK_SIZE = 0.05

# Used only when no instrument master / point-in-time snapshot is available
# (research tools). Live code reads lot sizes from instruments/SPAN per expiry.
# Observed from the exchange dump 2026-12-18: NIFTY 65, BANKNIFTY 30, SENSEX 20
# or 25 depending on expiry (SENSEX changed lot size) — never treat these
# fallbacks as authority for a trade or a backtest; DAT-1 refdata replaces them.
FALLBACK_LOT_SIZES = {
    "NIFTY": 65,
    "BANKNIFTY": 30,
    "SENSEX": 20,
}


def tick_size(symbol: str) -> float:
    return TICK_SIZES.get(symbol, DEFAULT_TICK_SIZE)


def lot_size_fallback(symbol: str, default: int = 75) -> int:
    return int(FALLBACK_LOT_SIZES.get(symbol, default))


def to_decimal(iv: Optional[float]) -> float:
    """Normalise an IV that may arrive as a percent (18.0) or a decimal (0.18)."""
    if iv is None:
        return 0.0
    try:
        value = float(iv)
    except (TypeError, ValueError):
        return 0.0
    if value <= 0:
        return 0.0
    return value / 100.0 if value > 1.0 else value


def to_percent(iv: Optional[float]) -> float:
    """Inverse of :func:`to_decimal`; returns 0.0 for missing/invalid input."""
    decimal = to_decimal(iv)
    return decimal * 100.0


def parse_expiry(value) -> Optional[date]:
    """Parse an expiry from a date or an ISO string; None when unparseable."""
    if value is None or value == "":
        return None
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    try:
        return date.fromisoformat(str(value)[:10])
    except ValueError:
        return None


def calendar_dte(now: datetime, expiry) -> int:
    """Whole calendar days from ``now`` to the expiry date (0 on expiry day)."""
    exp = parse_expiry(expiry)
    if exp is None:
        return 0
    return max(0, (exp - now.date()).days)


def calendar_tau(now: datetime, expiry, year_days: float = DELTA_YEAR_DAYS) -> float:
    """Calendar time to expiry in years, floored at one session's worth.

    This is the BS/pin convention (365). Probability gates that count sessions
    use :func:`business_tau` instead.
    """
    years = calendar_dte(now, expiry) / float(year_days)
    return max(years, 1.0 / float(year_days))


def business_dte(
    now: datetime,
    expiry,
    is_trading_day_fn: Callable[[date], bool],
    close: dtime = MARKET_CLOSE,
) -> int:
    """Trading sessions remaining to expiry.

    Counts today (before ``close``) plus every trading day through the expiry
    date. Expiry day at 09:15 → 1; after 15:30 on expiry day → 0.
    """
    exp = parse_expiry(expiry)
    if exp is None:
        return 0
    today = now.date()
    if exp < today:
        return 0

    def _trading(day: date) -> bool:
        try:
            return bool(is_trading_day_fn(day))
        except Exception:
            return day.weekday() < 5

    sessions = 0
    if now.time() < close and _trading(today):
        sessions += 1
    day = today.fromordinal(today.toordinal() + 1)
    while day <= exp:
        if _trading(day):
            sessions += 1
        day = day.fromordinal(day.toordinal() + 1)
    return sessions


def business_tau(
    now: datetime, expiry, is_trading_day_fn: Callable[[date], bool]
) -> float:
    """Time to expiry in trading years (≥ one session while the chain trades)."""
    sessions = business_dte(now, expiry, is_trading_day_fn)
    return max(sessions, 1) / BUSINESS_YEAR_DAYS
