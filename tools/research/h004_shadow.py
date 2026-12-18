"""Forward EOD shadow ledger for the frozen H-004 (NIFTY SH2 iron condor) rule.

Only entries strictly after the H-004 study panel (default 2026-11-18) count
as forward evidence. Non-overlapping (>=21 sessions), same structure as
sh2_structure.select_entry/close_entry, exits simulated from EOD settles 21
sessions later. Ledger: data/shadow/h004_sh2.parquet.
"""
from __future__ import annotations

import argparse
from pathlib import Path

import numpy as np
import pandas as pd

from lib.fno.charges import load_charges
from tools.eod_warehouse.store import load_dataset
from tools.research.sh2_structure import (
    HORIZON,
    SYMBOL,
    close_entry,
    select_entry,
)
from tools.research.eod_iv import build_iv_history
from tools.research.vol_forecast import har_log_panel, realised_variance_ohlc
from tools.research.vrp_study import _zscore_trailing

DEFAULT_OUT = Path("data/shadow/h004_sh2.parquet")
LEDGER_COLUMNS = [
    "entry_date", "expiry", "dte", "strike_lp", "strike_sp", "strike_sc", "strike_lc",
    "entry_credit", "slip_entry", "px_lp", "px_sp", "px_sc", "px_lc", "lot_size",
    "lots", "max_loss_per_lot", "status", "signal", "exit_date", "exit_debit",
    "costs", "pnl", "r",
]


def select_forward_dates(signal_dates, all_dates, existing_dates, after: str,
                         horizon: int = HORIZON) -> list[str]:
    """Signal dates after the watermark that respect the non-overlap spacing."""
    idx = {d: i for i, d in enumerate(all_dates)}
    existing = [d for d in existing_dates if d in idx]
    last_idx = max((idx[d] for d in existing), default=-horizon)
    chosen = []
    for d in sorted(signal_dates):
        if d <= after or d not in idx or d in existing:
            continue
        if idx[d] - last_idx >= horizon:
            chosen.append(d)
            last_idx = idx[d]
    return chosen


def run(options: pd.DataFrame, indices: pd.DataFrame, out_path: Path,
        after: str = "2026-11-18") -> dict:
    ch = load_charges()
    out_path = Path(out_path)
    if out_path.exists():
        ledger = pd.read_parquet(out_path)
    else:
        ledger = pd.DataFrame(columns=LEDGER_COLUMNS)
    # Live-style signal frame: forecast + IV at t only (no forward target needed),
    # so the latest EOD dates (not yet 21 sessions matured) still produce signals.
    iv = build_iv_history(options, symbols=(SYMBOL,)).set_index("date")
    har = har_log_panel(indices, SYMBOL, HORIZON, iv_by_date=iv["cm30_iv"]).set_index("date")
    p = iv.join(har[["forecast_harx_h21"]], how="inner").reset_index()
    p["fc_vol"] = np.sqrt(p["forecast_harx_h21"].clip(lower=0))
    p["vrp"] = p["cm30_iv"] - p["fc_vol"]
    p["vrp_z"] = _zscore_trailing(p["vrp"])
    nifty = realised_variance_ohlc(indices, SYMBOL)[["date", "close"]].copy()
    nifty["ret20"] = nifty["close"] / nifty["close"].shift(20) - 1
    p = p.merge(nifty[["date", "ret20"]], on="date", how="left")
    p["signal"] = (p["vrp_z"] > 0) & (p["ret20"] >= 0)
    dates = sorted(options.loc[options["symbol"] == SYMBOL, "date"].unique())
    existing = ledger["entry_date"].tolist() if not ledger.empty else []
    candidates = select_forward_dates(p.loc[p["signal"], "date"].tolist(), dates, existing, after)
    new_rows = []
    for d in candidates:
        entry = select_entry(options, d)
        if entry is not None:
            new_rows.append({**entry, "status": "OPEN", "signal": "SH2"})
    if new_rows:
        ledger = pd.concat([ledger, pd.DataFrame(new_rows)], ignore_index=True)
    closed_now = 0
    for idx_row in ledger.index[ledger["status"] == "OPEN"]:
        trade = ledger.loc[idx_row].to_dict()
        res = close_entry(options, trade, dates, ch)
        if res is not None:
            ledger.loc[idx_row, ["status", "exit_date", "exit_debit", "costs", "pnl", "r"]] = [
                "CLOSED", res["exit_date"], res["exit_debit"], res["costs"], res["pnl"], res["r"],
            ]
            closed_now += 1
    if not ledger.empty:
        ledger = ledger.drop_duplicates(subset=["entry_date"], keep="first")
        for c in LEDGER_COLUMNS:
            if c not in ledger.columns:
                ledger[c] = np.nan
        ledger = ledger[LEDGER_COLUMNS].sort_values("entry_date").reset_index(drop=True)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = out_path.with_suffix(".parquet.tmp")
    ledger.to_parquet(tmp, index=False)
    tmp.replace(out_path)
    summary = {
        "rows": int(len(ledger)),
        "new_entries": len(new_rows),
        "closed": closed_now,
        "open": int((ledger["status"] == "OPEN").sum()) if not ledger.empty else 0,
        "closed_total": int((ledger["status"] == "CLOSED").sum()) if not ledger.empty else 0,
    }
    closed = ledger[ledger["status"] == "CLOSED"] if not ledger.empty else pd.DataFrame()
    if not closed.empty:
        summary["mean_pnl"] = round(float(closed["pnl"].mean()), 1)
        summary["mean_r"] = round(float(closed["r"].mean()), 3)
    return summary


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", default=str(DEFAULT_OUT))
    parser.add_argument("--after", default="2026-11-18",
                        help="only signal dates strictly after this count count as forward evidence")
    parser.add_argument("--start", default="2024-01-01")
    parser.add_argument("--end", default=None)
    args = parser.parse_args(argv)
    summary = run(load_dataset("options", start=args.start, end=args.end),
                  load_dataset("indices", start=args.start, end=args.end), Path(args.out), args.after)
    print(f"[h004-shadow] {summary}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
