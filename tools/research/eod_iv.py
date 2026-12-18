"""EOD implied-volatility engine (Phase 2 VOL groundwork on the DAT-5 warehouse).

Pipeline per index/date: put-call parity forward from settlement prices ->
Black-76 ATM implied vol per expiry -> constant-maturity vol (total-variance
interpolation in days to expiry).

    python -m tools.research.eod_iv            # build + save IV history, print summary
"""
from __future__ import annotations

import argparse
import math
from pathlib import Path

import numpy as np
import pandas as pd
from scipy.stats import norm

from lib.fno.conventions import RISK_FREE
from tools.eod_warehouse.store import load_dataset

CM_TARGETS = (7, 14, 30, 60)


def black76_price(F: float, K: float, T: float, sigma: float, is_call: bool,
                  r: float = RISK_FREE) -> float:
    if T <= 0 or sigma <= 0 or F <= 0 or K <= 0:
        intrinsic = (F - K) if is_call else (K - F)
        return max(0.0, intrinsic) * math.exp(-r * max(T, 0.0))
    d1 = (math.log(F / K) + 0.5 * sigma * sigma * T) / (sigma * math.sqrt(T))
    d2 = d1 - sigma * math.sqrt(T)
    df = math.exp(-r * T)
    if is_call:
        return df * (F * norm.cdf(d1) - K * norm.cdf(d2))
    return df * (K * norm.cdf(-d2) - F * norm.cdf(-d1))


def implied_vol(F: float, K: float, T: float, price: float, is_call: bool,
                r: float = RISK_FREE, max_sigma: float = 5.0) -> float | None:
    """Black-76 IV by bisection; None if price is at/below intrinsic or too rich."""
    if T <= 0 or F <= 0 or K <= 0 or price is None or not np.isfinite(price) or price <= 0:
        return None
    intrinsic = max(0.0, (F - K) if is_call else (K - F)) * math.exp(-r * T)
    if price <= intrinsic + 1e-9:
        return None
    if black76_price(F, K, T, max_sigma, is_call, r) < price:
        return None
    lo, hi = 1e-4, max_sigma
    for _ in range(60):
        mid = 0.5 * (lo + hi)
        if black76_price(F, K, T, mid, is_call, r) < price:
            lo = mid
        else:
            hi = mid
    return 0.5 * (lo + hi)


def forward_from_parity(strikes, calls, puts, T: float, r: float = RISK_FREE) -> float | None:
    """Median parity forward F = K + (C - P) * e^(rT) over positive pairs."""
    scale = math.exp(r * T)
    vals = [
        float(k) + (float(c) - float(p)) * scale
        for k, c, p in zip(strikes, calls, puts)
        if k and k > 0 and c is not None and p is not None and c > 0 and p > 0
        and np.isfinite(c) and np.isfinite(p)
    ]
    return float(np.median(vals)) if vals else None


def constant_maturity_iv(expiry_ivs: list[tuple[int, float]], target_days: float,
                         max_extrapolate_days: float = 7.0) -> float | None:
    """Total-variance interpolation (or nearest within max_extrapolate_days)."""
    pts = sorted((int(d), float(v)) for d, v in expiry_ivs if v and v > 0 and d > 0)
    if not pts:
        return None
    below = [p for p in pts if p[0] <= target_days]
    above = [p for p in pts if p[0] >= target_days]
    if below and above:
        d1, v1 = below[-1]
        d2, v2 = above[0]
    else:
        d, v = min(pts, key=lambda x: abs(x[0] - target_days))
        if abs(d - target_days) > max_extrapolate_days:
            return None
        d1, d2, v1, v2 = d, d, v, v
    if d1 == d2:
        return v1
    w = (target_days - d1) / (d2 - d1)
    var = ((1 - w) * v1 * v1 * d1 + w * v2 * v2 * d2) / target_days
    return math.sqrt(max(var, 1e-12))


def expiry_atm_iv(group: pd.DataFrame, dte: int, r: float = RISK_FREE) -> dict | None:
    """ATM IV for one expiry slice (columns: strike, option_type, price)."""
    T = dte / 365.0
    if T <= 0:
        return None
    piv = group.pivot_table(index="strike", columns="option_type", values="price", aggfunc="last")
    if "CE" not in piv.columns or "PE" not in piv.columns:
        return None
    piv = piv[["CE", "PE"]].apply(pd.to_numeric, errors="coerce")
    piv = piv[(piv["CE"] > 0) & (piv["PE"] > 0)]
    if len(piv) < 2:
        return None
    forward = forward_from_parity(piv.index, piv["CE"], piv["PE"], T, r)
    if forward is None or forward <= 0:
        return None
    k = min(piv.index, key=lambda strike: abs(strike - forward))
    iv_ce = implied_vol(forward, k, T, float(piv.loc[k, "CE"]), True, r)
    iv_pe = implied_vol(forward, k, T, float(piv.loc[k, "PE"]), False, r)
    vals = [v for v in (iv_ce, iv_pe) if v is not None]
    if not vals:
        return None
    return {
        "dte": int(dte), "forward": forward, "atm_strike": float(k),
        "iv": float(np.mean(vals)), "iv_ce": iv_ce, "iv_pe": iv_pe,
    }


def build_iv_history(options: pd.DataFrame, symbols=("NIFTY", "BANKNIFTY"),
                     r: float = RISK_FREE, dte_min: int = 1, dte_max: int = 90) -> pd.DataFrame:
    """Per date/symbol: CM 7/14/30/60 IV (decimal) from EOD option settlements."""
    o = options[options["symbol"].isin(symbols)].copy()
    o = o[(o["instrument"] == "OPT") & (o["option_type"].isin(["CE", "PE"]))]
    o["price"] = np.where(o["settle"] > 0, o["settle"], o["close"])
    o["price"] = pd.to_numeric(o["price"], errors="coerce")
    o = o[o["price"] > 0]
    o["dte"] = (pd.to_datetime(o["expiry"]) - pd.to_datetime(o["date"])).dt.days
    o = o[(o["dte"] >= dte_min) & (o["dte"] <= dte_max)]

    out = []
    for (day, symbol), day_df in o.groupby(["date", "symbol"]):
        expiry_ivs: list[tuple[int, float]] = []
        att = None
        for expiry, ge in day_df.groupby("expiry"):
            dte = int(ge["dte"].iloc[0])
            res = expiry_atm_iv(ge, dte, r)
            if res is not None:
                expiry_ivs.append((dte, res["iv"]))
                if att is None or dte < att["front_dte"]:
                    att = {**res, "front_dte": dte, "front_expiry": expiry}
        if att is None:
            continue
        row = {"date": day, "symbol": symbol, "front_dte": att["front_dte"],
               "front_iv": att["iv"], "front_forward": att["forward"],
               "front_strike": att["atm_strike"]}
        for target in CM_TARGETS:
            row[f"cm{target}_iv"] = constant_maturity_iv(expiry_ivs, target)
        out.append(row)
    df = pd.DataFrame(out)
    return df.sort_values(["symbol", "date"]).reset_index(drop=True)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", default="data/eod_warehouse/derived/eod_iv_history.parquet")
    parser.add_argument("--start", default="2024-01-01")
    parser.add_argument("--end", default=None)
    args = parser.parse_args(argv)
    options = load_dataset("options", start=args.start, end=args.end)
    hist = build_iv_history(options)
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    hist.to_parquet(out, index=False)
    print(f"[eod_iv] rows={len(hist)} days={hist['date'].nunique()} -> {out}")
    if not hist.empty:
        print(hist.groupby("symbol")[["cm30_iv", "front_iv"]].median().mul(100).round(2).to_string())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
