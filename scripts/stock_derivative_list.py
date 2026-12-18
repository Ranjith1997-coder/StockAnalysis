"""Refresh data/final_derivatives_list.json from the live exchange instrument dump.

The universe of stocks with options support is derived directly from the
Zerodha instruments dump (the same public source market-data and DAT-1 use):

* stock underlyings = names that currently have NFO/BFO option contracts AND
  an NSE equity token (so indices and non-option F&O names are excluded)
* tokens come from the NSE equity segment (never the NSE serial number)
* all other lists (IndexList, CommodityList, GlobalIndicesList, MacroList) are
  preserved; index tokens are refreshed from the INDICES segment
* the file path is resolved from the repo root (data/final_derivatives_list.json),
  not the current directory, and the write is atomic

Fixed 2026-12-18: the previous version read/wrote ./final_derivatives_list.json
in the cwd (so `make update-derivatives` could not refresh the file the
services read) and did not verify that a stock still has option contracts.

    python scripts/stock_derivative_list.py
    python -m scripts.stock_derivative_list --list-path data/final_derivatives_list.json
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from lib.logging_util import get_logger  # noqa: E402

logger = get_logger("stock_derivative_list")

DEFAULT_LIST_PATH = REPO_ROOT / "data" / "final_derivatives_list.json"
DUMMY_API_KEY_ZERODHA = "dummy_api_key"
OPTION_SEGMENTS = ("NFO-OPT", "BFO-OPT")
INDEX_ZERODHA_SYMBOL_MAP = {
    "NIFTY": "NIFTY 50",
    "BANKNIFTY": "NIFTY BANK",
    "FINNIFTY": "NIFTY FIN SERVICE",
    "SENSEX": "SENSEX",
    "NIFTYNXT50": "NIFTY NEXT 50",
    "INDIA_VIX": "INDIA VIX",
}


def build_stock_list(instruments: list[dict], previous_symbols=None) -> tuple[list[dict], dict]:
    """Return (UnderlyingList entries, report) from the live instruments dump."""
    equities: dict[str, dict] = {}
    for item in instruments or []:
        if str(item.get("segment", "")).upper() != "NSE":
            continue
        sym = str(item.get("tradingsymbol", "")).strip().upper()
        if sym and item.get("instrument_token") is not None:
            equities[sym] = item

    option_underlyings: set[str] = set()
    for item in instruments or []:
        if str(item.get("segment", "")).upper() in OPTION_SEGMENTS:
            name = str(item.get("name", "")).strip().upper()
            if name:
                option_underlyings.add(name)

    entries: list[dict] = []
    skipped_no_equity: list[str] = []
    for sym in sorted(option_underlyings):
        equity = equities.get(sym)
        if equity is None:
            skipped_no_equity.append(sym)      # indices / BSE-only names
            continue
        entries.append({
            "tradingsymbol": sym,
            "name": str(equity.get("name") or sym),
            "instrument_token": int(equity["instrument_token"]),
        })

    previous = set(previous_symbols or ())
    current = {e["tradingsymbol"] for e in entries}
    report = {
        "count": len(entries),
        "added": sorted(current - previous),
        "removed": sorted(previous - current),
        "skipped_no_equity": skipped_no_equity,
    }
    return entries, report


def update_index_tokens(index_list: list[dict], instruments: list[dict]) -> list[str]:
    """Refresh IndexList tokens from the Zerodha INDICES segment; returns messages."""
    messages: list[str] = []
    index_tokens = {
        str(item.get("tradingsymbol", "")).strip(): item.get("instrument_token")
        for item in instruments or []
        if str(item.get("segment", "")).upper() == "INDICES"
    }
    for item in index_list or []:
        zerodha_symbol = INDEX_ZERODHA_SYMBOL_MAP.get(item.get("tradingsymbol"))
        token = index_tokens.get(zerodha_symbol) if zerodha_symbol else None
        if token is None:
            messages.append(
                f"WARNING: No Zerodha token found for {item.get('tradingsymbol')} "
                f"(looked up: {zerodha_symbol})"
            )
            continue
        item["instrument_token"] = int(token)
    return messages


def refresh(list_path: str | Path = DEFAULT_LIST_PATH, fetch_instruments=None) -> dict:
    """Rebuild UnderlyingList (and index tokens) in place; atomic write."""
    path = Path(list_path)
    if fetch_instruments is None:
        from lib.zerodha.zerodha_connect import KiteConnect

        def fetch_instruments():
            return KiteConnect(DUMMY_API_KEY_ZERODHA).instruments()

    existing = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {"data": {}}
    data = existing.setdefault("data", {})
    previous = [e.get("tradingsymbol") for e in data.get("UnderlyingList", [])]

    instruments = fetch_instruments()
    if not instruments:
        raise ValueError("Zerodha instruments dump is empty; refusing to overwrite the list")
    stocks, report = build_stock_list(instruments, previous)
    if not stocks:
        raise ValueError("no option-supported stock underlyings resolved; refusing to overwrite")

    data["UnderlyingList"] = stocks
    report["index_messages"] = update_index_tokens(data.get("IndexList", []), instruments)

    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(existing, indent=4), encoding="utf-8")
    tmp.replace(path)
    report["path"] = str(path)
    return report


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--list-path", default=str(DEFAULT_LIST_PATH))
    args = parser.parse_args(argv)
    try:
        report = refresh(args.list_path)
    except Exception as exc:
        logger.error("[derivatives-list] refresh failed, file unchanged: %s", exc)
        print(f"[derivatives-list] FAILED: {exc}", file=sys.stderr)
        return 1
    print(json.dumps(report, indent=1))
    logger.info(
        "[derivatives-list] %d stocks (added %d, removed %d) -> %s",
        report["count"], len(report["added"]), len(report["removed"]), report["path"],
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
