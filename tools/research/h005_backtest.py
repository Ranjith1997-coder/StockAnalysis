"""H-005 weekly 14->7 DTE defined-risk straddle backtest, 3-tier split."""
from __future__ import annotations
import numpy as np
import pandas as pd
from tools.eod_warehouse.store import load_dataset
from tools.research.h005_signal import build

R = 10000.0
LOT = {"NIFTY": 75, "SENSEX": 20}

def leg_price(ch, d, sym, exp, k, ot):
    r = ch[(ch.date == d) & (ch.symbol == sym) & (ch.expiry == exp) & (ch.strike == k) & (ch.option_type == ot)]
    if r.empty: return np.nan
    v = r.iloc[0]["settle"]
    return float(v) if np.isfinite(v) and v >= 0 else np.nan

def sim():
    sig = build(); sig["year"] = sig.date.str[:4]
    opts = pd.concat([load_dataset("options", start="2024-01-01"), load_dataset("options_bse", start="2024-01-01")], ignore_index=True)
    trades = []
    seen = set()
    for sym in ("NIFTY", "SENSEX"):
        ch = opts[(opts.symbol == sym) & (opts.instrument == "OPT")].copy()
        cal = sorted(ch.date.unique())
        g = sig[(sig.symbol == sym) & sig.gate].sort_values("date")
        for _, row in g.iterrows():
            d = row.date; S = float(ch[(ch.date == d) & (ch.underlying > 0)].iloc[0]["underlying"])
            exps = sorted([e for e in ch[ch.date == d].expiry.unique() if 12 <= (pd.Timestamp(e) - pd.Timestamp(d)).days <= 17])
            if not exps: continue
            exp = exps[0]
            if (sym, exp) in seen: continue
            seen.add((sym, exp))
            strikes = sorted(ch[(ch.date == d) & (ch.expiry == exp)].strike.unique())
            atm = min(strikes, key=lambda k: abs(k - S))
            c_atm = leg_price(ch, d, sym, exp, atm, "CE"); p_atm = leg_price(ch, d, sym, exp, atm, "PE")
            if not np.isfinite(c_atm) or not np.isfinite(p_atm): continue
            credit = c_atm + p_atm
            # exit date: first trading day with DTE <=7
            xs = [x for x in cal if x > d and (pd.Timestamp(exp) - pd.Timestamp(x)).days <= 7]
            if not xs: continue
            xd = xs[0]
            # max loss <= 1.2R per lot => max payoff loss on upside/downside
            best = None
            for kw in [s for s in strikes if s > atm]:
                cw = leg_price(ch, d, sym, exp, kw, "CE")
                if not np.isfinite(cw) or cw > c_atm: continue
                ml_up = (kw - atm) - (c_atm - cw) + p_atm  # worst if expires above kw: payout infinite? capped: loss=(kw-atm)-credit+wing dist? defined-risk loss
                # short straddle + long call kw: max loss = (kw-atm) - credit if S>kw? Actually capped at kw: loss=(kw-atm) - credit... wing caps at kw -> loss = (kw-atm) - credit
                loss_up = (kw - atm) - credit
                if best is None or abs(loss_up) < abs(best[0]): best = (loss_up, kw, cw, "CE")
                if loss_up > -1.2 * R / LOT[sym]: break
            cw = best
            if cw is None: continue
            kw = cw[1]; cwp = leg_price(ch, d, sym, exp, kw, "CE")
            # put wing symmetric distance
            kp = atm - (kw - atm); pw = leg_price(ch, d, sym, exp, kp, "PE")
            if not np.isfinite(pw) or not np.isfinite(cwp): continue
            cres = leg_price(ch, xd, sym, exp, atm, "CE"); pres = leg_price(ch, xd, sym, exp, atm, "PE")
            cwr = leg_price(ch, xd, sym, exp, kw, "CE"); pwr = leg_price(ch, xd, sym, exp, kp, "PE")
            if not (np.isfinite([cres, pres, cwr, pwr]).all()): continue
            # P&L per lot: sell ATM straddle, buy wings
            pnl_lot = (c_atm + p_atm - cwp - pw) - (cres + pres - cwr - pwr)
            slip = 0.005
            pnl_lot -= slip * (c_atm + p_atm + cwp + pw + cres + pres + cwr + pwr)
            trades.append(dict(sym=sym, entry=d, exit=xd, exp=exp, S=S, atm=atm, kw=kw, kp=kp,
                               credit=round(credit, 2), max_loss=(kw-atm-credit)*LOT[sym], pnl=round(pnl_lot*LOT[sym], 0),
                               S_t=round(row.S_t, 2), vol_edge=round(row.vol_edge, 3)))
    return pd.DataFrame(trades)

if __name__ == "__main__":
    t = sim()
    if t.empty: print("no trades")
    else:
        t["year"] = t.entry.str[:4]
        print(t.to_string(index=False))
        print(t.groupby(["sym","year"]).pnl.agg(["count","sum","mean"]).round(0).to_string())
        print("win rate", round((t.pnl>0).mean(),3), "total", t.pnl.sum())
