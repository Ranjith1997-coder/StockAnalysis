"""H-006: SVI skew/wing richness standalone 1R credit spread, weekly expiry, post-cost."""
from __future__ import annotations
import numpy as np
import pandas as pd
from tools.eod_warehouse.store import load_dataset

R = 10000.0
LOT = {"NIFTY": 75, "SENSEX": 20}

def _z(s: pd.Series, n=60):
    med = s.expanding(min_periods=n).median().shift(1)
    mad = (s - s.expanding(min_periods=n).median()).abs().expanding(min_periods=n).median().shift(1)
    return (s - med) / (1.4826 * mad.replace(0, np.nan))

def signals():
    s = pd.read_parquet("data/eod_warehouse/derived/eod_ssvi_history.parquet").sort_values(["symbol","date"])
    out = []
    for sym in ("NIFTY","SENSEX"):
        d = s[s.symbol==sym].copy()
        d["z_rr"] = _z(d["rr25_norm_cm14"]); d["z_bf"] = _z(d["bf25_norm_cm14"])
        d["side"] = np.where(d.z_rr >= 1.0, "PUT", np.where(d.z_rr <= -1.0, "CALL", ""))
        out.append(d[d.side != ""][["date","symbol","side","z_rr","z_bf","rr25_norm_cm14","bf25_norm_cm14"]])
    return pd.concat(out, ignore_index=True)

def px(ch, d, sym, exp, k, ot):
    r = ch[(ch.date==d)&(ch.symbol==sym)&(ch.expiry==exp)&(ch.strike==k)&(ch.option_type==ot)]
    if r.empty: return np.nan
    v = float(r.iloc[0]["settle"])
    return v if np.isfinite(v) and v>=0 else np.nan

def costs(sym, d, sell_prem, buy_prem, lot):
    stt_rate = 0.0015 if d >= "2026-04-01" else 0.001
    stt = stt_rate * sell_prem * lot
    brok = 20.0 * 4
    return stt + brok

def run():
    sig = signals()
    opts = pd.concat([load_dataset("options", start="2024-01-01"), load_dataset("options_bse", start="2024-01-01")], ignore_index=True)
    opts = opts[opts.instrument=="OPT"]
    trades, seen = [], set()
    for sym in ("NIFTY","SENSEX"):
        ch = opts[opts.symbol==sym].copy(); cal = sorted(ch.date.unique())
        for _, row in sig[sig.symbol==sym].sort_values("date").iterrows():
            d = row.date; ss = ch[ch.date==d]
            S = float(ss[ss.underlying>0].iloc[0]["underlying"])
            exps = sorted([e for e in ss.expiry.unique() if 12 <= (pd.Timestamp(e)-pd.Timestamp(d)).days <= 17])
            if not exps: continue
            exp = exps[0]
            if (sym, exp) in seen: continue
            seen.add((sym, exp))
            strikes = sorted(ss[ss.expiry==exp].strike.unique())
            atm = min(strikes, key=lambda k: abs(k-S))
            xs = [x for x in cal if x > d and (pd.Timestamp(exp)-pd.Timestamp(x)).days <= 7]
            if not xs: continue
            xd = xs[0]; side = row.side
            ot = "PE" if side=="PUT" else "CE"
            sp = px(ch, d, sym, exp, atm, ot)
            if not np.isfinite(sp): continue
            # 1R-budgeted wing: short ATM option, long further OTM; max loss <= 1.0R per lot
            cand = [k for k in strikes if (k < atm if side=="PUT" else k > atm)]
            cand.sort(reverse=(side=="PUT"))
            wk = None
            for k in cand:
                wp = px(ch, d, sym, exp, k, ot)
                if not np.isfinite(wp) or wp > sp: continue
                width = abs(k-atm)
                maxloss = (width - (sp - wp)) * LOT[sym]
                if maxloss <= R:
                    wk, wp = k, wp; break
            if wk is None: continue
            sr = px(ch, xd, sym, exp, atm, ot); wr = px(ch, xd, sym, exp, wk, ot)
            if not np.isfinite(sr) or not np.isfinite(wr): continue
            slip = 0.005 * (sp + wp + sr + wr)
            gross_lot = (sp - wp) - (sr - wr) - slip
            tc = costs(sym, d, sp, wp, LOT[sym])
            pnl = gross_lot * LOT[sym] - tc
            trades.append(dict(sym=sym, entry=d, exit=xd, exp=exp, side=side, S=round(S,1), strike=atm, wing=wk,
                               prem=round(sp-wp,2), pnl=round(pnl,0), z_rr=round(row.z_rr,2)))
    t = pd.DataFrame(trades)
    if t.empty: return t
    t["slice"] = t.sym + "_" + t.entry.str[:4]
    return t

if __name__ == "__main__":
    t = run()
    if t.empty: print("no trades")
    else:
        print(t.groupby("slice").pnl.agg(["count","sum","mean"]).round(0).to_string())
        print("win", round((t.pnl>0).mean(),3), "total", t.pnl.sum(), "avgR", round(t.pnl.mean()/R,3))
        print(t.tail(4).to_string(index=False))
