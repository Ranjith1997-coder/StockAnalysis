"""D4: EOD delta-hedged short-straddle barometer (14->7 DTE weeks, NIFTY).

On each NIFTY roll day t enter short ATM straddle on the ~14-day expiry E2 at
CLOSE; hedge delta daily with the parity forward (synthetic, no lot constraint);
exit 5 sessions later at CLOSE; no costs (barometer). Compare mean P&L by year
and Spearman IC with log(MFIV14 / MA14_RV).
"""
from __future__ import annotations

import math

import numpy as np
import pandas as pd
from scipy.stats import spearmanr

from tools.eod_warehouse.store import load_dataset
from tools.research.eod_iv import implied_vol
from tools.research.vol_forecast import realised_variance_ohlc


def _chain(day: pd.DataFrame):
    piv = day.pivot_table(index="strike", columns="option_type", values="close", aggfunc="first")
    if "CE" not in piv.columns or "PE" not in piv.columns:
        return None
    piv = piv[["CE", "PE"]].apply(pd.to_numeric, errors="coerce")
    return piv[(piv["CE"] > 0) & (piv["PE"] > 0)].dropna()


def _forward(piv: pd.DataFrame, spot: float, T: float, r: float = 0.065):
    near = piv[(piv.index > spot * 0.97) & (piv.index < spot * 1.03)]
    if len(near) < 2:
        return None
    diff = (near["CE"] - near["PE"]).abs().sort_values().index[:3]
    f = near.loc[diff].index.to_numpy() + math.exp(r * T) * (near.loc[diff, "CE"].to_numpy() - near.loc[diff, "PE"].to_numpy())
    return float(np.median(f))


def _straddle_delta(F, K, T, iv):
    if iv is None or not np.isfinite(iv) or iv <= 0:
        return 0.0
    s = iv or 0.2
    d1 = (math.log(F / K) + 0.5 * s * s * T) / (s * math.sqrt(T))
    from scipy.stats import norm
    return float(norm.cdf(d1) + norm.cdf(d1) - 1.0)   # call + put delta


def run(options: pd.DataFrame, indices: pd.DataFrame) -> pd.DataFrame:
    o = options[(options["symbol"] == "NIFTY") & (options["instrument"] == "OPT")].copy()
    o["close"] = pd.to_numeric(o["close"], errors="coerce")
    o = o[o["close"] > 0]
    dates = sorted(o["date"].unique())
    roll_days = sorted(o.groupby("date")["expiry"].apply(lambda s: (s == _).any() if False else False).index)  # placeholder
    # roll day = date with a 0-DTE expiry
    dte0 = o.assign(dte=(pd.to_datetime(o.expiry) - pd.to_datetime(o.date)).dt.days)
    roll_days = sorted(dte0.loc[dte0["dte"] == 0, "date"].unique())
    rv = realised_variance_ohlc(indices, "NIFTY").set_index("date")
    rv["rv14_vol"] = np.sqrt(rv["rv_gk"].rolling(14).mean())
    mf = pd.read_parquet("data/eod_warehouse/derived/eod_mfiv_history.parquet")
    mf = mf[mf["symbol"] == "NIFTY"].set_index("date")
    idx_pos = {d: i for i, d in enumerate(dates)}
    out = []
    for t in roll_days:
        day = o[o["date"] == t].copy()
        day["dte"] = (pd.to_datetime(day["expiry"]) - pd.to_datetime(t)).dt.days
        cand = sorted(day.loc[(day["dte"] >= 10) & (day["dte"] <= 21), "expiry"].unique())
        if not cand:
            continue
        E = cand[0]
        g = day[day["expiry"] == E]
        piv = _chain(g)
        if piv is None or len(piv) < 5:
            continue
        spot = float(pd.to_numeric(g["underlying"], errors="coerce").median())
        dte = float(g["dte"].iloc[0]); T = dte / 365.0
        F0 = _forward(piv, spot, T)
        if not F0:
            continue
        K = float(min(piv.index, key=lambda k: abs(k - F0)))
        P0 = float(piv.loc[K, "CE"] + piv.loc[K, "PE"])
        entry_prem = P0
        i0 = idx_pos[t]
        if i0 + 5 >= len(dates):
            continue
        F_prev = F0; pnl = 0.0; ok = True
        for step in range(1, 6):
            d = dates[i0 + step]
            gd = o[(o["date"] == d) & (o["expiry"] == E)]
            pivd = _chain(gd)
            if pivd is None or K not in pivd.index:
                ok = False; break
            spotd = float(pd.to_numeric(gd["underlying"], errors="coerce").median())
            Td = (pd.Timestamp(E) - pd.Timestamp(d)).days / 365.0
            Fd = _forward(pivd, spotd, Td) or F_prev
            ivc = implied_vol(F_prev, K, Td + 1/365, float(pivd.loc[K, "CE"]), True, r=0.065)
            ivp = implied_vol(F_prev, K, Td + 1/365, float(pivd.loc[K, "PE"]), False, r=0.065)
            iv = np.nanmean([ivc if ivc else np.nan, ivp if ivp else np.nan])
            h = _straddle_delta(F_prev, K, max(Td, 1/365), iv if np.isfinite(iv) else 0.15)
            # straddle priced from the OTM leg + parity (avoids stale ITM CLOSE)
            disc = math.exp(-0.065 * Td)
            if K >= F_prev:
                c_otm = float(pivd.loc[K, "CE"])
                p1 = 2.0 * c_otm + disc * (K - F_prev)
            else:
                p_otm = float(pivd.loc[K, "PE"])
                p1 = 2.0 * p_otm + disc * (F_prev - K)
            P1 = float(p1)
            pnl += -(P1 - P0) + h * (Fd - F_prev)
            P0 = P1; F_prev = Fd
        if not ok:
            continue
        sig = np.nan
        if t in mf.index and t in rv.index:
            a, b = mf.loc[t, "mfiv_cm14_vol"], rv.loc[t, "rv14_vol"]
            if a == a and b == b and a > 0 and b > 0:
                sig = float(np.log(a / b))
        out.append({"date": t, "expr": E, "pnl": pnl, "premium": float(piv.loc[K, "CE"] + piv.loc[K, "PE"]),
                    "r": pnl / max(entry_prem, 1e-6), "signal": sig,
                    "ret_on_spot": pnl / max(F0, 1e-6)})
    return pd.DataFrame(out)


def main() -> int:
    options = load_dataset("options", start="2024-01-01")
    indices = load_dataset("indices", start="2024-01-01")
    df = run(options, indices)
    df["year"] = df["date"].str[:4]
    print("trades", len(df), "years", df.groupby("year").size().to_dict())
    print("mean PnL pts by year", df.groupby("year")["pnl"].agg(["mean", "count"]).round(1).to_dict())
    for label, s in (("all", df), ("2025", df[df.year == "2025"]), ("2026", df[df.year == "2026"])):
        s2 = s.dropna(subset=["signal", "r"])
        if len(s2) > 5:
            ic = spearmanr(s2["signal"], s2["r"])
            ics = spearmanr(s2["signal"], s2["ret_on_spot"])
            print(label, "n", len(s2), "IC(signal->r%)", round(float(ic.statistic), 3), "p", round(float(ic.pvalue), 3), "IC->ret/spot", round(float(ics.statistic), 3))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
