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


def diebold_mariano(loss_a, loss_b, lag: int | None = None, horizon: int = 1) -> dict:
    """DM test on loss differential a - b (negative => model a has lower loss).

    Overlapping h-step targets make the loss differential MA(h-1): use a
    Newey-West (Bartlett) variance with lag h-1 (or more) and the
    Harvey-Leybourne-Newbold (1997) finite-sample correction.
    """
    d = np.asarray(loss_a, dtype=float) - np.asarray(loss_b, dtype=float)
    d = d[np.isfinite(d)]
    n = len(d)
    eff_lag = max(0, horizon - 1) if lag is None else max(int(lag), horizon - 1)
    if n < 20:
        return {"n": n, "mean_diff": float("nan"), "dm": float("nan"), "p": float("nan"),
                "lag": eff_lag}
    dbar = float(d.mean())
    dc = d - dbar
    var = float(dc @ dc) / n
    for k in range(1, min(eff_lag, n - 1) + 1):
        var += 2.0 * (1.0 - k / (eff_lag + 1)) * float(dc[k:] @ dc[:-k]) / n
    var = max(var, 1e-18)             # Bartlett can go slightly negative in small samples
    dm = dbar / math.sqrt(var / n)
    hln_factor = 1.0
    if horizon > 1:
        hln_factor = math.sqrt(max((n + 1 - 2 * horizon + horizon * (horizon - 1) / n) / n, 1e-12))
        dm *= hln_factor
    p = 2.0 * (1.0 - norm.cdf(abs(dm)))
    return {"n": n, "mean_diff": dbar, "dm": float(dm), "p": float(p),
            "lag": eff_lag, "hln_factor": float(hln_factor)}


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
    dm_rw = diebold_mariano(lh, lrw, horizon=horizon)
    dm_ma = diebold_mariano(lh, lma, horizon=horizon)
    return {
        "n": int(len(df)),
        "qlike_har": float(lh.mean()),
        "qlike_rw": float(lrw.mean()),
        "qlike_ma21": float(lma.mean()),
        "dm_har_vs_rw": dm_rw,
        "dm_har_vs_ma21": dm_ma,
    }


# ── H-002 additions: OHLC range-based variance and log-HAR / HAR-X ────────────

def realised_variance_ohlc(indices: pd.DataFrame, symbol: str) -> pd.DataFrame:
    """Daily variance proxies from OHLC: close-close and Garman-Klass (x252)."""
    g = indices[indices["symbol"] == symbol].sort_values("date").copy()
    for col in ("open", "high", "low", "close"):
        g[col] = pd.to_numeric(g[col], errors="coerce")
    g = g[g[["open", "high", "low", "close"]].notna().all(axis=1)]
    g = g[(g["close"] > 0) & (g["open"] > 0) & (g["high"] > 0) & (g["low"] > 0)]
    g["log_ret"] = np.log(g["close"]).diff()
    g["rv_cc"] = g["log_ret"] ** 2 * TRADING_DAYS
    hl = np.log(g["high"] / g["low"])
    co = np.log(g["close"] / g["open"])
    gk_intraday = (0.5 * hl ** 2 - (2.0 * math.log(2.0) - 1.0) * co ** 2).clip(lower=0.0)
    # GK is open-to-close only; IV prices total (intraday + overnight) variance.
    # Add the overnight return variance so the proxy covers the full day.
    overnight = np.log(g["open"] / g["close"].shift(1))
    rv_on = overnight ** 2
    g["rv_gk_intraday"] = gk_intraday * TRADING_DAYS
    g["rv_overnight"] = rv_on * TRADING_DAYS
    g["rv_gk"] = (gk_intraday + rv_on) * TRADING_DAYS
    return g[["date", "symbol", "open", "high", "low", "close", "log_ret",
              "rv_cc", "rv_gk_intraday", "rv_overnight", "rv_gk"]].reset_index(drop=True)


def har_log_walk_forward(rv: pd.Series, horizon: int = 21, extra: pd.Series | None = None,
                         min_train: int = 250, refit_every: int = 21) -> pd.Series:
    """Log-HAR(-X) walk-forward forecast of mean variance over next h days.

    Regresses log(mean future RV) on log daily/weekly/monthly RV and optional
    extra regressors (e.g. log implied variance); applies Duan smearing for the
    log-to-level bias. Predictions at t use rows whose target is known by t.
    """
    rv = pd.Series(rv, dtype=float).reset_index(drop=True)
    logrv = np.log(np.maximum(rv.to_numpy(dtype=float), 1e-10))
    feat = [
        pd.Series(logrv),
        pd.Series(logrv).rolling(5).mean(),
        pd.Series(logrv).rolling(22).mean(),
    ]
    if extra is not None:
        ex = pd.Series(np.asarray(extra, dtype=float)).reset_index(drop=True)
        feat.append(np.log(np.maximum(ex, 1e-10)))
    X = np.column_stack([np.ones(len(rv))] + [f.to_numpy(dtype=float) for f in feat])
    target = np.log(np.maximum(rv.rolling(horizon).mean().shift(-horizon).to_numpy(dtype=float), 1e-10))
    feat_ok = np.isfinite(X).all(axis=1)
    n = len(rv)
    pred = np.full(n, np.nan)
    beta = None
    smear = 1.0
    next_refit = min_train
    for t in range(min_train, n):
        if not feat_ok[t]:
            continue
        if beta is None or t >= next_refit:
            rows = [j for j in range(22, t - horizon + 1)
                    if feat_ok[j] and np.isfinite(target[j])]
            if len(rows) < 100:
                continue
            A = X[rows]
            y = target[rows]
            beta, *_ = np.linalg.lstsq(A, y, rcond=None)
            resid = y - A @ beta
            smear = float(np.mean(np.exp(resid)))
            next_refit = t + refit_every
        pred[t] = max(float(np.exp(X[t] @ beta) * smear), 1e-8)
    return pd.Series(pred, index=rv.index)


def har_log_panel(indices: pd.DataFrame, symbol: str, horizon: int = 21,
                  iv_by_date: pd.Series | None = None) -> pd.DataFrame:
    """OHLC-based HAR-log and HAR-X panels (extra regressor = implied variance)."""
    base = realised_variance_ohlc(indices, symbol)
    rv = base["rv_gk"]
    out = base[["date", "symbol", "rv_cc", "rv_gk"]].copy()
    out[f"target_var_h{horizon}"] = rv.rolling(horizon).mean().shift(-horizon).to_numpy()
    out[f"forecast_har_log_h{horizon}"] = har_log_walk_forward(rv, horizon=horizon).to_numpy()
    out["bench_rw"] = rv.to_numpy()
    out["bench_ma21"] = rv.rolling(22).mean().to_numpy()
    if iv_by_date is not None:
        iv = pd.Series(iv_by_date.reindex(base["date"]).to_numpy(dtype=float))
        out["iv"] = iv.to_numpy()
        out[f"forecast_harx_h{horizon}"] = har_log_walk_forward(
            rv, horizon=horizon, extra=iv ** 2).to_numpy()
    return out


def qlike_compare(panel: pd.DataFrame, target_col: str, forecast_cols: list[str],
                  horizon: int = 21) -> dict:
    """QLIKE and DM tests of each forecast column against bench_ma21 / bench_rw."""
    df = panel[[target_col] + forecast_cols + ["bench_ma21", "bench_rw"]].dropna()
    if df.empty:
        return {"n": 0}
    res = {"n": int(len(df))}
    l_ma = qlike(df[target_col], df["bench_ma21"])
    l_rw = qlike(df[target_col], df["bench_rw"])
    res["qlike_ma21"] = float(l_ma.mean())
    res["qlike_rw"] = float(l_rw.mean())
    for col in forecast_cols:
        lf = qlike(df[target_col], df[col])
        res[col] = {
            "qlike": float(lf.mean()),
            "dm_vs_ma21": diebold_mariano(lf, l_ma, horizon=horizon),
            "dm_vs_rw": diebold_mariano(lf, l_rw, horizon=horizon),
        }
    return res
