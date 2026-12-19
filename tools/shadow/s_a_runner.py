"""STR-0: forward shadow ledger for the frozen BANKNIFTY up-fade call spread.

Rule (frozen from docs/strategy-lab-findings-2026-12-14.md, no further tuning):
BANKNIFTY up >= 0.15 % at 09:45 -> sell call spread at 0.5x ATM straddle,
wing +0.25x straddle, target 65 % of credit, stop 1x credit, exit 14:00.

Every capture day, the frozen rule is run through the strategy lab's own
structure/simulation code and the resulting trades (if any) are appended to a
parquet ledger. Session-integrity checks quarantine incomplete captures into a
separate health ledger; shadow trade rows carry L1 quote/I15 telemetry.
"""
from __future__ import annotations

import argparse
import math
from datetime import date, datetime
from pathlib import Path

import pandas as pd

from lib.atomic_write import atomic_write_parquet
from lib.fno.option_math import bid_ask_spread_pct, is_liquid_quote
from tools.options_backtest.data_quality import CONTAMINATED_DAYS
from tools.options_backtest.loader import MissingCaptureError, load_day
from tools.shadow.session_health import check_session
from tools.strategy_lab.book import DayBook
from tools.strategy_lab.grid import Config, day_gate, run_day

SYMBOL = "BANKNIFTY"
FROZEN = Config(
    family="call_spread", short_f=0.5, wing_f=0.25, entry_label="09:45",
    target=0.65, stop_mult=1.0, trend="fade",
)
DEFAULT_OUT = Path("data/shadow/s_a.parquet")
DEFAULT_HEALTH_OUT = Path("data/shadow/s_a_session_health.parquet")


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


def _seconds(value) -> float:
    t = value.time() if hasattr(value, "time") else value
    return t.hour * 3600 + t.minute * 60 + t.second + t.microsecond / 1_000_000.0


def _nearest_index(times: list, target) -> int | None:
    if target is None:
        return None
    target_s = _seconds(target)
    best = None
    best_diff = None
    for i, ts in enumerate(times):
        diff = abs(_seconds(ts) - target_s)
        if best_diff is None or diff < best_diff:
            best, best_diff = i, diff
    if best is None or best_diff is None or best_diff > 60.0:
        return None
    return best


def _leg_telemetry(book: DayBook, idx: int | None, strike, prefix: str) -> dict:
    out = {
        f"{prefix}_bid": None, f"{prefix}_ask": None, f"{prefix}_oi": None,
        f"{prefix}_spread_pct": None, f"{prefix}_liquid": False,
    }
    if idx is None or strike is None:
        return out
    quote = book.quote(idx, float(strike), "CE")
    if quote is None:
        return out
    spread = bid_ask_spread_pct(quote.bid, quote.ask)
    spread_val = round(spread, 5) if math.isfinite(spread) else None
    oi_val = float(quote.oi or 0.0)
    out.update({
        f"{prefix}_bid": float(quote.bid or 0.0),
        f"{prefix}_ask": float(quote.ask or 0.0),
        f"{prefix}_oi": oi_val,
        f"{prefix}_spread_pct": spread_val,
        f"{prefix}_liquid": is_liquid_quote(quote.bid, quote.ask, oi_val,
                                            max_spread_pct=0.03, min_oi=0.0),
    })
    return out


def quote_telemetry(book: DayBook, idx: int | None, short_strike, wing_strike) -> dict:
    short = _leg_telemetry(book, idx, short_strike, "leg_short")
    wing = _leg_telemetry(book, idx, wing_strike, "leg_wing")
    return {**short, **wing, "i15_pass": bool(short["leg_short_liquid"] and wing["leg_wing_liquid"])}


def enrich_trade_row(book: DayBook, row: dict) -> dict:
    entry_idx = _nearest_index(book.times, row.get("entry_ts"))
    exit_idx = _nearest_index(book.times, row.get("exit_ts"))
    short_strike = row.get("short_call")
    wing_strike = row.get("long_call")
    entry = quote_telemetry(book, entry_idx, short_strike, wing_strike)
    exit_ = quote_telemetry(book, exit_idx, short_strike, wing_strike)
    out = dict(row)
    for key, value in entry.items():
        out[f"entry_{key}"] = value
    for key, value in exit_.items():
        out[f"exit_{key}"] = value
    return out


def _health_record(date_str: str, symbol: str, status: str, reasons: str,
                   snapshot_count=None, max_gap_s=None, entry_ok=None,
                   exit_ok=None) -> dict:
    return {
        "date": date_str, "symbol": symbol, "status": status,
        "reasons": reasons, "snapshot_count": snapshot_count,
        "max_gap_s": max_gap_s, "entry_quote_ok": entry_ok,
        "exit_quote_ok": exit_ok,
    }


def evaluate_frozen_day(data_root: Path, day: str, symbol: str = SYMBOL) -> tuple[list[dict], dict]:
    if day in CONTAMINATED_DAYS:
        return [], _health_record(day, symbol, "SKIPPED", "contaminated_day")
    try:
        loaded = load_day(Path(data_root), day, symbol)
    except MissingCaptureError:
        return [], _health_record(day, symbol, "SKIPPED", "missing_capture")
    health = check_session(loaded)
    record = health.record(day, symbol)
    if not health.ok:
        return [], record
    book = DayBook.from_day(loaded)
    gate = day_gate(book)
    if gate:
        record = _health_record(day, symbol, "SKIPPED", f"day_gate:{gate}",
                                snapshot_count=record["snapshot_count"],
                                max_gap_s=record["max_gap_s"],
                                entry_ok=record["entry_quote_ok"],
                                exit_ok=record["exit_quote_ok"])
        return [], record
    results, _skips = run_day(book, [FROZEN])
    rows = []
    for r in results:
        if r.status != "ok":
            continue
        row = enrich_trade_row(book, dict(r.__dict__))
        for key in ("entry_ts", "exit_ts"):
            if isinstance(row.get(key), datetime):
                row[key] = row[key].isoformat()
        rows.append(row)
    return rows, record


def run_frozen_day(data_root: Path, day: str, symbol: str = SYMBOL) -> list[dict]:
    rows, _health = evaluate_frozen_day(data_root, day, symbol)
    return rows


def append_rows(path: Path, rows: list[dict]) -> int:
    """Append new trade rows; (date, symbol, entry_label, exit_ts) is the dedupe key."""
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
    atomic_write_parquet(merged, path)
    added = len(merged) - len(existing) if not existing.empty else len(merged)
    return added


def append_health_rows(path: Path, rows: list[dict]) -> int:
    if not rows:
        return 0
    path = Path(path)
    incoming = pd.DataFrame(rows)
    existing = pd.read_parquet(path) if path.exists() else pd.DataFrame()
    merged = pd.concat([existing, incoming], ignore_index=True) if not existing.empty else incoming
    merged = merged.drop_duplicates(subset=["date", "symbol"], keep="last")
    merged = merged.sort_values(["date", "symbol"]).reset_index(drop=True)
    atomic_write_parquet(merged, path)
    return len(merged) - len(existing) if not existing.empty else len(merged)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-root", default="data/options_history")
    parser.add_argument("--dates", default="", help="comma-separated; default all")
    parser.add_argument("--out", default=str(DEFAULT_OUT))
    parser.add_argument("--health-out", default=str(DEFAULT_HEALTH_OUT))
    args = parser.parse_args(argv)
    data_root = Path(args.data_root)
    days = [d.strip() for d in args.dates.split(",") if d.strip()] or capture_dates(data_root)
    rows: list[dict] = []
    health_rows: list[dict] = []
    for day in days:
        day_rows, health = evaluate_frozen_day(data_root, day)
        rows.extend(day_rows)
        health_rows.append(health)
    added = append_rows(Path(args.out), rows)
    append_health_rows(Path(args.health_out), health_rows)
    skipped = sum(1 for h in health_rows if h.get("status") == "SKIPPED")
    print(f"[shadow] S-A {days and days[0]}..{days and days[-1]}: {len(rows)} trade(s), "
          f"{added} new, {skipped} skipped day(s) -> {args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
