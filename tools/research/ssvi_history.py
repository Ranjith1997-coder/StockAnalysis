"""Daily SSVI surface metrics: theta_T anchors from liquid OTM quotes, global 3-param fit,
normalized RR25/BF25 on the interpolated CM30 (and CM14) slice."""
from __future__ import annotations

import argparse
import math
from pathlib import Path

import numpy as np
import pandas as pd

from lib.fno.conventions import FALLBACK_LOT_SIZES
from tools.eod_warehouse.store import load_dataset
from tools.research.eod_iv import implied_vol
from tools.research.ssvi import extract_norm_rr25_bf25, fit_daily_ssvi


def _expiry_obs(g: pd.DataFrame, dte: float, r: float = 0.065):
    """OTM IV observations and ATM total variance for one expiry slice."""
    g = g.copy()
    g["price"] = np.where(pd.to_numeric(g["settle"], errors="coerce") > 0,
                          pd.to_numeric(g["settle"], errors="coerce"),
                          pd.to_numeric(g["close"], errors="coerce"))
    lot_fb = g["symbol"].map(FALLBACK_LOT_SIZES).fillna(50.0)
    lot = pd.to_numeric(g.get("lot_size"), errors="coerce")
    lot = lot.where(lot > 0, lot_fb)
    g["oi_c"] = pd.to_numeric(g["oi"], errors="coerce").fillna(0) / lot
    g["vol"] = pd.to_numeric(g["volume"], errors="coerce").fillna(0)
    g = g[(g["price"] > 0.05) & (g["vol"] >= 5) & (g["oi_c"] >= 10)]
    piv = g.pivot_table(index="strike", columns="option_type", values="price", aggfunc="first")
    if "CE" not in piv.columns or "PE" not in piv.columns or len(piv) < 5:
        return []
    piv = piv[["CE", "PE"]].apply(pd.to_numeric, errors="coerce").dropna()
    if len(piv) < 5:
        return []
    T = dte / 365.0
    paired = piv[(piv["CE"] > 0) & (piv["PE"] > 0)]
    f_vals = paired.index.to_numpy() + math.exp(r * T) * (paired["CE"].to_numpy() - paired["PE"].to_numpy())
    F = float(np.median(f_vals[:])) if len(f_vals) else None
    if not F or F <= 0:
        return []
    # ATM total variance: nearest OTM IV to F (call above, put below), average if paired at strike
    obs = []
    k_atm = float(min(piv.index, key=lambda k: abs(k - F)))
    iv_atm_list = []
    for k, row in piv.iterrows():
        is_call = k >= F
        px = float(row["CE"] if is_call else row["PE"])
        iv = implied_vol(F, float(k), T, px, is_call, r=r)
        if iv is None or not np.isfinite(iv) or iv <= 0.01 or iv >= 3.0:
            continue
        klog = math.log(float(k) / F)
        if abs(klog) <= 0.25:
            obs.append({"T_years": T, "k": klog, "mkt_iv": iv, "vega": 1.0,
                        "contracts": float(g.loc[g["strike"] == k, "vol"].max() or 10),
                        "theta_T": np.nan})
        if abs(k - F) <= 0.01 * F:
            iv_atm_list.append(iv)
    if not iv_atm_list:
        k_near = min(piv.index, key=lambda k: abs(k - F))
        px = piv.loc[k_near, "CE"] if k_near >= F else piv.loc[k_near, "PE"]
        iv_near = implied_vol(F, float(k_near), T, float(px), k_near >= F, r=r)
        if iv_near is None:
            return []
        iv_atm_list = [iv_near]
    theta_T = float(np.mean(iv_atm_list) ** 2 * T)
    for o in obs:
        o["theta_T"] = theta_T
    return obs, F, T, theta_T


def build_ssvi_history(options: pd.DataFrame, symbols=("NIFTY", "BANKNIFTY", "SENSEX"),
                       start="2024-01-01", end=None) -> pd.DataFrame:
    o = options[options["symbol"].isin(symbols) & (options["instrument"] == "OPT")].copy()
    if start:
        o = o[o["date"] >= start[:10]]
    if end:
        o = o[o["date"] <= end[:10]]
    o["dte"] = (pd.to_datetime(o["expiry"]) - pd.to_datetime(o["date"])).dt.days
    o = o[(o["dte"] >= 5) & (o["dte"] <= 60)]
    rows = []
    for (day, sym), day_df in o.groupby(["date", "symbol"]):
        all_obs, anchors = [], {}
        for expiry, g in day_df.groupby("expiry"):
            dte = float(g["dte"].iloc[0])
            res = _expiry_obs(g, dte)
            if not res:
                continue
            obs, F, T, theta = res
            all_obs.extend(obs)
            anchors[expiry] = (T, theta)
        if len(all_obs) < 12 or not anchors:
            continue
        obs_df = pd.DataFrame(all_obs)
        fit = fit_daily_ssvi(obs_df)
        row = {"date": day, "symbol": sym, "n_obs": len(obs_df), "n_exp": len(anchors),
               "ssvi_valid": bool(fit.get("valid"))}
        if fit.get("valid"):
            row.update({"rho": fit["rho"], "u": fit["u"], "gamma": fit["gamma"], "rms_iv": fit["rms_iv"]})
            ts = sorted((T * 365.0, theta) for T, theta in anchors.values())
            for tgt in (14.0, 30.0):
                below = [x for x in ts if x[0] <= tgt]; above = [x for x in ts if x[0] >= tgt]
                if below and above:
                    d1, w1 = below[-1]; d2, w2 = above[0]
                    w = w1 if d1 == d2 else w1 + (w2 - w1) * (tgt - d1) / (d2 - d1)
                else:
                    x = min(ts, key=lambda z: abs(z[0] - tgt))
                    if abs(x[0] - tgt) > 5:
                        continue
                    w = x[1]
                Tcm = tgt / 365.0
                rr, bf = extract_norm_rr25_bf25(w, Tcm, fit["rho"], fit["u"], fit["gamma"])
                row[f"rr25_norm_cm{int(tgt)}"] = rr
                row[f"bf25_norm_cm{int(tgt)}"] = bf
        rows.append(row)
    return pd.DataFrame(rows)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--start", default="2024-01-01")
    parser.add_argument("--end", default=None)
    parser.add_argument("--out", default="data/eod_warehouse/derived/eod_ssvi_history.parquet")
    args = parser.parse_args(argv)
    opts = pd.concat([load_dataset("options", start=args.start, end=args.end),
                      load_dataset("options_bse", start=args.start, end=args.end)], ignore_index=True)
    h = build_ssvi_history(opts, start=args.start, end=args.end)
    out = Path(args.out); out.parent.mkdir(parents=True, exist_ok=True); h.to_parquet(out, index=False)
    print("SSVI rows", len(h), "valid", int(h.ssvi_valid.sum()) if len(h) else 0,
          "by sym", h.groupby("symbol").size().to_dict() if len(h) else {})
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
