"""Persist per-date market/day info for the dashboard Day Info tab.

Written at EOD after the post-market pipeline (FII/DII flows, participant OI,
sector performance, index returns) plus options-at-close internals from the
capture context. Stored as ``data/daily_info/{YYYY-MM-DD}.json``.
"""
from __future__ import annotations

import json
import math
import os
import re
from datetime import date, datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import pandas as pd

import common.constants as constant
from lib.logging_util import get_logger

logger = get_logger("daily-info")
IST = ZoneInfo("Asia/Kolkata")


def default_data_dir() -> Path:
    env = os.environ.get("DATA_DIR")
    if env:
        return Path(env)
    return Path(__file__).resolve().parents[1] / "data"


def daily_dir(data_dir: str | Path | None = None) -> Path:
    return Path(data_dir) / "daily_info" if data_dir else default_data_dir() / "daily_info"


def _clean(value: Any) -> Any:
    """JSON-safe conversion: NaN/inf -> None, numpy/date types -> primitives."""
    if value is None:
        return None
    if isinstance(value, float):
        return None if (math.isnan(value) or math.isinf(value)) else value
    if isinstance(value, bool):
        return value
    if isinstance(value, int):
        return value
    if hasattr(value, "item"):
        try:
            return _clean(value.item())
        except (ValueError, TypeError):
            return str(value)
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    if isinstance(value, dict):
        return {str(k): _clean(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_clean(v) for v in value]
    return value


def _num(row: dict, key: str) -> float | None:
    value = row.get(key)
    if value is None:
        return None
    try:
        num = float(value)
    except (TypeError, ValueError):
        return None
    return None if math.isnan(num) or math.isinf(num) else num


def _options_at_close(data_dir: Path, date_str: str) -> dict:
    out: dict = {}
    for symbol in constant.LIVE_OPTIONS_INDICES:
        folder = Path(data_dir) / "options_history" / "context" / symbol / date_str
        files = sorted(folder.glob("*.parquet")) if folder.exists() else []
        if not files:
            continue
        try:
            frame = pd.read_parquet(files[-1])
        except Exception as exc:
            logger.debug("[daily-info] context unreadable %s: %s", files[-1], exc)
            continue
        if frame.empty:
            continue
        row = frame.iloc[-1].to_dict()
        iv = _num(row, "atm_iv_near")
        iv_pct = round(iv * 100.0, 2) if (iv is not None and iv <= 1.0) else (round(iv, 2) if iv is not None else None)
        out[symbol] = {
            "spot": _num(row, "spot"), "future": _num(row, "future_price"),
            "expiry": str(row.get("expiry") or ""), "dte": _num(row, "dte"),
            "atm_strike": _num(row, "atm_strike"), "atm_straddle": _num(row, "atm_straddle"),
            "atm_iv": iv_pct, "live_pcr": _num(row, "live_pcr"),
            "max_pain": _num(row, "max_pain_strike"),
        }
    return out


def save_daily_info(outputs, date_str: str | None = None,
                    data_dir: str | Path | None = None,
                    extra_sections: dict | None = None) -> dict:
    """Persist the day's post-market outputs + options internals; returns the document."""
    date_str = date_str or datetime.now(IST).date().isoformat()
    base = Path(data_dir) if data_dir else default_data_dir()
    sections: dict = {}
    sources: list[dict] = []
    for item in outputs or []:
        source = str(item.get("source") or "unknown")
        analysis = item.get("analysis") or {}
        sections[source] = _clean(analysis)
        sources.append({"name": source, "rows": item.get("rows"), "ok": bool(analysis)})
    for name, section in (extra_sections or {}).items():
        if not name:
            continue
        sections[str(name)] = _clean(section)
    options = _clean(_options_at_close(base, date_str))
    indices = [
        {"symbol": sym, **{k: vals.get(k) for k in ("spot", "future", "expiry", "dte", "live_pcr", "atm_iv")}}
        for sym, vals in options.items()
    ]
    doc = {
        "date": date_str,
        "generated_at": datetime.now(IST).isoformat(timespec="seconds"),
        "market": {"indices": indices},
        "sections": sections,
        "sources": sources,
        "options_internals": options,
    }
    folder = daily_dir(base)
    folder.mkdir(parents=True, exist_ok=True)
    tmp = folder / f"{date_str}.json.tmp"
    tmp.write_text(json.dumps(doc, indent=1, default=str), encoding="utf-8")
    tmp.replace(folder / f"{date_str}.json")
    return doc


def load_daily_info(data_dir: str | Path | None, date_str: str) -> dict | None:
    path = daily_dir(data_dir) / f"{date_str}.json"
    if not path.exists():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        logger.warning("[daily-info] unreadable %s: %s", path, exc)
        return None
    return data if isinstance(data, dict) else None


def list_daily_dates(data_dir: str | Path | None = None) -> list[str]:
    folder = daily_dir(data_dir)
    if not folder.exists():
        return []
    days = [p.stem for p in folder.glob("*.json")
            if re.fullmatch(r"\d{4}-\d{2}-\d{2}", p.stem)]
    return sorted(days, reverse=True)
