"""Persist every analysis result for exact replay (M2 Step 2).

The live-vs-replay gap comes from re-deriving analysis on reconstructed inputs.
Recording the *results* closes it: a replay can feed the recorded stream to
`parse_analysis_result` and reproduce exactly what the system decided, while
the trade simulation still uses captured chain pricing.

Layout: ``{root}/{SYMBOL}/{YYYY-MM-DD}/{HHMMSS}.parquet`` (one file per flush),
plus ``{root}/eod/{date}/manifest.json`` with row/file counts.
"""
from __future__ import annotations

import json
import os
import shutil
import threading
import time
from datetime import datetime
from pathlib import Path

import pandas as pd

from lib.logging_util import get_logger

logger = get_logger("analysis-engine")

COLUMNS = [
    "ts", "symbol", "is_index", "mode", "result", "trend_found", "error",
    "analysis_json", "score_result_json", "cycle_id", "job_id",
]
FLUSH_INTERVAL_SECONDS = 60
RETENTION_DAYS = 365
MIN_FREE_BYTES = 1 << 30


def default_root() -> str:
    return os.environ.get("ANALYSIS_CAPTURE_ROOT", "data/analysis_history")


class ResultRecorder:
    def __init__(self, root: str | None = None,
                 flush_interval: int = FLUSH_INTERVAL_SECONDS) -> None:
        root = default_root() if root is None else root
        self._root = Path(root) if root else None
        self._enabled = bool(root)
        self._flush_interval = flush_interval
        self._lock = threading.Lock()
        self._buffer: dict[tuple[str, str], list[dict]] = {}
        self._rows: dict[str, int] = {}
        self._files = 0
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._last_prune = 0.0

        if not self._enabled:
            logger.info("[analysis-capture] disabled (ANALYSIS_CAPTURE_ROOT is empty)")
            return
        self._root.mkdir(parents=True, exist_ok=True)
        self._thread = threading.Thread(
            target=self._loop, name="analysis-result-recorder", daemon=True
        )
        self._thread.start()
        logger.info("[analysis-capture] recording analysis results under %s", self._root)

    @property
    def enabled(self) -> bool:
        return self._enabled

    def record(self, result: dict, now: float | None = None) -> None:
        if not self._enabled:
            return
        try:
            stamp = float(result.get("timestamp") or now or time.time())
        except (TypeError, ValueError):
            stamp = now or time.time()
        moment = datetime.fromtimestamp(stamp)
        day = moment.date().isoformat()
        symbol = result.get("symbol") or "UNKNOWN"
        bucket = f"{moment.hour:02d}{(moment.minute // 30) * 30:02d}"
        row = {
            "ts": moment.isoformat(timespec="seconds"),
            "symbol": symbol,
            "is_index": result.get("is_index", ""),
            "mode": result.get("mode", "intraday"),
            "result": result.get("result", ""),
            "trend_found": result.get("trend_found", ""),
            "error": result.get("error", "") or "",
            "analysis_json": result.get("analysis_json", "") or "",
            "score_result_json": result.get("score_result_json", "") or "",
            "cycle_id": result.get("cycle_id", ""),
            "job_id": result.get("job_id", ""),
        }
        with self._lock:
            self._buffer.setdefault((symbol, day, bucket), []).append(row)

    def _loop(self) -> None:
        while not self._stop.wait(self._flush_interval):
            try:
                self.flush()
            except Exception as exc:      # noqa: BLE001 - recorder must not kill the worker
                logger.error("[analysis-capture] flush failed: %s", exc, exc_info=True)
        try:
            self.flush()
        except Exception as exc:          # noqa: BLE001
            logger.error("[analysis-capture] final flush failed: %s", exc, exc_info=True)

    def flush(self) -> int:
        with self._lock:
            buffer, self._buffer = self._buffer, {}
        written = 0
        if not buffer:
            return 0
        if shutil.disk_usage(self._root).free < MIN_FREE_BYTES:
            logger.warning("[analysis-capture] disk below 1 GB — dropping %d rows",
                           sum(len(rows) for rows in buffer.values()))
            return 0
        for (symbol, day, bucket), rows in buffer.items():
            folder = self._root / symbol / day
            folder.mkdir(parents=True, exist_ok=True)
            path = folder / f"{bucket}.parquet"
            frame = pd.DataFrame(rows)
            if path.is_file():
                # Rewrite the current 30-minute bucket with every row seen so
                # far; ~13 files per symbol/day instead of ~76 tiny ones.
                frame = pd.concat([pd.read_parquet(path), frame], ignore_index=True)
            for column in COLUMNS:
                if column not in frame.columns:
                    frame[column] = None
            frame = frame[COLUMNS]
            temp = path.with_suffix(".tmp")
            frame.to_parquet(temp, index=False, compression="zstd")
            temp.replace(path)
            written += len(rows)
            with self._lock:
                self._rows[f"{symbol}:{day}"] = self._rows.get(f"{symbol}:{day}", 0) + len(rows)
                self._files += 1
        try:
            from lib.score_index import update_after_flush
            rows_by_day: dict[str, list[dict]] = {}
            for (_symbol, day, _bucket), rows in buffer.items():
                rows_by_day.setdefault(day, []).extend(rows)
            update_after_flush(self._root, rows_by_day)
        except Exception as exc:      # noqa: BLE001 - score index must not break capture
            logger.error("[analysis-capture] score index update failed: %s", exc)
        self._write_manifest(saved_files=len(buffer))
        self._maybe_prune()
        return written

    def _write_manifest(self, saved_files: int) -> None:
        days = {key.split(":", 1)[1] for key in self._rows}
        for day in days:
            manifest_dir = self._root / "eod" / day
            manifest_dir.mkdir(parents=True, exist_ok=True)
            rows = {
                key: count for key, count in self._rows.items()
                if key.endswith(f":{day}")
            }
            payload = {
                "date": day,
                "files": self._files,
                "rows": rows,
                "updated_at": datetime.now().isoformat(timespec="seconds"),
            }
            (manifest_dir / "manifest.json").write_text(json.dumps(payload, indent=2))

    def _maybe_prune(self) -> None:
        now = time.time()
        if now - self._last_prune < 86400:
            return
        self._last_prune = now
        cutoff = datetime.now().date()
        for date_dir in (self._root).glob("*/2*"):
            try:
                day = datetime.fromisoformat(date_dir.name).date()
            except ValueError:
                logger.debug("[analysis-capture] skipping non-date dir %s", date_dir.name)
                continue
            if (cutoff - day).days > RETENTION_DAYS:
                try:
                    from lib.archive import archive_paths
                    dest = self._root.parent / "archive" / self._root.name
                    archive_paths(self._root, [date_dir], day.isoformat(), dest)
                except Exception:
                    logger.exception("[analysis-capture] archive failed for %s; keeping data", date_dir)

    def stop(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=5)


_recorder: ResultRecorder | None = None


def get_recorder() -> ResultRecorder:
    global _recorder
    if _recorder is None:
        _recorder = ResultRecorder()
    return _recorder


def reset_recorder_for_tests(root: str | None) -> ResultRecorder:
    global _recorder
    if _recorder is not None:
        _recorder.stop()
    _recorder = ResultRecorder(root=root, flush_interval=3600)
    return _recorder
