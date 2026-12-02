"""Load recorded analysis results for exact replay (M2 Step 2).

Written by ``services/analysis_engine/result_recorder.py``:
``{root}/{SYMBOL}/{YYYY-MM-DD}/{HHMMSS}.parquet``.
"""
from __future__ import annotations

from datetime import datetime
from pathlib import Path

import pandas as pd

from .loader import MissingCaptureError

REQUIRED_COLUMNS = ("ts", "symbol", "result", "analysis_json")


def analysis_available(root: Path | str | None, date: str, symbol: str | None = None) -> bool:
    if not root:
        return False
    pattern = f"{symbol}/{date}" if symbol else f"*/{date}"
    return any(Path(root).glob(f"{pattern}/*.parquet"))


def load_results(root: Path | str, date: str, symbol: str) -> list[dict]:
    """Recorded analysis results for one symbol/day, ordered by timestamp."""
    files = sorted((Path(root) / symbol / date).glob("*.parquet"))
    if not files:
        return []
    frames = [pd.read_parquet(path) for path in files]
    frame = pd.concat(frames, ignore_index=True)
    missing = [column for column in REQUIRED_COLUMNS if column not in frame.columns]
    if missing:
        raise MissingCaptureError(
            f"analysis history is missing columns {missing} (schema drift?)"
        )
    frame = frame.sort_values("ts").reset_index(drop=True)
    return frame.to_dict("records")


def result_time(row: dict) -> datetime:
    return datetime.fromisoformat(str(row["ts"]))
