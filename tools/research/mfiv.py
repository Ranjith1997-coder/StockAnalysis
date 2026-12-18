"""Model-free implied variance (CBOE/India-VIX style) from NSE/BSE EOD chains.

Per (date, symbol):
  1. drop untraded rows (volume=0) / no-trade theoretical settle marks; require
     minimum contracts and OI (in lots) by DTE bucket, plus a stale-close guard
     vs settle when volume is small;
  2. forward F: median parity over up-to-3 most liquid paired strikes within
     ±3% of spot, cross-checked vs same-expiry index future close (0.25%);
  3. K0 = highest listed strike <= F; OTM puts below, OTM calls above, average
     CE/PE at K0; walk outward on the listed grid with monotonicity and a
     two-consecutive-dead-strike truncation;
  4. annualised variance = (2/T)*sum(dK/K^2 * e^{rT} Q(K)) - (1/T)*(F/K0 - 1)^2;
  5. interpolate total variance to CM7 / CM14 / CM30.
Tier 2 (legacy early years) relaxes volume/OI and wing count; Tier 3 allows the
settle price only for K0 near the forward (never for OTM wings).
"""
from __future__ import annotations

import math

import numpy as np
import pandas as pd

from lib.fno.conventions import FALLBACK_LOT_SIZES, RISK_FREE

CM_TARGETS = ((7, 3.0), (14, 5.0), (30, 8.0))   # (target days, min front DTE)


def _min_gates(dte_cal: float, tier: int) -> tuple[int, int]:
    if tier == 0:
        return 1, 1
    if tier >= 2:
        return 3, 20
    if dte_cal <= 10:
        return 25, 100
    if dte_cal <= 45:
        return 10, 50
    return 5, 25


def compute_mfiv_slice(df_exp: pd.DataFrame, spot: float, T_years: float,
                       r: float = RISK_FREE, near_fut_carry: float | None = None,
                       same_exp_fut: float | None = None, tier: int = 1) -> dict:
    """df_exp columns: strike, option_type ('CE'/'PE'), close, settle, volume, oi_contracts (lots)."""
    if df_exp is None or df_exp.empty or spot <= 0 or T_years <= 0:
        return {"valid": False, "reason": "bad_input"}
    dte_cal = T_years * 365.0
    min_vol, min_oi = _min_gates(dte_cal, tier)
    piv = df_exp.pivot_table(index="strike", columns="option_type",
                             values=["close", "settle", "volume", "oi_contracts"], aggfunc="first")
    for col in (("close", "CE"), ("close", "PE")):
        if col not in piv.columns:
            return {"valid": False, "reason": "missing_ce_or_pe"}
    strikes = piv.index.values.astype(float)
    near = np.abs(strikes - spot) / spot <= 0.03
    if near.sum() < 3:
        return {"valid": False, "reason": "sparse_atm_grid"}
    diffs = np.diff(strikes[near])
    diffs = diffs[diffs > 0]
    base_step = float(pd.Series(diffs).mode().iloc[0]) if len(diffs) else 50.0

    def is_liquid(side: str) -> np.ndarray:
        c = piv[("close", side)].fillna(0.0).values.astype(float)
        s = piv[("settle", side)].fillna(0.0).values.astype(float)
        v = piv[("volume", side)].fillna(0.0).values.astype(float)
        oi = piv[("oi_contracts", side)].fillna(0.0).values.astype(float)
        if tier == 0:
            return (c > 0.05) & (v >= 1)
        stale_cut = 0.15 if tier >= 2 else 0.20
        stale = (v < 25) & (s > 0) & (np.abs(c - s) / np.maximum(s, 1.0) > stale_cut)
        return (c > 0.05) & (v >= min_vol) & (oi >= min_oi) & (~stale)

    liq_ce, liq_pe = is_liquid("CE"), is_liquid("PE")
    ce_px = piv[("close", "CE")].fillna(0.0).values.astype(float)
    pe_px = piv[("close", "PE")].fillna(0.0).values.astype(float)
    if tier >= 3:
        # K0-patch only: allow settle where close is zero and strike is within 1.5% of forward
        pass
    paired = liq_ce & liq_pe & (np.abs(strikes - spot) / spot <= 0.03)
    if paired.sum() >= 2:
        idx_p = np.where(paired)[0]
        order = np.argsort(np.abs(ce_px[idx_p] - pe_px[idx_p]))[:3]
        top = idx_p[order]
        f_par = float(np.median(strikes[top] + math.exp(r * T_years) * (ce_px[top] - pe_px[top])))
        # Parity on liquid paired strikes is the primary forward (it embeds
        # dividends/basis); override only when the same-expiry future disagrees
        # materially, never replace by a synthetic cost-of-carry.
        if same_exp_fut is not None and same_exp_fut > 0 and abs(f_par - same_exp_fut) / same_exp_fut > 0.0025:
            F = float(same_exp_fut)
        else:
            F = f_par
    else:
        F = float(same_exp_fut if same_exp_fut and same_exp_fut > 0
                  else spot * math.exp((near_fut_carry if near_fut_carry is not None else r) * T_years))

    le_f = strikes[strikes <= F]
    if len(le_f) == 0:
        return {"valid": False, "reason": "no_strike_below_F"}
    K0 = float(le_f[-1])
    k0_idx = int(np.searchsorted(strikes, K0))

    def walk_wing(indices, px, liq):
        kept_k, kept_q = [], []
        consec_dead, last_q, last_k = 0, np.inf, K0
        for i in indices:
            k = strikes[i]
            missed = max(0, int(round(abs(k - last_k) / base_step)) - 1)
            if missed >= 2:
                break
            consec_dead += missed
            if consec_dead >= 2:
                break
            if liq[i]:
                q = float(px[i])
                if q <= last_q + 1e-6:
                    kept_k.append(k)
                    kept_q.append(q)
                    last_q = q
                consec_dead = 0
            else:
                consec_dead += 1
            last_k = k
            if consec_dead >= 2:
                break
        return kept_k, kept_q

    put_k, put_q = walk_wing(range(k0_idx - 1, -1, -1), pe_px, liq_pe)
    call_k, call_q = walk_wing(range(k0_idx + 1, len(strikes)), ce_px, liq_ce)
    min_wings = 4 if tier >= 2 else 5
    if len(put_k) < min_wings or len(call_k) < min_wings:
        return {"valid": False, "reason": f"thin_strip_p{len(put_k)}_c{len(call_k)}"}

    if liq_ce[k0_idx] and liq_pe[k0_idx]:
        q_k0 = 0.5 * (ce_px[k0_idx] + pe_px[k0_idx])
    elif liq_pe[k0_idx]:
        q_k0 = pe_px[k0_idx] + 0.5 * max(0.0, (F - K0) * math.exp(-r * T_years))
    elif liq_ce[k0_idx]:
        q_k0 = ce_px[k0_idx] - 0.5 * max(0.0, (F - K0) * math.exp(-r * T_years))
    elif tier >= 3 and abs(K0 - F) / F <= 0.015:
        s_ce = float(piv[("settle", "CE")].fillna(0).iloc[k0_idx])
        s_pe = float(piv[("settle", "PE")].fillna(0).iloc[k0_idx])
        cand = [x for x in (s_ce, s_pe) if x > 0]
        if not cand:
            return {"valid": False, "reason": "illiquid_k0"}
        q_k0 = float(np.mean(cand))
    else:
        return {"valid": False, "reason": "illiquid_k0"}

    strip_k = np.array(put_k[::-1] + [K0] + call_k, dtype=float)
    strip_q = np.array(put_q[::-1] + [q_k0] + call_q, dtype=float)
    dk = np.empty_like(strip_k)
    dk[1:-1] = 0.5 * (strip_k[2:] - strip_k[:-2])
    dk[0] = strip_k[1] - strip_k[0]
    dk[-1] = strip_k[-1] - strip_k[-2]
    var = (2.0 / T_years) * float(np.sum((dk / strip_k ** 2) * math.exp(r * T_years) * strip_q)) \
          - (1.0 / T_years) * ((F / K0 - 1.0) ** 2)
    if not np.isfinite(var) or var <= 1e-4:
        return {"valid": False, "reason": "nonpositive_var"}
    return {"valid": True, "reason": "ok", "mfiv_var": float(var), "forward": F, "k0": K0,
            "n_puts": len(put_k), "n_calls": len(call_k),
            "low_moneyness": float(strip_k[0] / F), "high_moneyness": float(strip_k[-1] / F)}


def interpolate_cm_var(slices: list[tuple[float, float]], target_days: float,
                       min_front_days: float) -> float:
    """Total-variance interpolation of (T_years, annualised variance) to target days."""
    t_star = target_days / 365.0
    elig = sorted((t, v) for t, v in slices if v and v > 0 and t * 365.0 >= min_front_days)
    if not elig:
        return float("nan")
    below = [(t, v) for t, v in elig if t <= t_star]
    above = [(t, v) for t, v in elig if t > t_star]
    if below and above:
        t1, v1 = below[-1]
        t2, v2 = above[0]
        if abs(t2 - t1) < 1e-9:
            return float(v1)
        w1, w2 = t1 * v1, t2 * v2
        w_star = w1 * (t2 - t_star) / (t2 - t1) + w2 * (t_star - t1) / (t2 - t1)
        return float(w_star / t_star)
    nearest = (below[-1] if below else above[0])
    if abs(nearest[0] - t_star) * 365.0 <= 3.0:
        return float(nearest[1])
    return float("nan")


def build_mfiv_history(options: pd.DataFrame, indices: pd.DataFrame | None = None,
                       symbols=("NIFTY", "BANKNIFTY", "SENSEX"),
                       start: str = "2024-01-01", end: str | None = None) -> pd.DataFrame:
    """Per date/symbol MFIV CM7/CM14/CM30 (vol and variance) from EOD chains."""
    opt = options[options["symbol"].isin(symbols) & (options["instrument"] == "OPT")].copy()
    if start:
        opt = opt[opt["date"] >= start[:10]]
    if end:
        opt = opt[opt["date"] <= end[:10]]
    if opt.empty:
        return pd.DataFrame()
    opt["dte"] = (pd.to_datetime(opt["expiry"]) - pd.to_datetime(opt["date"])).dt.days
    opt = opt[(opt["dte"] >= 3) & (opt["dte"] <= 75)].copy()
    lot_fb = opt["symbol"].map(FALLBACK_LOT_SIZES).fillna(1.0)
    lot = pd.to_numeric(opt.get("lot_size"), errors="coerce").fillna(lot_fb)
    opt["lot_size"] = lot
    opt["oi_contracts"] = pd.to_numeric(opt["oi"], errors="coerce").fillna(0.0) / lot
    opt["volume"] = pd.to_numeric(opt["volume"], errors="coerce").fillna(0.0)
    opt["close"] = pd.to_numeric(opt["close"], errors="coerce").fillna(0.0)
    opt["settle"] = pd.to_numeric(opt["settle"], errors="coerce").fillna(0.0)
    # same-expiry futures close (for forward cross-check)
    fut = options[(options["symbol"].isin(symbols)) & (options["instrument"] == "FUT")][["date", "symbol", "expiry", "close"]]
    fut = fut.dropna().groupby(["date", "symbol", "expiry"])["close"].median()

    idx_close = {}
    if indices is not None and not indices.empty:
        idx_close = indices[indices["symbol"].isin(symbols)].set_index(["date", "symbol"])["close"].to_dict()

    out_rows = []
    for (day, sym), day_df in opt.groupby(["date", "symbol"]):
        slices = []
        tier_used = {}
        for expiry, g in day_df.groupby("expiry"):
            dte = float(g["dte"].iloc[0])
            if dte <= 0:
                continue
            spot_vals = pd.to_numeric(g["underlying"], errors="coerce").dropna() if "underlying" in g.columns else pd.Series(dtype=float)
            spot = float(spot_vals.median()) if len(spot_vals) and spot_vals.median() > 0 else float(idx_close.get((day, sym), 0.0) or 0.0)
            if spot <= 0:
                continue
            same_fut = fut.get((day, sym, expiry))
            res = None
            tiers = (1,) if day >= "2021-01-01" else (1, 2, 3)
            for tier in tiers:
                res = compute_mfiv_slice(g, spot, dte / 365.0, same_exp_fut=float(same_fut) if same_fut else None, tier=tier)
                if res.get("valid"):
                    tier_used[expiry] = tier
                    break
            if res and res.get("valid"):
                slices.append((dte / 365.0, res["mfiv_var"]))
        if not slices:
            continue
        row = {"date": day, "symbol": sym, "n_expiries": len(slices)}
        for target, min_front in CM_TARGETS:
            v = interpolate_cm_var(slices, target, min_front)
            row[f"mfiv_cm{target}_var"] = v
            row[f"mfiv_cm{target}_vol"] = math.sqrt(v) if v == v and v > 0 else float("nan")
        out_rows.append(row)
    df = pd.DataFrame(out_rows).sort_values(["symbol", "date"]).reset_index(drop=True) if out_rows else pd.DataFrame()
    return df
