"""Derive point-in-time lot_size for legacy (2019-2023) NSE bhavcopy rows.

Legacy files have no lot_size; CONTRACTS (volume) is in lots and OPEN_INT (oi)
is in underlying units = lots x lot_size. Resolve per (date, symbol, expiry):
GCD of non-zero OI restricted to valid board lots, cross-checked with FUTIDX
turnover / close if available, else the NIFTY board-lot era rule.
"""
from __future__ import annotations

import argparse
from math import gcd

import numpy as np
import pandas as pd

from tools.eod_warehouse.store import DEFAULT_ROOT, write_dataset

VALID_LOTS = {
    "NIFTY": {75, 50, 25, 65},
    "BANKNIFTY": {15, 20, 25, 30, 35},
    "FINNIFTY": {25, 40, 65},
    "MIDCPNIFTY": {50, 75, 120, 140},
    "NIFTYNXT50": {10, 25},
}
NIFTY_ERAS = [("2019-01-01", "2021-07-29", 75), ("2021-07-30", "2024-04-30", 50),
              ("2024-05-01", "2024-10-31", 25), ("2024-11-01", "2025-12-31", 75),
              ("2026-01-01", "2099-12-31", 65)]


def _era_lot(symbol: str, day: str) -> int | None:
    if symbol != "NIFTY":
        return None
    for start, end, lot in NIFTY_ERAS:
        if start <= day <= end:
            return lot
    return None


def resolve_lot_size(symbol: str, oi_values, fut_est: float | None = None,
                     day: str | None = None) -> int | None:
    valid = VALID_LOTS.get(symbol, set())
    oi = [int(v) for v in oi_values if pd.notna(v) and int(v) > 0]
    g = 0
    for v in oi:
        g = gcd(g, v)
    if len(oi) >= 10 and g in valid:
        return g
    if g > 0 and valid and fut_est and fut_est > 0:
        divisors = [d for d in valid if g % d == 0]
        if divisors:
            return min(divisors, key=lambda d: abs(d - fut_est))
    if day:
        era = _era_lot(symbol, day[:10])
        if era:
            return era
    if g in valid:
        return g
    return None


def normalize_legacy_file(df: pd.DataFrame) -> tuple[pd.DataFrame, int]:
    if "lot_size" not in df.columns:
        df["lot_size"] = np.nan
    legacy_mask = df["lot_size"].isna()
    if not legacy_mask.any():
        return df, 0
    day = str(df["date"].iloc[0])[:10]
    out = df.copy()
    filled = 0
    for (sym, expiry), idx in out[legacy_mask].groupby(["symbol", "expiry"]).groups.items():
        fut = out[(out["instrument"] == "FUT") & (out["symbol"] == sym) & (out["expiry"] == expiry)]
        est = None
        if not fut.empty:
            vals = fut["turnover"] / (fut["volume"].replace(0, np.nan) * fut["close"].replace(0, np.nan))
            vals = vals.replace([np.inf, -np.inf], np.nan).dropna()
            if not vals.empty:
                est = float(vals.median())
        lot = resolve_lot_size(sym, out.loc[idx, "oi"].tolist(), est, day)
        if lot:
            out.loc[idx, "lot_size"] = float(lot)
            filled += len(idx)
    return out, filled


def normalize_all(root=None, before: str = "2024-01-01") -> dict:
    from pathlib import Path
    folder = Path(root) / "options" if root else DEFAULT_ROOT / "options"
    files = sorted(f for f in folder.glob("*.parquet") if f.stem < before)
    files_changed, rows_filled = 0, 0
    for f in files:
        df = pd.read_parquet(f)
        if "lot_size" not in df.columns or df["lot_size"].notna().all():
            continue
        out, n = normalize_legacy_file(df)
        if n:
            write_dataset("options", f.stem, out, root)
            files_changed += 1
            rows_filled += n
    return {"files": len(files), "changed": files_changed, "rows_filled": rows_filled}


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", default=None)
    args = parser.parse_args(argv)
    print(normalize_all(args.root))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
