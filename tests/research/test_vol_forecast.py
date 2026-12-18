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


def test_garman_klass_variance_uses_ohlc():
    from tools.research.vol_forecast import realised_variance_ohlc

    df = pd.DataFrame({
        "date": ["2026-01-02", "2026-01-05", "2026-01-06"],
        "symbol": "NIFTY",
        "open": [100.0, 101.0, 102.0],
        "high": [103.0, 104.0, 103.0],
        "low": [99.0, 100.0, 101.0],
        "close": [101.0, 102.0, 101.5],
    })
    out = realised_variance_ohlc(df, "NIFTY")
    assert np.isnan(out.iloc[0]["rv_gk"])            # no prior close for overnight
    row1 = out.iloc[1]
    hl = np.log(104.0 / 100.0)
    co = np.log(102.0 / 101.0)
    gk = (0.5 * hl ** 2 - (2 * np.log(2) - 1) * co ** 2) * 252
    on = (np.log(101.0 / 101.0) ** 2) * 252
    assert row1["rv_gk_intraday"] == pytest.approx(gk)
    assert row1["rv_overnight"] == pytest.approx(on)
    assert row1["rv_gk"] == pytest.approx(gk + on)
    assert row1["rv_cc"] == pytest.approx((np.log(102.0 / 101.0) ** 2) * 252)


def test_har_log_and_harx_no_lookahead():
    from tools.research.vol_forecast import har_log_walk_forward

    rng = np.random.default_rng(11)
    rv = pd.Series(np.abs(rng.normal(0.02, 0.01, 340)))
    iv = pd.Series(np.abs(rng.normal(0.14, 0.02, 340)))
    base = har_log_walk_forward(rv, horizon=21, extra=iv ** 2, min_train=250)
    changed = rv.copy()
    changed.iloc[310] *= 3.0
    after = har_log_walk_forward(changed, horizon=21, extra=iv ** 2, min_train=250)
    pd.testing.assert_series_equal(base.iloc[:310], after.iloc[:310])
    assert np.isfinite(base.iloc[-1]) and base.iloc[-1] > 0


def test_qlike_compare_structure():
    from tools.research.vol_forecast import qlike_compare

    n = 40
    rng = np.random.default_rng(5)
    panel = pd.DataFrame({
        "target_var_h21": np.abs(rng.normal(0.02, 0.005, n)),
        "forecast_har_log_h21": np.abs(rng.normal(0.021, 0.004, n)),
        "bench_ma21": np.abs(rng.normal(0.02, 0.005, n)),
        "bench_rw": np.abs(rng.normal(0.02, 0.006, n)),
    })
    res = qlike_compare(panel, "target_var_h21", ["forecast_har_log_h21"])
    assert res["n"] == n
    assert "qlike" in res["forecast_har_log_h21"]
    assert res["forecast_har_log_h21"]["dm_vs_ma21"]["n"] == n


def test_diebold_mariano_uses_horizon_hac_lag_and_hln():
    from tools.research.vol_forecast import diebold_mariano

    rng = np.random.default_rng(9)
    a = np.abs(rng.normal(0.1, 0.05, 200))
    b = a * 1.1 + rng.normal(0, 0.005, 200)
    out = diebold_mariano(a, b, horizon=21)
    assert out["lag"] == 20
    assert 0 < out["hln_factor"] < 1
    out1 = diebold_mariano(a, b, horizon=1)
    assert out1["lag"] == 0 and out1["hln_factor"] == 1.0
