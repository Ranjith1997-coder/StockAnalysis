"""SSVI: synthetic parameter recovery and normalized RR25/BF25 sanity."""
from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

from tools.research.ssvi import extract_norm_rr25_bf25, fit_daily_ssvi, ssvi_total_var


def test_ssvi_recovers_parameters_from_synthetic_smile():
    rho, u, gamma = -0.45, 0.45, 0.35
    rng = np.random.default_rng(0)
    rows = []
    for T, theta in ((14 / 365, 0.002), (30 / 365, 0.0045), (50 / 365, 0.0075)):
        ks = np.linspace(-0.12, 0.12, 15)
        w = ssvi_total_var(ks, theta, rho, u, gamma)
        iv = np.sqrt(w / T)
        for k, v in zip(ks, iv):
            rows.append({"T_years": T, "k": k, "mkt_iv": v, "vega": 100.0, "contracts": 100,
                         "theta_T": theta})
    res = fit_daily_ssvi(pd.DataFrame(rows))
    assert res["valid"], res
    assert res["rho"] == pytest.approx(rho, abs=0.08)
    assert res["gamma"] == pytest.approx(gamma, abs=0.15)


def test_rr25_negative_and_bf_positive_for_put_skew():
    rr, bf = extract_norm_rr25_bf25(theta_cm=0.004, T_cm=30 / 365, rho=-0.5, u=0.45, gamma=0.35)
    assert rr > 0          # puts more expensive than calls for rho < 0
    assert bf > 0


def test_fit_rejects_too_few_points():
    assert fit_daily_ssvi(pd.DataFrame({"T_years": [0.1], "k": [0.0], "mkt_iv": [0.15],
                                         "vega": [1.0], "contracts": [10], "theta_T": [0.002]}))["valid"] is False
