"""EOD IV engine: Black-76 round trip, parity forward, CM interpolation, history."""
from __future__ import annotations

import math

import pandas as pd
import pytest

from tools.research.eod_iv import (
    black76_price,
    build_iv_history,
    constant_maturity_iv,
    forward_from_parity,
    implied_vol,
)


def test_black76_atm_price_and_iv_round_trip():
    price = black76_price(100.0, 100.0, 1.0, 0.2, True, r=0.0)
    assert price == pytest.approx(7.9656, abs=1e-3)
    assert black76_price(100.0, 100.0, 1.0, 0.2, False, r=0.0) == pytest.approx(price, abs=1e-9)
    sigma = 0.25
    F, K, T = 22000.0, 21500.0, 30 / 365
    c = black76_price(F, K, T, sigma, True, r=0.065)
    assert implied_vol(F, K, T, c, True, r=0.065) == pytest.approx(sigma, abs=1e-4)
    p = black76_price(F, K, T, sigma, False, r=0.065)
    assert implied_vol(F, K, T, p, False, r=0.065) == pytest.approx(sigma, abs=1e-4)


def test_implied_vol_rejects_intrinsic_or_too_rich():
    assert implied_vol(100.0, 90.0, 0.1, 9.5, True, r=0.0) is None
    assert implied_vol(100.0, 90.0, 0.1, 1e6, True, r=0.0) is None
    assert implied_vol(0.0, 90.0, 0.1, 5.0, True, r=0.0) is None


def test_parity_forward_is_median_of_pairs():
    # F = 22000 at r=0: C - P = F - K
    strikes = [21500.0, 22000.0, 22500.0]
    calls = [600.0, 300.0, 100.0]
    puts = [100.0, 300.0, 600.0]
    assert forward_from_parity(strikes, calls, puts, 0.0, r=0.0) == pytest.approx(22000.0)
    assert forward_from_parity([100.0], [0.0], [1.0], 0.1, r=0.0) is None


def test_constant_maturity_interpolates_total_variance():
    pts = [(7, 0.12), (14, 0.14), (30, 0.16), (60, 0.18)]
    assert constant_maturity_iv(pts, 30) == pytest.approx(0.16)
    expected = math.sqrt((0.5 * 0.14**2 * 14 + 0.5 * 0.16**2 * 30) / 22)
    assert constant_maturity_iv(pts, 22) == pytest.approx(expected)
    assert constant_maturity_iv(pts, 7) == pytest.approx(0.12)
    assert constant_maturity_iv([(7, 0.12)], 40) is None
    assert constant_maturity_iv([(7, 0.12)], 14) == pytest.approx(0.12)   # within 7 days
    assert constant_maturity_iv([], 30) is None


def test_build_iv_history_recovers_synthetic_atm_vol():
    F, sig, dte = 105.0, 0.20, 7
    T = dte / 365
    rows = []
    for k in (100.0, 105.0, 110.0):
        for side in ("CE", "PE"):
            price = black76_price(F, k, T, sig, side == "CE", r=0.065)
            rows.append({"date": "2025-01-02", "symbol": "NIFTY", "expiry": "2025-01-09",
                         "strike": k, "option_type": side, "instrument": "OPT",
                         "settle": price, "close": price})
    hist = build_iv_history(pd.DataFrame(rows), symbols=("NIFTY",))
    assert len(hist) == 1
    row = hist.iloc[0]
    assert row["front_dte"] == 7
    assert row["front_iv"] == pytest.approx(sig, abs=5e-4)
    assert row["cm7_iv"] == pytest.approx(sig, abs=5e-4)
    assert pd.isna(row["cm30_iv"])
