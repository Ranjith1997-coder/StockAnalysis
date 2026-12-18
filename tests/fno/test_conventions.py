"""Conventions are shared, single-definition, and unit-correct."""

from __future__ import annotations

import math
from datetime import date, datetime

import pytest

from lib.fno import conventions as conv


def test_iv_unit_helpers_round_trip_both_scales():
    assert conv.to_decimal(18.0) == pytest.approx(0.18)
    assert conv.to_decimal(0.18) == pytest.approx(0.18)
    assert conv.to_percent(0.18) == pytest.approx(18.0)
    assert conv.to_percent(18.0) == pytest.approx(18.0)
    assert conv.to_decimal(None) == 0.0
    assert conv.to_decimal("bad") == 0.0
    assert conv.to_decimal(-5) == 0.0
    assert conv.to_percent(None) == 0.0


def test_calendar_dte_and_tau():
    now = datetime(2026, 12, 15, 10, 0)
    assert conv.calendar_dte(now, "2026-12-15") == 0
    assert conv.calendar_dte(now, "2026-12-22") == 7
    assert conv.calendar_dte(now, "2026-12-01") == 0
    assert conv.calendar_tau(now, "2026-12-22") == pytest.approx(7 / 365)
    # Expiry day still carries one session of time, never zero variance.
    assert conv.calendar_tau(now, "2026-12-15") == pytest.approx(1 / 365)


def test_business_dte_counts_sessions_and_expiry_day():
    trading = {
        date(2026, 12, 15),
        date(2026, 12, 16),
        date(2026, 12, 17),
        date(2026, 12, 18),
    }

    def is_trading(day: date) -> bool:
        return day in trading

    morning = datetime(2026, 12, 15, 9, 20)
    assert conv.business_dte(morning, "2026-12-17", is_trading) == 3
    afternoon = datetime(2026, 12, 15, 15, 45)
    assert conv.business_dte(afternoon, "2026-12-17", is_trading) == 2
    expiry_close = datetime(2026, 12, 15, 15, 45)
    assert conv.business_dte(expiry_close, "2026-12-15", is_trading) == 0


def test_business_dte_skips_weekends_when_calendar_fails():
    def broken(_day):
        raise RuntimeError("calendar offline")

    friday = datetime(2026, 12, 18, 10, 0)  # 2026-12-18 is a Friday
    # Monday 12-21 is a session, weekend is not.
    assert conv.business_dte(friday, "2026-12-21", broken) == 2
    assert conv.business_tau(friday, "2026-12-21", broken) == pytest.approx(2 / 252)


def test_tick_and_lot_fallbacks():
    assert conv.tick_size("NIFTY") == 0.05
    assert conv.tick_size("UNKNOWN") == conv.DEFAULT_TICK_SIZE
    assert conv.lot_size_fallback("BANKNIFTY") == 30
    assert conv.lot_size_fallback("NIFTY") == 65
    assert conv.lot_size_fallback("UNKNOWN", default=50) == 50


def test_single_risk_free_definition():
    from lib.fno import option_math
    from services.volatility_engine import comparator

    assert option_math.RISK_FREE == conv.RISK_FREE
    assert comparator.RISK_FREE_RATE == conv.RISK_FREE
    assert math.isfinite(conv.RISK_FREE)
