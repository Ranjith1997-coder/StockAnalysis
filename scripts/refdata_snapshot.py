"""Daily point-in-time reference-data snapshot (DAT-1).

Saves the exchange instruments dump's F&O rows (options and futures) to
``data/refdata/instruments/{YYYY-MM-DD}.parquet`` with a small meta sidecar.
Lot size, tick size and expiry are then reproducible as of any date: replay and
backtests never depend on moving constants (2026-12-18: live lots were NIFTY 65,
BANKNIFTY 30, SENSEX 20/25 while the fallback constants said 75/35/20).

    python -m scripts.refdata_snapshot
    python -m scripts.refdata_snapshot --date 2026-12-18 --out-root data/refdata/instruments
"""
from __future__ import annotations

import argparse
import json
from datetime import date, datetime
from pathlib import Path
from typing import Iterable
from zoneinfo import ZoneInfo

import pandas as pd

from lib.logging_util import get_logger

logger = get_logger("refdata.snapshot")

REPO = Path(__file__).resolve().parents[1]
DEFAULT_OUT_ROOT = REPO / "data" / "refdata" / "instruments"
SEGMENTS = ("NFO-OPT", "BFO-OPT", "NFO-FUT", "BFO-FUT")
COLUMNS = (
    "instrument_token", "tradingsymbol", "name", "expiry", "strike",
    "instrument_type", "lot_size", "tick_size", "segment", "exchange",
)


def build_snapshot(rows: Iterable[dict], date_str: str, out_root: str | Path,
                   fetched_at: str | None = None) -> tuple[Path, dict]:
    """Filter F&O rows, write the parquet snapshot and the meta sidecar."""
    df = pd.DataFrame(list(rows))
    if df.empty or "segment" not in df.columns:
        raise ValueError("instrument dump is empty or missing the segment column")
    df = df[df["segment"].isin(SEGMENTS)].copy()
    keep = [c for c in COLUMNS if c in df.columns]
    sort_cols = [c for c in ("name", "expiry", "strike", "instrument_type") if c in df.columns]
    df = df[keep].sort_values(sort_cols).reset_index(drop=True)

    out_root = Path(out_root)
    out_root.mkdir(parents=True, exist_ok=True)
    path = out_root / f"{date_str}.parquet"
    df.to_parquet(path, index=False)

    meta = {
        "date": date_str,
        "fetched_at": fetched_at or datetime.now(ZoneInfo("Asia/Kolkata")).isoformat(timespec="seconds"),
        "rows": int(len(df)),
        "symbols": sorted({str(s) for s in df["name"].dropna().unique()}) if "name" in df else [],
        "segments": sorted({str(s) for s in df["segment"].unique()}),
        "source": "KiteConnect.instruments() public dump",
    }
    (out_root / f"{date_str}.meta.json").write_text(json.dumps(meta, indent=1), encoding="utf-8")
    return path, meta


def fetch_fo_rows() -> list[dict]:
    import common.constants as constant
    from lib.zerodha.zerodha_connect import KiteConnect

    return KiteConnect(constant.DUMMY_API_KEY_ZERODHA).instruments()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out-root", default=str(DEFAULT_OUT_ROOT))
    parser.add_argument("--date", default=date.today().isoformat())
    args = parser.parse_args(argv)
    rows = fetch_fo_rows()
    path, meta = build_snapshot(rows, args.date, args.out_root)
    logger.info("[refdata] %s: %d F&O rows -> %s", args.date, meta["rows"], path)
    print(f"[refdata] {args.date}: {meta['rows']} rows -> {path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
