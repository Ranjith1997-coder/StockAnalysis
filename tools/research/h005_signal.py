"""H-005/H-006 frozen 3-pillar signal S_t on weekly roll days (NIFTY + SENSEX)."""
from __future__ import annotations
import numpy as np
import pandas as pd
from tools.eod_warehouse.store import load_dataset
from tools.research.eod_iv import build_iv_history
from tools.research.vol_forecast import realised_variance_ohlc

def z_exp(s: pd.Series) -> pd.Series:
    med = s.expanding(min_periods=60).median().shift(1)
    mad = (s - s.expanding(min_periods=60).median()).abs().expanding(min_periods=60).median().shift(1)
    return (s - med) / (1.4826 * mad.replace(0, np.nan))

def build(start="2024-01-01", end=None):
    mf = pd.read_parquet("data/eod_warehouse/derived/eod_mfiv_history.parquet")
    ssvi = pd.read_parquet("data/eod_warehouse/derived/eod_ssvi_history.parquet")
    opts = pd.concat([load_dataset("options", start=start, end=end), load_dataset("options_bse", start=start, end=end)], ignore_index=True)
    atm = build_iv_history(opts, symbols=("NIFTY", "BANKNIFTY", "SENSEX"), dte_min=3, dte_max=75)[["date", "symbol", "cm14_iv", "cm30_iv"]]
    idx = load_dataset("indices", start=start, end=end)
    rows = []
    for sym in ("NIFTY", "SENSEX"):
        rv = realised_variance_ohlc(idx, sym).set_index("date").sort_index()
        rv["rv21"] = rv["rv_gk"].rolling(21).mean()
        d = mf[mf.symbol == sym][["date", "mfiv_cm14_var", "mfiv_cm14_vol"]].copy()
        d = d.merge(atm[atm.symbol == sym][["date", "cm14_iv"]], on="date", how="left")
        d = d.merge(ssvi[ssvi.symbol == sym][["date", "rr25_norm_cm14", "bf25_norm_cm14"]], on="date", how="left")
        d = d.merge(rv.reset_index()[["date", "close", "rv21"]], on="date", how="left").sort_values("date").reset_index(drop=True)
        d["ret20"] = d["close"] / d["close"].shift(20) - 1
        d["trend_raw"] = d["ret20"] / np.sqrt((20 / 252.0) * d["rv21"])
        d["skew_pts"] = (d["mfiv_cm14_var"] - pd.to_numeric(d["cm14_iv"], errors="coerce") ** 2) * 10000
        # C_skew = (MFIV14-ATM14^2)/ATM14^2 + RR25_norm (SENSEX fallback: RR25+2BF)
        atm2 = pd.to_numeric(d["cm14_iv"], errors="coerce") ** 2
        c1 = (d["mfiv_cm14_var"] - atm2) / atm2
        rr = d["rr25_norm_cm14"]
        d["C_skew"] = c1 + rr.fillna(0)
        d["log_vrp"] = np.log(d["mfiv_cm14_vol"] / np.sqrt(d["rv21"]))
        for col in ("C_skew", "trend_raw", "log_vrp"):
            d[f"z_{col}"] = z_exp(d[col])
        d["S_t"] = 0.40 * d["z_C_skew"] + 0.40 * d["z_trend_raw"] + 0.20 * d["z_log_vrp"]
        d["thr"] = d["S_t"].expanding(min_periods=60).quantile(0.65).shift(1)
        d["vol_edge"] = d["mfiv_cm14_vol"] - np.sqrt(d["rv21"])
        d["gate"] = (d["S_t"] > d["thr"]) & (d["vol_edge"] >= 0.01)
        d["symbol"] = sym
        rows.append(d)
    return pd.concat(rows, ignore_index=True)

if __name__ == "__main__":
    p = build()
    print(p.groupby(["symbol", pd.to_datetime(p.date).dt.year])["gate"].agg(["sum", "count"]).to_string())
    print("last rows", p[["date","symbol","S_t","vol_edge","gate"]].tail(3).round(3).to_string(index=False))
