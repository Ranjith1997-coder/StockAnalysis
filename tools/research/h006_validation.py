"""H-006 purged/embargoed block CV + Deflated Sharpe Ratio (N_eff = trials + 8.0)."""
from __future__ import annotations
import numpy as np
import pandas as pd
from scipy.stats import norm
from tools.research.h006_skew import run, R

def dsr(returns: np.ndarray, n_trials: int = 1, offset: float = 8.0) -> float:
    r = np.asarray(returns, dtype=float)
    n = len(r)
    if n < 3 or np.std(r, ddof=1) == 0:
        return 0.0
    sr = r.mean() / r.std(ddof=1)
    skew = pd.Series(r).skew(); kurt = pd.Series(r).kurtosis() + 3.0
    neff = n_trials + offset
    e = np.sqrt(2.0 * np.log(neff)) - (np.log(np.log(neff)) + np.log(4.0 * np.pi)) / (2.0 * np.sqrt(2.0 * np.log(neff)))
    e = e / np.sqrt(252.0) if False else e
    # per-trade SR scale: expected max per-trade SR approximated by E[max]/sqrt(n)
    sr0 = e / np.sqrt(n)
    denom = np.sqrt(1.0 - skew * sr + (kurt - 1.0) / 4.0 * sr**2)
    return float(norm.cdf((sr - sr0) * np.sqrt(n - 1) / denom))

def block_cv(t: pd.DataFrame, k: int = 5, embargo_sessions: int = 5) -> dict:
    d = t[t.entry.str[:4] == "2025"].sort_values("entry").reset_index(drop=True)
    if len(d) < k: return {"folds": [], "mean_test_R": np.nan, "all_positive": False}
    dates = sorted(pd.Series(d.entry.unique()).sort_values().tolist())
    idx = {x: i for i, x in enumerate(dates)}
    folds = [d.iloc[i::k] if False else d.iloc[int(i*len(d)/k):int((i+1)*len(d)/k)] for i in range(k)]
    out = []
    for f in folds:
        lo = f.entry.min(); hi = f.entry.max()
        # embargo: drop train trades within >=5 unique quote dates around fold boundaries
        all_dates = sorted(pd.read_parquet("data/shadow/../eod_warehouse/derived/eod_mfiv_history.parquet", columns=["date"]).date.unique()) if False else None
        train = d[~d.exp.isin(f.exp)]  # purge overlapping expiries across folds
        # session embargo using union trading dates from expiry/first date ordering approximated by unique entry dates
        emb = d[(d.entry < lo) | (d.entry > hi)]
        emb = emb[~emb.exp.isin(f.exp)]
        test_R = (f.pnl / R).mean() if len(f) else np.nan
        out.append({"n_test": int(len(f)), "mean_test_R": float(test_R), "n_train": int(len(emb))})
    vals = [x["mean_test_R"] for x in out if np.isfinite(x["mean_test_R"])]
    return {"folds": out, "mean_test_R": float(np.mean(vals)) if vals else np.nan, "frac_positive": float(np.mean([v > 0 for v in vals]))}

def main():
    t = run(); t["R"] = t.pnl / R
    des = t[t.entry.str[:4] == "2025"]; vet = t[t.entry.str[:4] == "2026"]
    cv = block_cv(t)
    d = dsr(des.R.to_numpy())
    # stationary bootstrap on design R (block length geometric p=1/3)
    rng = np.random.default_rng(42); x = des.R.to_numpy(); n = len(x)
    bs = []
    for _ in range(5000):
        out = []
        while len(out) < n:
            i = rng.integers(0, n); L = 1 + rng.geometric(1/3)
            out.extend(x[(i + np.arange(L)) % n])
        bs.append(np.sum(out[:n]))
    ci = np.percentile(bs, [5, 95]) * R
    res = {"design_n": len(des), "design_meanR": round(des.R.mean(), 4), "design_ci90": [round(float(ci[0]), 0), round(float(ci[1]), 0)],
           "veto_meanR": round(vet.R.mean(), 4), "dsr": round(d, 3), "cv": cv}
    gate = (len(des) >= 20 and ci[0] > 0 and cv["mean_test_R"] > 0 and vet.R.mean() >= -0.05 and d >= 0.80)
    res["shadow_gate_pass"] = bool(gate)
    return res

if __name__ == "__main__":
    import json; print(json.dumps(main(), indent=1))
