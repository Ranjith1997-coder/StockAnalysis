"""D3 variants: ExPost (remove top-5 rv_overnight days/yr) vs Calendar (scheduled events)."""
from __future__ import annotations
import pandas as pd
import numpy as np
from tools.eod_warehouse.store import load_dataset
from tools.research.vol_forecast import realised_variance_ohlc

def run():
    idx=load_dataset("indices"); ev=pd.read_csv("data/events_2019_2026.csv")
    reaction=set(ev["reaction_date_ist"].astype(str)); mf=pd.read_parquet("data/eod_warehouse/derived/eod_mfiv_history.parquet")
    g=realised_variance_ohlc(idx,"NIFTY").sort_values("date").reset_index(drop=True)
    g["rv_total"]=g["rv_gk"]; g["year"]=g["date"].str[:4]
    g["med_on"]=g.groupby("year")["rv_overnight"].transform("median")
    def vrp_frame(series):
        t=series.shift(-1).rolling(5).mean().shift(-(4)) if False else None
        v=series.to_numpy(); n=len(v); fwd=np.full(n,np.nan)
        for i in range(n-5): fwd[i]=v[i+1:i+6].mean()
        d=pd.DataFrame({"date":g["date"],"rv5":fwd})
        m=mf[mf.symbol=="NIFTY"][["date","mfiv_cm14_var"]].merge(d,on="date")
        m["year"]=m["date"].str[:4]
        return m.dropna()
    # baseline
    base=vrp_frame(g["rv_total"])
    out={"base":base.groupby("year").apply(lambda s: ((s.mfiv_cm14_var-s.rv5)*10000).mean()).round(1).to_dict()}
    # ExPost: replace top-5 rv_overnight per year with median
    g2=g.copy()
    for yr,s in g.groupby("year"):
        top=s["rv_overnight"].nlargest(5).index
        g2.loc[top,"rv_overnight"]=g2.loc[top,"med_on"]
    g2["rv_total"]=g2["rv_gk_intraday"]+g2["rv_overnight"]
    ex=vrp_frame(g2["rv_total"])
    out["ex_top5"]=ex.groupby("year").apply(lambda s: ((s.mfiv_cm14_var-s.rv5)*10000).mean()).round(1).to_dict()
    # Calendar: replace only scheduled reaction sessions
    g3=g.copy(); mask=g3["date"].isin(reaction)
    g3.loc[mask,"rv_overnight"]=g3.loc[mask,"med_on"]
    g3["rv_total"]=g3["rv_gk_intraday"]+g3["rv_overnight"]
    cal=vrp_frame(g3["rv_total"])
    out["calendar"]=cal.groupby("year").apply(lambda s: ((s.mfiv_cm14_var-s.rv5)*10000).mean()).round(1).to_dict()
    # capture
    g["rank_year"]=g.groupby("year")["rv_overnight"].rank(ascending=False)
    top10=g[(g.year>="2020")&(g.rank_year<=10)]
    out["top10_capture_2020_26"]=round(float(top10.date.isin(reaction).mean()),3)
    t26=g[(g.year=="2026")&(g.rank_year<=10)]
    out["top10_capture_2026"]=round(float(t26.date.isin(reaction).mean()),3)
    t26_all=g[(g.year=="2026")]
    out["variance_share_on_reaction_2026"]=round(float(t26_all.loc[t26_all.date.isin(reaction),"rv_overnight"].sum()/t26_all.rv_overnight.sum()),3)
    return out
if __name__=="__main__":
    print(run())
