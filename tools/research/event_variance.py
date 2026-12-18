"""NNLS extraction of scheduled-event variance from multi-expiry MFIV slices.

W_j = N_diff_j * v0 + 0.5 * N_diff_j^2 * v1 + sum_g K[j,g] * v_gap_g,
with events collapsed into inter-expiry gaps (collinear events share one gap).
"""
from __future__ import annotations

import numpy as np
import pandas as pd
from scipy.optimize import lsq_linear


def event_var_decomp(slices: list[tuple[str, float]], trading_dates: list[str], t: str,
                     reaction_dates: set[str]) -> dict:
    """slices: [(expiry_date, annualised MFIV variance)] sorted/unordered; returns gap fit."""
    exp = [(e, v) for e, v in slices if v and v > 0 and e > t]
    exp.sort()
    if len(exp) < 2:
        return {"valid": False, "reason": "need_2_expiries"}
    td = [d for d in trading_dates if d > t]
    bounds = [t] + [e for e, _ in exp]
    Ndiff, evcnt, W = [], [], []
    for e, v in exp:
        nj = sum(1 for d in td if d <= e)
        ej = sum(1 for d in td if d <= e and d in reaction_dates)
        nd = max(0, nj - ej)
        Nd = max(0, (pd.Timestamp(e) - pd.Timestamp(t)).days)
        Ndiff.append(nd); evcnt.append(ej); W.append(v * (Nd / 365.0) * 252.0)
    # active event gaps: interval m = (bounds[m], bounds[m+1]] with >=1 event
    gaps = []
    for m in range(len(bounds) - 1):
        lo, hi = bounds[m], bounds[m + 1]
        if any(d in reaction_dates for d in td if lo < d <= hi):
            gaps.append(m + 1)                # gap ends at expiry index m+1 (1-based)
    M = len(exp)
    G = len(gaps)
    Wv = np.array(W, dtype=float)
    if G == 0:
        return {"valid": True, "v0": float(Wv.mean() / max(np.mean(Ndiff), 1e-9)), "v1": 0.0,
                "gap_vars": [], "gaps": [], "event_sessions": int(sum(evcnt))}
    K = np.zeros((M, G))
    for gi, m_end in enumerate(gaps):
        K[m_end - 1:, gi] = 1.0
    use_v1 = M >= 2 + G
    cols = [np.array(Ndiff, dtype=float)]
    if use_v1:
        cols.append(0.5 * np.array(Ndiff, dtype=float) ** 2)
    cols.extend([K[:, gi] for gi in range(G)])
    A = np.column_stack(cols)
    v0_init = max(float(Wv.mean() / max(np.mean(Ndiff), 1e-9)), 1e-5)
    lb = [1e-6] + ([-0.015 * v0_init] if use_v1 else []) + [0.0] * G
    ub = [np.inf] + ([0.015 * v0_init] if use_v1 else []) + [np.inf] * G
    res = lsq_linear(A, Wv, bounds=(np.array(lb), np.array(ub)))
    x = res.x
    v0 = float(x[0]); v1 = float(x[1]) if use_v1 else 0.0
    off = 2 if use_v1 else 1
    return {"valid": True, "v0": v0, "v1": v1, "gap_vars": [float(g) for g in x[off:]],
            "gaps": gaps, "expiries": [e for e, _ in exp], "event_sessions": int(sum(evcnt))}


def strip_event_var(decomp: dict, raw_var: float, t: str, target_date: str,
                    reaction_dates: set[str], trading_dates: list[str],
                    floor_frac: float = 0.25) -> float:
    """Subtract event gap variances whose sessions fall within (t, target_date]."""
    if not decomp.get("valid") or not decomp.get("gap_vars"):
        return float(raw_var)
    exp = decomp["expiries"]
    bounds = [t] + exp
    sub = 0.0
    for m_end, gv in zip(decomp["gaps"], decomp["gap_vars"]):
        lo, hi = bounds[m_end - 1], bounds[m_end]
        ev_in = [d for d in trading_dates if lo < d <= hi and d in reaction_dates and d <= target_date]
        if ev_in:
            sub += gv
    raw_w = raw_var * (max((pd.Timestamp(target_date) - pd.Timestamp(t)).days, 1) / 365.0) * 252.0
    clean_w = max(floor_frac * raw_w, raw_w - sub)
    return clean_w / ((max((pd.Timestamp(target_date) - pd.Timestamp(t)).days, 1) / 365.0) * 252.0)
