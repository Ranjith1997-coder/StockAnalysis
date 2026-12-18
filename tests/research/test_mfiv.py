"""MFIV strip: flat-smile recovery, forward parity, thin-strip rejection, CM interp."""
from __future__ import annotations

import math

import numpy as np
import pandas as pd
import pytest

from tools.research.eod_iv import black76_price
from tools.research.mfiv import compute_mfiv_slice, interpolate_cm_var


def _chain(F=100.0, sig=0.20, T=30 / 365, strikes=None):
    strikes = strikes if strikes is not None else np.arange(80.0, 120.51, 0.5)
    rows = []
    for k in strikes:
        for side in ("CE", "PE"):
            px = black76_price(F, float(k), T, sig, side == "CE", r=0.065)
            rows.append({"strike": float(k), "option_type": side, "close": max(px, 1e-4),
                         "settle": max(px, 1e-4), "volume": 100, "oi_contracts": 1000})
    return pd.DataFrame(rows)


def test_flat_smile_recovers_variance():
    T = 30 / 365
    res = compute_mfiv_slice(_chain(T=T), spot=100.0, T_years=T)
    assert res["valid"], res
    assert res["mfiv_var"] == pytest.approx(0.20 ** 2, rel=0.05)
    assert res["forward"] == pytest.approx(100.0, abs=0.5)


def test_thin_strip_rejected():
    df = _chain(strikes=[98.0, 100.0, 102.0])
    res = compute_mfiv_slice(df, spot=100.0, T_years=30 / 365)
    assert res["valid"] is False


def test_zero_volume_excluded_from_strip():
    df = _chain(T=30 / 365)
    df.loc[df["strike"] < 90.0, "volume"] = 0
    res = compute_mfiv_slice(df, spot=100.0, T_years=30 / 365)
    # truncation at zero-volume strikes keeps a narrower strip but still valid
    assert res["valid"] is True
    assert res["low_moneyness"] >= 0.89


def test_interpolate_cm_var_total_variance():
    s = [(10 / 365, 0.04), (30 / 365, 0.09)]
    v20 = interpolate_cm_var(s, 20, min_front_days=5)
    w = (10 * 0.04) * (30 - 20) / 20 + (30 * 0.09) * (20 - 10) / 20
    assert v20 == pytest.approx(w / 20)
    assert math.isnan(interpolate_cm_var([(10 / 365, 0.04)], 30, min_front_days=5))
