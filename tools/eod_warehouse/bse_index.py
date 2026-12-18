"""SENSEX daily OHLC (BSE IndexArchDaily API is 403; Yahoo ^BSESN verified) merged
into the indices store alongside the NSE indices, one parquet per day."""
from __future__ import annotations

import argparse

import numpy as np
import pandas as pd

from tools.eod_warehouse.store import day_path, write_dataset


def normalise_yf_ohlc(raw: pd.DataFrame, symbol: str = "SENSEX") -> pd.DataFrame:
    """Flatten yfinance columns (possibly MultiIndex) into index-store rows."""
    if raw is None or raw.empty:
        return pd.DataFrame()
    df = raw.copy()
    if isinstance(df.columns, pd.MultiIndex):
        df.columns = [str(c[0]) for c in df.columns]
    df = df.rename(columns={"Open": "open", "High": "high", "Low": "low",
                            "Close": "close", "Adj Close": "adj_close"})
    for col in ("open", "high", "low", "close"):
        df[col] = pd.to_numeric(df[col], errors="coerce")
    df = df.dropna(subset=["open", "high", "low", "close"])
    if df.empty:
        return pd.DataFrame()
    out = pd.DataFrame({
        "date": pd.to_datetime(df.index).strftime("%Y-%m-%d"),
        "symbol": symbol,
        "index_name": symbol,
        "open": df["open"].to_numpy(),
        "high": df["high"].to_numpy(),
        "low": df["low"].to_numpy(),
        "close": df["close"].to_numpy(),
    })
    out = out.sort_values("date").reset_index(drop=True)
    out["points_change"] = out["close"].diff()
    out["change_pct"] = out["close"].pct_change() * 100.0
    out["pe"] = np.nan
    out["pb"] = np.nan
    out["div_yield"] = np.nan
    return out[["date", "symbol", "index_name", "open", "high", "low", "close",
                "points_change", "change_pct", "pe", "pb", "div_yield"]]


def upsert_index_rows(rows: pd.DataFrame, root=None, symbol: str = "SENSEX") -> int:
    """Merge rows into the per-day indices files (replace same symbol/date)."""
    written = 0
    for day, day_df in rows.groupby("date"):
        path = day_path("indices", day, root)
        if path.exists():
            existing = pd.read_parquet(path)
            existing = existing[existing["symbol"] != symbol]
            # align optional columns
            for c in day_df.columns:
                if c not in existing.columns:
                    existing[c] = np.nan
            merged = pd.concat([existing, day_df[existing.columns.intersection(day_df.columns)]],
                               ignore_index=True)
        else:
            merged = day_df
        write_dataset("indices", day, merged.sort_values(["date", "symbol"]).reset_index(drop=True), root)
        written += 1
    return written


def fetch_sensex_ohlc(start: str, end: str) -> pd.DataFrame:
    import yfinance as yf

    raw = yf.download("^BSESN", start=start, end=end, progress=False, auto_adjust=False,
                      interval="1d")
    return normalise_yf_ohlc(raw, "SENSEX")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--start", default="2024-07-01")
    parser.add_argument("--end", default="2026-12-20")
    parser.add_argument("--root", default=None)
    args = parser.parse_args(argv)
    rows = fetch_sensex_ohlc(args.start, args.end)
    if rows.empty:
        print("[sensex] no rows fetched")
        return 1
    n = upsert_index_rows(rows, args.root)
    print(f"[sensex] {len(rows)} OHLC rows ({rows['date'].min()}..{rows['date'].max()}) merged into {n} index days")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
