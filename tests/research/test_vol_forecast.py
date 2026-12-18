"""HAR-RV walk-forward: no look-ahead, QLIKE and Diebold-Mariano."""
from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

from tools.research.vol_forecast import (
    diebold_mariano,
    evaluate_har,
    har_panel,
    har_walk_forward,
    qlike,
)


def _indices(n=320, seed=7):
    rng = np.random.default_rng(seed)
    vols = 0.10 + 0.05 * np.abs(np.sin(np.arange(n) / 30.0))
    rets = rng.normal(0.0, vols / np.sqrt(252))
    close = 20000 * np.exp(np.cumsum(rets))
    dates = pd.date_range("2024-01-01", periods=n, freq="B").strftime("%Y-%m-%d")
    return pd.DataFrame({"date": dates, "symbol": "NIFTY", "close": close})


def test_qlike_zero_at_perfect_forecast():
    assert qlike([0.02], [0.02])[0] == pytest.approx(0.0)
    assert qlike([0.02], [0.01])[0] > 0


def test_walk_forward_has_no_lookahead():
    rv = pd.Series(np.abs(np.random.default_rng(1).normal(0.02, 0.01, 340)))
    base = har_walk_forward(rv, horizon=1, min_train=250)
    changed = rv.copy()
    changed.iloc[300] *= 5.0
    after = har_walk_forward(changed, horizon=1, min_train=250)
    # forecasts at t <= 299 use data up to t only -> must be identical
    pd.testing.assert_series_equal(base.iloc[:300], after.iloc[:300])
    assert base.iloc[-1] > 0


def test_indices_with_short_history_gets_no_forecasts():
    short = pd.Series(np.abs(np.random.default_rng(2).normal(0.02, 0.01, 100)))
    out = har_walk_forward(short, horizon=21, min_train=250)
    assert out.isna().all()


def test_har_panel_and_evaluation_structure():
    panel = har_panel(_indices(), "NIFTY", horizon=21)
    assert {"rv", "target_var_h21", "forecast_var_h21", "bench_rw", "bench_ma21"} <= set(panel.columns)
    ev = evaluate_har(panel, 21)
    assert ev["n"] > 20
    for key in ("qlike_har", "qlike_rw", "qlike_ma21"):
        assert np.isfinite(ev[key])
    dm = diebold_mariano([0.1, 0.2, 0.3], [0.2, 0.2, 0.2], lag=1)
    assert set(dm) >= {"n", "dm", "p"}
