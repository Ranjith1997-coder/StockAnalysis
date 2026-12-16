"""STR-0: forward shadow ledger for the frozen BANKNIFTY up-fade call spread.

Rule (frozen from docs/strategy-lab-findings-2026-12-14.md, no further tuning):
BANKNIFTY up >= 0.15 % at 09:45 -> sell call spread at 0.5x ATM straddle,
wing +0.25x straddle, target 65 % of credit, stop 1x credit, exit 14:00.

Every capture day, the frozen rule is run through the strategy lab's own
structure/simulation code and the resulting trades (if any) are appended to a
parquet ledger. Forward rows are the evidence for promotion; in-sample rows
only serve as a parity check against the lab run.
"""
from __future__ import annotations

import argparse
from datetime import date, datetime
from pathlib import Path

import pandas as pd

from tools.options_backtest.data_quality import CONTAMINATED_DAYS
from tools.options_backtest.loader import MissingCaptureError, load_day
from tools.strategy_lab.book import DayBook
from tools.strategy_lab.grid import Config, day_gate, run_day

SYMBOL = "BANKNIFTY"
FROZEN = Config(
    family="call_spread", short_f=0.5, wing_f=0.25, entry_label="09:45",
    target=0.65, stop_mult=1.0, trend="fade",
)
DEFAULT_OUT = Path("data/shadow/s_a.parquet")


def capture_dates(data_root: Path, symbol: str = SYMBOL) -> list[str]:
    root = Path(data_root) / "chain" / symbol
    if not root.exists():
        return []
    days = []
    for p in root.iterdir():
        try:
            date.fromisoformat(p.name)
        except ValueError:
            continue
        if p.is_dir():
            days.append(p.name)
    return sorted(days)


def run_frozen_day(data_root: Path, day: str, symbol: str = SYMBOL) -> list[dict]:
    if day in CONTAMINATED_DAYS:
        return []
    try:
        loaded = load_day(Path(data_root), day, symbol)
        book = DayBook.from_day(loaded)
    except MissingCaptureError:
        return []
    if day_gate(book):
        return []
    results, _skips = run_day(book, [FROZEN])
    rows = []
    for r in results:
        if r.status != "ok":
            continue
        row = dict(r.__dict__)
        for key in ("entry_ts", "exit_ts"):
            if isinstance(row.get(key), datetime):
                row[key] = row[key].isoformat()
        rows.append(row)
    return rows


def append_rows(path: Path, rows: list[dict]) -> int:
    """Append new trade rows; (date, symbol, exit_ts) is the dedupe key."""
    path = Path(path)
    incoming = pd.DataFrame(rows)
    existing = pd.read_parquet(path) if path.exists() else pd.DataFrame()
    if not existing.empty and not incoming.empty:
        keys = ["date", "symbol", "entry_label", "exit_ts"]
        merged = pd.concat([existing, incoming], ignore_index=True)
        merged = merged.drop_duplicates(subset=keys, keep="first")
    else:
        merged = incoming if not incoming.empty else existing
    if merged.empty:
        return 0
    path.parent.mkdir(parents=True, exist_ok=True)
    merged.to_parquet(path, index=False)
    added = len(merged) - len(existing) if not existing.empty else len(merged)
    return added


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-root", default="data/options_history")
    parser.add_argument("--dates", default="", help="comma-separated; default all")
    parser.add_argument("--out", default=str(DEFAULT_OUT))
    args = parser.parse_args(argv)
    data_root = Path(args.data_root)
    days = [d.strip() for d in args.dates.split(",") if d.strip()] or capture_dates(data_root)
    rows: list[dict] = []
    for day in days:
        rows.extend(run_frozen_day(data_root, day))
    added = append_rows(Path(args.out), rows)
    print(f"[shadow] S-A {days and days[0]}..{days and days[-1]}: {len(rows)} trade(s), "
          f"{added} new -> {args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
