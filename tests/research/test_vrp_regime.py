"""H-003 gate evaluation: short payoff = ex_post, long payoff = -ex_post."""
from __future__ import annotations

import pandas as pd

from tools.research.vrp_regime import evaluate_gates


def test_gate_payoffs_and_years():
    panel = pd.DataFrame({
        "date": ["2025-03-03", "2025-06-02", "2026-03-02", "2026-06-01"],
        "symbol": ["NIFTY"] * 4,
        "vrp_z": [1.0, -1.0, 1.0, -1.0],
        "ex_post": [0.01, -0.02, 0.03, -0.04],
        "rv_trend": [0.9, 1.1, 0.9, 1.1],
        "ret20": [0.05, -0.05, 0.05, -0.05],
        "vix_pct": [0.5, 0.9, 0.5, 0.9],
        "iv_pct": [0.5, 0.9, 0.5, 0.9],
        "slope": [0.01, -0.01, 0.01, -0.01],
    })
    r = evaluate_gates(panel)["NIFTY"]
    sh2 = r["gates"]["SH2_z>0_ret20>=0"]
    assert sh2["n"] == 2 and sh2["y25"] == 0.01 and sh2["y26"] == 0.03
    lg2 = r["gates"]["LG2_z<0_ret20<0"]
    assert lg2["n"] == 2 and lg2["y25"] == 0.02 and lg2["y26"] == 0.04
    assert set(r["ics"]) == {"vrp_z", "iv_pct", "slope", "rv_trend", "ret20", "vix_pct"}
