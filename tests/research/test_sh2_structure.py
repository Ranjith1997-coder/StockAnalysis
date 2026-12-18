"""H-004: iron-condor selection and bootstrap CI helpers."""
from __future__ import annotations

import numpy as np
import pandas as pd

from tools.research.sh2_structure import bootstrap_ci, select_condor


def _piv():
    strikes = list(range(88, 113, 2))  # 88..112
    return pd.DataFrame({"CE": [max(0.5, 100 - k + 5) for k in strikes],
                         "PE": [max(0.5, k - 100 + 5) for k in strikes]}, index=strikes)


def test_select_condor_orders_strikes_and_prices():
    c = select_condor(_piv(), forward=100.0, sigma=0.20, T=30 / 365)
    assert c is not None
    assert c["strike_lp"] < c["strike_sp"] < c["strike_sc"] < c["strike_lc"]
    assert min(c["px_lp"], c["px_sp"], c["px_sc"], c["px_lc"]) > 0
    # ±1σ move ~ 0.057 -> short strikes near 94/106; wings near 91/109
    assert abs(c["strike_sp"] - 94.0) <= 2.5 and abs(c["strike_sc"] - 106.0) <= 2.5


def test_select_condor_none_when_not_enough_strikes():
    assert select_condor(_piv().iloc[:2], forward=100.0, sigma=0.2, T=0.1) is None
    assert select_condor(_piv(), forward=0.0, sigma=0.2, T=0.1) is None


def test_bootstrap_ci_contains_mean_and_is_narrower_with_less_noise():
    a = bootstrap_ci([100.0] * 10 + [102.0] * 10)
    assert a[0] <= 101.0 <= a[1]
    b = bootstrap_ci(list(range(20)))
    c = bootstrap_ci([10, -10] * 10)
    assert (c[1] - c[0]) > (b[1] - b[0])
    assert all(np.isnan(x) for x in bootstrap_ci([1.0, 2.0]))
