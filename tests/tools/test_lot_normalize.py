"""Legacy lot-size resolver: GCD, turnover cross-check, era fallback."""
from __future__ import annotations

import numpy as np
import pandas as pd

from tools.eod_warehouse.lot_normalize import normalize_legacy_file, resolve_lot_size


def test_gcd_in_valid_lot_set():
    oi = [75 * k for k in range(1, 13)]
    assert resolve_lot_size("NIFTY", oi) == 75


def test_turnover_fallback_when_gcd_is_multiple():
    oi = [150 * k for k in range(1, 13)]     # gcd 150 (not a valid NIFTY lot)
    assert resolve_lot_size("NIFTY", oi, fut_est=75.2) == 75


def test_era_fallback_nifty_and_unknown():
    assert resolve_lot_size("NIFTY", [50], day="2022-03-01") == 50
    assert resolve_lot_size("NIFTY", [50], day="2026-03-01") == 65
    assert resolve_lot_size("BANKNIFTY", [7]) is None


def test_normalize_legacy_file_fills_lot_size():
    rows = []
    for k in range(1, 13):
        rows.append({"date": "2021-05-03", "symbol": "NIFTY", "expiry": "2021-05-27",
                     "instrument": "OPT", "option_type": "CE", "strike": 14000.0 + k,
                     "oi": 50 * k, "volume": 10, "close": 10.0, "turnover": np.nan,
                     "lot_size": np.nan})
    df = pd.DataFrame(rows)
    out, n = normalize_legacy_file(df)
    assert n == 12 and set(out["lot_size"]) == {50.0}
