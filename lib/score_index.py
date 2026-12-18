"""Compact daily score index derived from analysis_history parquet files.

Used by the UI grouped-alerts view so it never has to read thousands of
per-symbol parquet files on every request. Updated incrementally by
ResultRecorder.flush() and rebuildable with scripts/score_index.py.
"""
from __future__ import annotations

import json
import os
import threading
from datetime import datetime
from pathlib import Path

import pandas as pd

from lib.logging_util import get_logger

logger = get_logger("score-index")

INDEX_DIRNAME = "_scores"
_LOCK = threading.RLock()
_CACHE: dict[str, tuple[float, dict[str, list[dict]]]] = {}
_DATE_LOCKS: dict[str, threading.Lock] = {}


def _date_lock(date_str: str) -> threading.Lock:
    with _LOCK:
        lock = _DATE_LOCKS.get(date_str)
        if lock is None:
            lock = threading.Lock()
            _DATE_LOCKS[date_str] = lock
        return lock


def index_path(history_root: str | Path, date_str: str) -> Path:
    return Path(history_root) / INDEX_DIRNAME / f"{date_str}.json"


def _parse_point(ts: str, score_result_json: str | None) -> dict | None:
    try:
        sr = json.loads(score_result_json or "{}")
    except (TypeError, ValueError):
        return None
    if not isinstance(sr, dict) or sr.get("total_score") is None:
        return None
    try:
        score = float(sr["total_score"])
    except (TypeError, ValueError):
        return None
    shadow = sr.get("shadow") if isinstance(sr.get("shadow"), dict) else None
    return {
        "ts": ts,
        "score": score,
        "priority": sr.get("priority"),
        "shadow_score": shadow.get("total_score") if shadow else None,
    }


def _ts_str(value) -> str:
    return value.isoformat() if hasattr(value, "isoformat") else str(value)


def _points_from_frame(frame: pd.DataFrame) -> list[dict]:
    points: list[dict] = []
    for rec in frame.to_dict("records"):
        if rec.get("result") != "SUCCESS":
            continue
        point = _parse_point(_ts_str(rec.get("ts")), rec.get("score_result_json"))
        if point is not None:
            points.append(point)
    return points


def _write_doc(history_root: Path, date_str: str, symbols: dict[str, list[dict]]) -> dict:
    path = index_path(history_root, date_str)
    path.parent.mkdir(parents=True, exist_ok=True)
    doc = {"date": date_str, "updated_at": datetime.now().isoformat(timespec="seconds"),
           "symbols": symbols}
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(doc, separators=(",", ":")))
    os.replace(tmp, path)
    mtime = path.stat().st_mtime
    with _LOCK:
        _CACHE[str(path)] = (mtime, symbols)
    return doc


def _has_history(history_root: Path, date_str: str) -> bool:
    if not history_root.exists():
        return False
    for symbol_dir in history_root.iterdir():
        if not symbol_dir.is_dir() or symbol_dir.name.startswith("_"):
            continue
        day_dir = symbol_dir / date_str
        if day_dir.is_dir() and any(day_dir.glob("*.parquet")):
            return True
    return False


def build_daily_index(history_root: str | Path, date_str: str, *, write: bool = True) -> dict[str, list[dict]]:
    root = Path(history_root)
    symbols: dict[str, list[dict]] = {}
    if not root.exists():
        return symbols
    for symbol_dir in sorted(root.iterdir()):
        if not symbol_dir.is_dir() or symbol_dir.name.startswith("_"):
            continue
        day_dir = symbol_dir / date_str
        if not day_dir.is_dir():
            continue
        points: list[dict] = []
        for file in sorted(day_dir.glob("*.parquet")):
            try:
                frame = pd.read_parquet(file, columns=["ts", "result", "score_result_json"])
            except Exception as exc:
                logger.debug("[score-index] unreadable %s: %s", file, exc)
                continue
            points.extend(_points_from_frame(frame))
        if points:
            points.sort(key=lambda p: p["ts"])
            symbols[symbol_dir.name.upper()] = points
    if write:
        _write_doc(root, date_str, symbols)
    return symbols


def load_daily_scores(history_root: str | Path, date_str: str) -> dict[str, list[dict]]:
    """Return full {symbol: [points]} map for a date, building the index if needed."""
    root = Path(history_root)
    path = index_path(root, date_str)
    if path.exists():
        try:
            mtime = path.stat().st_mtime
            with _LOCK:
                cached = _CACHE.get(str(path))
            if cached and cached[0] == mtime:
                return cached[1]
            doc = json.loads(path.read_text())
            symbols = doc.get("symbols") if isinstance(doc, dict) else {}
            if not isinstance(symbols, dict):
                symbols = {}
            with _LOCK:
                _CACHE[str(path)] = (mtime, symbols)
            return symbols
        except Exception as exc:
            logger.warning("[score-index] invalid index %s: %s", path, exc)
    with _date_lock(date_str):
        if path.exists():
            return load_daily_scores(root, date_str)
        if not _has_history(root, date_str):
            return {}
        logger.info("[score-index] building index for %s", date_str)
        return build_daily_index(root, date_str, write=True)


def update_after_flush(history_root: str | Path, rows_by_day: dict[str, list[dict]]) -> int:
    """Update daily index files after ResultRecorder flushed new rows."""
    root = Path(history_root)
    updated = 0
    for day, rows in rows_by_day.items():
        try:
            with _date_lock(day):
                path = index_path(root, day)
                if path.exists():
                    symbols = load_daily_scores(root, day)
                    symbols = {k: list(v) for k, v in symbols.items()}
                else:
                    symbols = build_daily_index(root, day, write=True)
                    updated += 1
                    continue
                touched: set[str] = set()
                for row in rows:
                    if row.get("result") != "SUCCESS":
                        continue
                    point = _parse_point(_ts_str(row.get("ts")), row.get("score_result_json"))
                    if point is None:
                        continue
                    symbol = str(row.get("symbol") or "").upper()
                    if not symbol:
                        continue
                    symbols.setdefault(symbol, []).append(point)
                    touched.add(symbol)
                for symbol in touched:
                    symbols[symbol].sort(key=lambda p: p["ts"])
                _write_doc(root, day, symbols)
                updated += 1
        except Exception as exc:  # noqa: BLE001 - must not break recorder flush
            logger.error("[score-index] update failed for %s: %s", day, exc, exc_info=True)
    return updated


def history_dates(history_root: str | Path) -> list[str]:
    root = Path(history_root)
    if not root.exists():
        return []
    dates: set[str] = set()
    for symbol_dir in root.iterdir():
        if not symbol_dir.is_dir() or symbol_dir.name.startswith("_"):
            continue
        for day_dir in symbol_dir.iterdir():
            if day_dir.is_dir() and len(day_dir.name) == 10 and day_dir.name[4] == "-":
                dates.add(day_dir.name)
    return sorted(dates)


def rebuild_all(history_root: str | Path, dates: list[str] | None = None) -> dict:
    root = Path(history_root)
    targets = dates or history_dates(root)
    summary = {"dates": {}, "symbols": 0, "points": 0}
    for day in targets:
        with _date_lock(day):
            symbols = build_daily_index(root, day, write=True)
        count = len(symbols)
        points = sum(len(v) for v in symbols.values())
        summary["dates"][day] = {"symbols": count, "points": points}
        summary["symbols"] += count
        summary["points"] += points
    return summary


def downsample(points: list[dict], max_points: int) -> list[dict]:
    if max_points <= 0 or len(points) <= max_points:
        return points
    step = max(1, len(points) // max_points)
    trimmed = points[::step]
    return trimmed[:max_points]


def spark_from_series(points: list[dict], max_points: int = 24) -> list[float]:
    scores = [float(p["score"]) for p in points if p.get("score") is not None]
    if len(scores) > max_points:
        step = max(1, len(scores) // max_points)
        scores = scores[::step][:max_points]
    return scores


def get_symbol_series(history_root: str | Path, symbol: str, date_str: str,
                      max_points: int = 80) -> list[dict]:
    symbols = load_daily_scores(history_root, date_str)
    points = symbols.get(str(symbol).upper(), [])
    return downsample(points, max_points)


def get_compact_sparks(history_root: str | Path, date_str: str, max_points: int = 24) -> dict[str, list[float]]:
    symbols = load_daily_scores(history_root, date_str)
    return {sym: spark_from_series(points, max_points) for sym, points in symbols.items()}
