"""VRP study helpers: trailing z-score uses only past data; summary shape."""
from __future__ import annotations

import numpy as np
import pandas as pd

from tools.research.vrp_study import _zscore_trailing, summarize


def test_trailing_zscore_uses_only_prior_values():
    s = pd.Series(range(1, 21), dtype=float)
    z = _zscore_trailing(s, window=5, min_periods=3)
    assert z.iloc[:3].isna().all()
    # z at index 3 uses values 0..2? shift(1) -> window ending at index 2
    expected = (s.iloc[3] - s.iloc[0:3].mean()) / s.iloc[0:3].std()
    assert z.iloc[3] == expected
    s2 = s.copy()
    s2.iloc[15] = 999.0
    assert _zscore_trailing(s2, window=5, min_periods=3).iloc[10] == z.iloc[10]


def test_summarize_outputs_quintiles_yearly_and_gates():
    rng = np.random.default_rng(3)
    n = 300
    dates = pd.date_range("2024-01-01", periods=n, freq="B").strftime("%Y-%m-%d")
    vrp = rng.normal(0.01, 0.01, n)
    panel = pd.DataFrame({
        "date": dates, "symbol": "NIFTY", "vrp": vrp, "vrp_z": vrp / 0.01,
        "fc_vol": 0.12, "rv_fwd_vol": 0.12 - vrp * 0.3, "ex_post": vrp * 0.3,
        "cm30_iv": 0.12,
    })
    s = summarize(panel)["NIFTY"]
    assert set(s["quintiles"].index) == {"Q1_low", "Q2", "Q3", "Q4", "Q5_high"}
    assert set(s["yearly"].index) == {"2024", "2025"}
    assert set(s["gate"]) == {"z>0", "z>0.5", "z<=0"}
    assert s["ic"] > 0.5
