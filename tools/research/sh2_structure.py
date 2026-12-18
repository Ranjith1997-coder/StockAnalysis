"""H-004: structure-level validation of NIFTY SH2 (vrp_z>0 & ret20>=0).

Pre-registered rule: one non-overlapping trade every >=21 sessions while the
signal is on; nearest NIFTY expiry with 30..45 calendar days; iron condor with
short strikes at ±1.0σ and wings at ±1.25σ (0.25σ ≈ 200 pts on NIFTY) around the parity forward; entry and
exit at settlement prices with 0.5 % (or 1 tick) slippage per leg/side and
statutory costs; max loss sized to 1R (₹10,000; ≤1.25R single lot allowed);
exit after 21 sessions. Baseline: same structure every 21 sessions regardless
of the signal.
"""
from __future__ import annotations

import argparse
import math
from pathlib import Path

import numpy as np
import pandas as pd

from lib.fno.charges import load_charges
from tools.eod_warehouse.store import load_dataset
from tools.research.eod_iv import expiry_atm_iv
from tools.research.vol_forecast import realised_variance_ohlc
from tools.research.vrp_study_v2 import build_panel

CAPITAL = 1_000_000.0
R_PCT = 0.01
HORIZON = 21
SHORT_MULT = 1.0
WING_MULT = 1.25
SLIP_PCT = 0.005
SYMBOL = "NIFTY"


def bootstrap_ci(values, n_boot: int = 5000, seed: int = 7) -> tuple[float, float]:
    a = np.asarray([v for v in values if np.isfinite(v)], dtype=float)
    if len(a) < 3:
        return (float("nan"), float("nan"))
    rng = np.random.default_rng(seed)
    means = rng.choice(a, size=(n_boot, len(a)), replace=True).mean(axis=1)
    return float(np.percentile(means, 5)), float(np.percentile(means, 95))


def _pivot(day: pd.DataFrame, expiry: str) -> pd.DataFrame:
    g = day[day["expiry"] == expiry].copy()
    g["price"] = np.where(g["settle"] > 0, g["settle"], g["close"])
    piv = g.pivot_table(index="strike", columns="option_type", values="price", aggfunc="last")
    if "CE" not in piv.columns or "PE" not in piv.columns:
        return pd.DataFrame()
    piv = piv[["CE", "PE"]].apply(pd.to_numeric, errors="coerce")
    return piv[(piv["CE"] > 0) & (piv["PE"] > 0)].sort_index()


def _nearest(strikes, target):
    return float(min(strikes, key=lambda k: abs(k - target)))


def select_condor(piv: pd.DataFrame, forward: float, sigma: float, T: float) -> dict | None:
    strikes = list(piv.index)
    if len(strikes) < 4 or forward <= 0 or sigma <= 0 or T <= 0:
        return None
    move = sigma * math.sqrt(T)
    sp = _nearest(strikes, forward * (1 - SHORT_MULT * move))
    sc = _nearest(strikes, forward * (1 + SHORT_MULT * move))
    puts_below = [k for k in strikes if k < sp]
    calls_above = [k for k in strikes if k > sc]
    if not puts_below or not calls_above:
        return None
    lp = _nearest(puts_below, forward * (1 - WING_MULT * move))
    lc = _nearest(calls_above, forward * (1 + WING_MULT * move))
    if not (lp < sp < sc < lc):
        return None
    px = {k: float(piv.loc[k, t]) for k, t in ((sp, "PE"), (sc, "CE"), (lp, "PE"), (lc, "CE"))}
    if min(px.values()) <= 0:
        return None
    return {"strike_lp": lp, "strike_sp": sp, "strike_sc": sc, "strike_lc": lc,
            "px_lp": px[lp], "px_sp": px[sp], "px_sc": px[sc], "px_lc": px[lc]}


def _costs(ch, qty: int, entry_short: float, entry_long: float,
           exit_short: float, exit_long: float) -> float:
    sell = entry_short + exit_long
    buy = entry_long + exit_short
    turnover = sell + buy
    brokerage = 8 * ch.brokerage_per_order
    exchange = turnover * qty * ch.exchange_pct(SYMBOL)
    stt = sell * qty * ch.stt_sell_pct
    stamp = buy * qty * ch.stamp_duty_buy_pct
    sebi = turnover * qty * (ch.sebi_fee_per_crore / 1e7)
    gst = (brokerage + exchange) * ch.gst_pct
    return brokerage + exchange + stt + stamp + sebi + gst


def select_entry(options: pd.DataFrame, entry_date: str) -> dict | None:
    """Pick expiry + iron condor and size to 1R at settlement prices (no exit)."""
    day = options[(options["date"] == entry_date) & (options["symbol"] == SYMBOL)
                  & (options["instrument"] == "OPT")].copy()
    if day.empty:
        return None
    day["dte"] = (pd.to_datetime(day["expiry"]) - pd.to_datetime(entry_date)).dt.days
    exps = sorted(day.loc[(day["dte"] >= 30) & (day["dte"] <= 45), "expiry"].unique())
    if not exps:
        return None
    expiry = exps[0]
    dte = int(day.loc[day["expiry"] == expiry, "dte"].iloc[0])
    piv = _pivot(day, expiry)
    if piv.empty:
        return None
    exp_day = day[day["expiry"] == expiry].copy()
    exp_day["price"] = np.where(exp_day["settle"] > 0, exp_day["settle"], exp_day["close"])
    atm = expiry_atm_iv(exp_day, dte)
    if atm is None:
        return None
    cond = select_condor(piv, atm["forward"], atm["iv"], dte / 365.0)
    if cond is None:
        return None
    entry_credit = cond["px_sp"] + cond["px_sc"] - cond["px_lp"] - cond["px_lc"]
    slip_entry = sum(max(0.05, SLIP_PCT * cond[k]) for k in ("px_sp", "px_sc", "px_lp", "px_lc"))
    credit_net = entry_credit - slip_entry
    width = max(cond["strike_sp"] - cond["strike_lp"], cond["strike_lc"] - cond["strike_sc"])
    lot_raw = day.loc[day["expiry"] == expiry, "lot_size"].dropna()
    lot = int(lot_raw.iloc[0]) if len(lot_raw) else 65
    max_loss_lot = (width - credit_net) * lot
    risk_unit = CAPITAL * R_PCT
    if max_loss_lot <= 0:
        return None
    lots = int(risk_unit // max_loss_lot)
    if lots == 0:
        if max_loss_lot <= 1.25 * risk_unit:
            lots = 1
        else:
            return None
    return {
        "entry_date": entry_date, "expiry": expiry, "dte": dte,
        "strike_lp": cond["strike_lp"], "strike_sp": cond["strike_sp"],
        "strike_sc": cond["strike_sc"], "strike_lc": cond["strike_lc"],
        "entry_credit": entry_credit, "slip_entry": slip_entry,
        "px_lp": cond["px_lp"], "px_sp": cond["px_sp"],
        "px_sc": cond["px_sc"], "px_lc": cond["px_lc"],
        "lot_size": lot, "lots": lots, "max_loss_per_lot": max_loss_lot,
    }


def close_entry(options: pd.DataFrame, trade: dict, dates: list[str], ch=None) -> dict | None:
    """Exit after HORIZON sessions at settlement prices; P&L after slippage and costs."""
    entry_date = trade["entry_date"]
    expiry = trade["expiry"]
    i = dates.index(entry_date)
    if i + HORIZON >= len(dates):
        return None
    exit_date = dates[i + HORIZON]
    if ch is None:
        ch = load_charges(on_date=exit_date)
    exit_day = options[(options["date"] == exit_date) & (options["symbol"] == SYMBOL)
                       & (options["expiry"] == expiry)]
    if exit_day.empty:
        return None
    epiv = _pivot(exit_day, expiry)
    for typ, names in (("PE", ["strike_lp", "strike_sp"]), ("CE", ["strike_sc", "strike_lc"])):
        if any(trade[n] not in epiv.index for n in names):
            return None
    exit_px = {
        "px_lp": float(epiv.loc[trade["strike_lp"], "PE"]),
        "px_sp": float(epiv.loc[trade["strike_sp"], "PE"]),
        "px_sc": float(epiv.loc[trade["strike_sc"], "CE"]),
        "px_lc": float(epiv.loc[trade["strike_lc"], "CE"]),
    }
    exit_debit = exit_px["px_sp"] + exit_px["px_sc"] - exit_px["px_lp"] - exit_px["px_lc"]
    slip_exit = sum(max(0.05, SLIP_PCT * exit_px[k]) for k in ("px_sp", "px_sc", "px_lp", "px_lc"))
    credit_net = trade["entry_credit"] - trade["slip_entry"]
    debit_net = exit_debit + slip_exit
    qty = int(trade["lot_size"]) * int(trade["lots"])
    costs = _costs(ch, qty, trade["px_sp"] + trade["px_sc"], trade["px_lp"] + trade["px_lc"],
                   exit_px["px_sp"] + exit_px["px_sc"], exit_px["px_lp"] + exit_px["px_lc"])
    pnl = (credit_net - debit_net) * qty - costs
    return {"exit_date": exit_date, "exit_debit": exit_debit, "costs": costs,
            "pnl": pnl, "r": pnl / (CAPITAL * R_PCT)}


def simulate_trade(options: pd.DataFrame, entry_date: str, dates: list[str], ch) -> dict | None:
    entry = select_entry(options, entry_date)
    if entry is None:
        return None
    closed = close_entry(options, entry, dates, ch)
    if closed is None:
        return None
    return {**entry, **closed}


def _summary(df: pd.DataFrame) -> dict:
    if df.empty:
        return {"n": 0}
    lo, hi = bootstrap_ci(df["pnl"])
    return {
        "n": int(len(df)), "win_rate": float((df["pnl"] > 0).mean()),
        "mean_pnl": float(df["pnl"].mean()), "total_pnl": float(df["pnl"].sum()),
        "mean_r": float(df["r"].mean()), "ci90_pnl": (lo, hi),
    }


def run(options: pd.DataFrame, indices: pd.DataFrame) -> tuple[pd.DataFrame, dict]:
    panel, _ = build_panel(options, indices)
    nifty = realised_variance_ohlc(indices, SYMBOL)[["date", "close"]].copy()
    nifty["ret20"] = nifty["close"] / nifty["close"].shift(20) - 1
    p = panel[panel["symbol"] == SYMBOL].merge(nifty[["date", "ret20"]], on="date", how="left").sort_values("date")
    p["year"] = p["date"].str[:4]
    p["signal"] = (p["vrp_z"] > 0) & (p["ret20"] >= 0)
    dates = sorted(options.loc[options["symbol"] == SYMBOL, "date"].unique())

    sh2_rows, base_rows = [], []
    last = -HORIZON
    for idx, row in enumerate(p.itertuples(index=False)):
        if row.signal and idx - last >= HORIZON:
            tr = simulate_trade(options, row.date, dates, None)
            if tr is not None:
                tr["signal"] = "SH2"
                sh2_rows.append(tr)
                last = idx
    for idx in range(0, len(p), HORIZON):
        tr = simulate_trade(options, p.iloc[idx]["date"], dates, None)
        if tr is not None:
            tr["signal"] = "ALL"
            base_rows.append(tr)
    trades = pd.DataFrame(sh2_rows + base_rows)
    if not trades.empty:
        trades["year"] = trades["entry_date"].str[:4]
    out = {}
    for name, sub in (("SH2", trades[trades.signal == "SH2"]) if not trades.empty else ("SH2", pd.DataFrame()),
                      ("ALL", trades[trades.signal == "ALL"]) if not trades.empty else ("ALL", pd.DataFrame())):
        out[name] = {"all": _summary(sub)}
        for yr in ("2025", "2026"):
            out[name][yr] = _summary(sub[sub["year"] == yr]) if not sub.empty else {"n": 0}
    return trades, out


def write_report(out: dict, path: Path) -> None:
    lines = ["# H-004: NIFTY SH2 structure validation (non-overlapping, costs, 1R)", "",
             "Generated by `python -m tools.research.sh2_structure` on the DAT-5 warehouse.", "",
             "Rule: vrp_z>0 & 20-day return ≥0; entry next EOD snapshot when non-overlapping (≥21 sessions); "
             "iron condor ±1σ/±1.25σ; 0.5% slippage per leg/side; statutory costs; R=₹10,000; exit after 21 sessions.", "",
             "| Set | Period | n | Win% | Mean ₹ | Total ₹ | Mean R | 90% CI mean ₹ |", "|---|---|---|---|---|---|---|---|"]
    for name in ("SH2", "ALL"):
        for period in ("all", "2025", "2026"):
            s = out[name][period]
            if not s.get("n"):
                lines.append(f"| {name} | {period} | 0 | - | - | - | - | - |")
                continue
            lo, hi = s["ci90_pnl"]
            lines.append(f"| {name} | {period} | {s['n']} | {s['win_rate']*100:.0f}% | {s['mean_pnl']:,.0f} | "
                         f"{s['total_pnl']:,.0f} | {s['mean_r']:+.2f} | [{lo:,.0f}, {hi:,.0f}] |")
    lines += ["", "Promotion requires the SH2 90% CI lower bound > 0 after costs in both 2025 and 2026 (not just pooled)."]
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--report", default="docs/research/2026-12-18-sh2-structure-test.md")
    parser.add_argument("--trades", default="data/eod_warehouse/derived/h004_sh2_trades.parquet")
    parser.add_argument("--start", default="2024-01-01")
    parser.add_argument("--end", default=None)
    args = parser.parse_args(argv)
    options = load_dataset("options", start=args.start, end=args.end)
    indices = load_dataset("indices", start=args.start, end=args.end)
    trades, out = run(options, indices)
    write_report(out, Path(args.report))
    Path(args.trades).parent.mkdir(parents=True, exist_ok=True)
    trades.to_parquet(args.trades, index=False)
    for name in ("SH2", "ALL"):
        print(name, {k: (v.get("n"), round(v.get("mean_pnl", 0)), v.get("mean_r")) for k, v in out[name].items()})
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
