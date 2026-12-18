"""H-007 pooled event crush: short ATM straddle + 1R wings across scheduled events, post-cost."""
from __future__ import annotations
import numpy as np
import pandas as pd
from tools.eod_warehouse.store import load_dataset

R = 10000.0; LOT = {"NIFTY": 75, "SENSEX": 20, "BANKNIFTY": 35}

def px(ch, d, sym, exp, k, ot):
    r = ch[(ch.date==d)&(ch.symbol==sym)&(ch.expiry==exp)&(ch.strike==k)&(ch.option_type==ot)]
    if r.empty: return np.nan
    v = float(r.iloc[0]["settle"])
    return v if np.isfinite(v) and v>=0 else np.nan

def tc(sym, d, sp, lot):
    stt = (0.0015 if d>="2026-04-01" else 0.001) * sp * lot
    return stt + 20.0*4

def run():
    ev = pd.read_csv("data/events_2019_2026.csv")
    ev = ev[ev["event_type"].astype(str).str.contains("CPI|FOMC|MPC|Budget", case=False, na=False)]
    rdates = sorted(ev.reaction_date_ist.astype(str).unique())
    opts = pd.concat([load_dataset("options", start="2024-01-01"), load_dataset("options_bse", start="2024-01-01")], ignore_index=True)
    opts = opts[opts.instrument=="OPT"]
    out, seen = [], set()
    for sym in ("NIFTY","SENSEX"):
        ch = opts[opts.symbol==sym].copy(); cal = sorted(ch.date.unique()); calset=set(cal)
        for rd in rdates:
            if rd not in calset: continue
            prior = [x for x in cal if x < rd]
            if not prior: continue
            d = prior[-1]
            ss = ch[ch.date==d]
            if ss.empty: continue
            S = float(ss[ss.underlying>0].iloc[0]["underlying"])
            exps = sorted([e for e in ss.expiry.unique() if pd.Timestamp(e) > pd.Timestamp(rd) and (pd.Timestamp(e)-pd.Timestamp(d)).days <= 30])
            if not exps: continue
            exp = exps[0]
            if (sym, exp, rd) in seen: continue
            seen.add((sym, exp, rd))
            strikes = sorted(ss[ss.expiry==exp].strike.unique())
            atm = min(strikes, key=lambda k: abs(k-S))
            ce = px(ch,d,sym,exp,atm,"CE"); pe = px(ch,d,sym,exp,atm,"PE")
            if not np.isfinite(ce) or not np.isfinite(pe): continue
            credit = ce+pe
            # wings: nearest OTM strikes both sides keeping max loss <=1R per lot
            up = [k for k in strikes if k>atm]; dn = [k for k in strikes if k<atm]
            tgt = credit + 0.5*R/LOT[sym]
            wc = min(up, key=lambda k: abs((k-atm)-tgt)) if up else None
            wp = min(dn, key=lambda k: abs((atm-k)-tgt)) if dn else None
            if wc is None or wp is None: continue
            cwr = px(ch,d,sym,exp,wc,"CE"); pwr = px(ch,d,sym,exp,wp,"PE")
            if not np.isfinite(cwr) or not np.isfinite(pwr): continue
            cw, pw = cwr, pwr
            net_cr = ce + pe - cwr - pwr
            maxloss = max(wc-atm, atm-wp) - net_cr
            if not np.isfinite(maxloss) or maxloss*LOT[sym] > R*1.001: continue
            try:
                S2 = float(ch[(ch.date==rd)&(ch.underlying>0)].iloc[0]["underlying"])
            except Exception:
                continue
            def exv(k, ot):
                v = px(ch,rd,sym,exp,k,ot)
                if not np.isfinite(v): return np.nan
                intr = max(S2-k,0.0) if ot=="CE" else max(k-S2,0.0)
                return max(v, intr)
            ce2 = exv(atm,"CE"); pe2 = exv(atm,"PE"); cw2 = exv(wc,"CE"); pw2 = exv(wp,"PE")
            if not np.isfinite([ce2,pe2,cw2,pw2]).all(): continue
            slip = 0.005*(ce+pe+cw+pw+ce2+pe2+cw2+pw2)
            gross = ((ce+pe-cw-pw) - (ce2+pe2-cw2-pw2) - slip) * LOT[sym]
            pnl = gross - tc(sym, d, ce+pe, LOT[sym])
            out.append(dict(sym=sym, event_date=rd, entry=d, exp=exp, S=round(S,1), atm=atm, pnl=round(pnl,0), y=d[:4]))
    return pd.DataFrame(out)

if __name__ == "__main__":
    t=run()
    if t.empty: print("no trades")
    else:
        print(t.to_string(index=False))
        print(t.groupby(["sym","y"]).pnl.agg(["count","sum","mean"]).round(0).to_string())
        rng=np.random.default_rng(42)
        for name,m in [("design_2025",t[t.y=="2025"]),("veto_2026",t[t.y=="2026"])]:
            x=m.pnl.to_numpy()
            if len(x)<2: print(name,"insufficient",len(x)); continue
            bs=[rng.choice(x,len(x),replace=True).sum() for _ in range(10000)]
            print(name,"n",len(x),"sum",int(x.sum()),"mean",round(x.mean()),"90%CI",[int(np.percentile(bs,5)),int(np.percentile(bs,95))],"pos_frac",round(np.mean(np.array(bs)>0),3))
