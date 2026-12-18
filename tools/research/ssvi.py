"""3-parameter power-law SSVI surface (Gatheral-Jacquier) and normalized 25d skew."""
from __future__ import annotations

import numpy as np
import pandas as pd
from scipy.optimize import brentq, least_squares
from scipy.stats import norm


def ssvi_total_var(k, theta, rho: float, u: float, gamma: float):
    k = np.asarray(k, dtype=float)
    theta = np.asarray(theta, dtype=float)
    eta = (2.0 * u) / (1.0 + abs(rho))          # ensures eta*(1+|rho|) <= 2 (no butterfly/calendar arb)
    phi = eta / ((np.maximum(theta, 1e-8) ** gamma) * ((1.0 + theta) ** (1.0 - gamma)))
    pk = phi * k
    return 0.5 * theta * (1.0 + rho * pk + np.sqrt((pk + rho) ** 2 + (1.0 - rho ** 2)))


def fit_daily_ssvi(obs: pd.DataFrame) -> dict:
    """obs columns: T_years, k, mkt_iv, vega, contracts, theta_T (ATM total variance per expiry)."""
    if obs is None or len(obs) < 12:
        return {"valid": False, "reason": "too_few_points"}
    k = obs["k"].to_numpy(float)
    T = obs["T_years"].to_numpy(float)
    theta = obs["theta_T"].to_numpy(float)
    iv = obs["mkt_iv"].to_numpy(float)
    raw_w = obs["vega"].to_numpy(float) * np.minimum(1.0, np.sqrt(np.maximum(obs["contracts"].to_numpy(float), 0) / 250.0))
    exp_sums = obs.groupby("T_years")["vega"].transform("sum").to_numpy(float)
    sqrt_w = np.sqrt(np.maximum(raw_w, 1e-12) / np.maximum(exp_sums, 1e-8))

    def resid(p):
        rho, u, gamma = p
        w = ssvi_total_var(k, theta, rho, u, gamma)
        return sqrt_w * (np.sqrt(np.maximum(w, 1e-10) / T) - iv)

    res = least_squares(resid, x0=[-0.45, 0.45, 0.35],
                        bounds=([-0.95, 0.02, 0.05], [0.50, 0.99, 0.50]),
                        loss="soft_l1", f_scale=0.005)
    rho, u, gamma = map(float, res.x)
    w_hat = ssvi_total_var(k, theta, rho, u, gamma)
    rms = float(np.sqrt(np.mean((np.sqrt(w_hat / T) - iv) ** 2)))
    if (not res.success) or rms > 0.03:
        return {"valid": False, "reason": f"fit_fail_rms_{rms:.4f}"}
    return {"valid": True, "rho": rho, "u": u, "gamma": gamma, "rms_iv": rms}


def extract_norm_rr25_bf25(theta_cm: float, T_cm: float, rho: float, u: float, gamma: float):
    """25-delta risk reversal and butterfly normalized by ATM vol on the CM slice."""
    iv_atm = float(np.sqrt(theta_cm / T_cm))

    def iv_k(k_val):
        w = float(ssvi_total_var(np.array([k_val]), np.array([theta_cm]), rho, u, gamma)[0])
        return float(np.sqrt(max(w, 1e-10) / T_cm))

    def call_delta(k_val):
        s = iv_k(k_val)
        d1 = (-k_val + 0.5 * s * s * T_cm) / (s * np.sqrt(T_cm))
        return float(norm.cdf(d1) - 0.25)

    def put_delta(k_val):
        s = iv_k(k_val)
        d1 = (-k_val + 0.5 * s * s * T_cm) / (s * np.sqrt(T_cm))
        return float(norm.cdf(d1) - 0.75)

    k25c = brentq(call_delta, 0.0, 0.40)
    k25p = brentq(put_delta, -0.40, 0.0)
    iv25c, iv25p = iv_k(k25c), iv_k(k25p)
    return ((iv25p - iv25c) / iv_atm, (0.5 * (iv25p + iv25c) - iv_atm) / iv_atm)
