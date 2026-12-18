"""Realised variance and HAR-RV walk-forward forecasts on EOD index closes.

rv_t = (log(C_t / C_{t-1}))^2 * 252  (annualised variance proxy).
HAR features at t: rv_t, mean rv over last 5 days, mean rv over last 22 days.
Target for horizon h: mean rv over t+1..t+h. Walk-forward fit: at time t the
model is trained on rows whose target is fully known by t (j + h <= t), so
there is no look-ahead.
"""
from __future__ import annotations

import math

import numpy as np
import pandas as pd
from scipy.stats import norm

TRADING_DAYS = 252.0


def realised_variance(indices: pd.DataFrame, symbol: str) -> pd.DataFrame:
    g = indices[indices["symbol"] == symbol].sort_values("date").copy()
    g["close"] = pd.to_numeric(g["close"], errors="coerce")
    g = g[g["close"] > 0]
    g["log_ret"] = np.log(g["close"]).diff()
    g["rv"] = g["log_ret"] ** 2 * TRADING_DAYS
    return g[["date", "symbol", "close", "log_ret", "rv"]].reset_index(drop=True)


def _har_design(rv: pd.Series) -> np.ndarray:
    return np.column_stack([
        np.ones(len(rv)),
        rv.to_numpy(dtype=float),
        rv.rolling(5).mean().to_numpy(dtype=float),
        rv.rolling(22).mean().to_numpy(dtype=float),
    ])


def har_walk_forward(rv: pd.Series, horizon: int = 1, min_train: int = 250,
                     refit_every: int = 21) -> pd.Series:
    """Walk-forward HAR forecast of mean annualised variance over next h days."""
    rv = pd.Series(rv, dtype=float).reset_index(drop=True)
    X = _har_design(rv)
    target = rv.rolling(horizon).mean().shift(-horizon)
    feat_ok = np.isfinite(X).all(axis=1)
    n = len(rv)
    pred = np.full(n, np.nan)
    beta = None
    next_refit = min_train
    for t in range(min_train, n):
        if not feat_ok[t]:
            continue
        if beta is None or t >= next_refit:
            rows = [j for j in range(22, t - horizon + 1)
                    if feat_ok[j] and np.isfinite(target.iloc[j])]
            if len(rows) < 100:
                continue
            beta, *_ = np.linalg.lstsq(X[rows], target.iloc[rows].to_numpy(dtype=float), rcond=None)
            next_refit = t + refit_every
        pred[t] = max(float(X[t] @ beta), 1e-8)
    return pd.Series(pred, index=rv.index)


def qlike(actual_var, forecast_var) -> np.ndarray:
    a = np.maximum(np.asarray(actual_var, dtype=float), 1e-10)
    f = np.maximum(np.asarray(forecast_var, dtype=float), 1e-10)
    return a / f - np.log(a / f) - 1.0


def diebold_mariano(loss_a, loss_b, lag: int = 5) -> dict:
    """DM test on loss differential a - b (negative => model a has lower loss)."""
    d = np.asarray(loss_a, dtype=float) - np.asarray(loss_b, dtype=float)
    d = d[np.isfinite(d)]
    n = len(d)
    if n < 20:
        return {"n": n, "mean_diff": float("nan"), "dm": float("nan"), "p": float("nan")}
    dbar = float(d.mean())
    dc = d - dbar
    var = float(dc @ dc) / n
    for k in range(1, min(lag, n - 1) + 1):
        var += 2.0 * (1.0 - k / (lag + 1)) * float(dc[k:] @ dc[:-k]) / n
    dm = dbar / math.sqrt(max(var / n, 1e-18))
    p = 2.0 * (1.0 - norm.cdf(abs(dm)))
    return {"n": n, "mean_diff": dbar, "dm": float(dm), "p": float(p)}


def har_panel(indices: pd.DataFrame, symbol: str, horizon: int = 21,
              min_train: int = 250) -> pd.DataFrame:
    """Per date frame with realised, target, HAR forecast and simple benchmarks."""
    base = realised_variance(indices, symbol)
    rv = base["rv"]
    base[f"target_var_h{horizon}"] = rv.rolling(horizon).mean().shift(-horizon)
    base[f"forecast_var_h{horizon}"] = har_walk_forward(rv, horizon=horizon, min_train=min_train).to_numpy()
    base["bench_rw"] = rv  # random walk: next h days = today's rv
    base["bench_ma21"] = rv.rolling(22).mean()
    return base


def evaluate_har(panel: pd.DataFrame, horizon: int = 21) -> dict:
    tcol, fcol = f"target_var_h{horizon}", f"forecast_var_h{horizon}"
    df = panel[[tcol, fcol, "bench_rw", "bench_ma21"]].dropna()
    if df.empty:
        return {"n": 0}
    lh = qlike(df[tcol], df[fcol])
    lrw = qlike(df[tcol], df["bench_rw"])
    lma = qlike(df[tcol], df["bench_ma21"])
    dm_rw = diebold_mariano(lh, lrw)
    dm_ma = diebold_mariano(lh, lma)
    return {
        "n": int(len(df)),
        "qlike_har": float(lh.mean()),
        "qlike_rw": float(lrw.mean()),
        "qlike_ma21": float(lma.mean()),
        "dm_har_vs_rw": dm_rw,
        "dm_har_vs_ma21": dm_ma,
    }
