"""Record every paper-trading decision with the inputs that caused it.

The 2026-12-03 attribution needed the live SPAN margin (SENSEX was rejected
for insufficient capital) and the PINN z-score (BANKNIFTY was suppressed);
neither existed anywhere except a transient log line. Each entry attempt —
accepted or rejected — now leaves one row in
``data/paper_decisions/{DATE}/decisions.parquet``.

Index-only by design (paper does not trade stocks), so a day is tens of rows:
each flush rewrites the small day file atomically.
"""
from __future__ import annotations

import os
import shutil
import threading
import time
from datetime import datetime
from pathlib import Path

import pandas as pd

from lib.logging_util import get_logger

logger = get_logger("paper-trading")

COLUMNS = [
    "ts", "symbol", "strategy", "source", "action", "reason", "level", "score",
    "spot", "put_wall", "call_wall", "sr_level", "margin_per_lot", "lots",
    "pinn_z", "mode", "max_loss_per_lot", "r_multiple", "risk_flag", "mark_policy",
    "decision_id", "detail_json", "config_versions",
]
FLUSH_INTERVAL_SECONDS = 60
RETENTION_DAYS = 730
MIN_FREE_BYTES = 1 << 30


def default_root() -> str:
    return os.environ.get("PAPER_DECISION_ROOT", "data/paper_decisions")


class DecisionRecorder:
    def __init__(self, root: str | None = None,
                 flush_interval: int = FLUSH_INTERVAL_SECONDS) -> None:
        root = default_root() if root is None else root
        self._root = Path(root) if root else None
        self._enabled = bool(root)
        self._interval = flush_interval
        self._lock = threading.Lock()
        self._buffer: dict[str, list[dict]] = {}
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._last_prune = 0.0
        if not self._enabled:
            logger.info("[paper-decisions] disabled (PAPER_DECISION_ROOT is empty)")
            return
        self._root.mkdir(parents=True, exist_ok=True)
        self._thread = threading.Thread(
            target=self._loop, name="paper-decision-recorder", daemon=True
        )
        self._thread.start()
        logger.info("[paper-decisions] recording under %s", self._root)

    def record(self, payload: dict, now: float | None = None) -> None:
        if not self._enabled:
            return
        stamp = datetime.fromtimestamp(now or time.time())
        row = {column: payload.get(column) for column in COLUMNS}
        row["ts"] = stamp.isoformat(timespec="seconds")
        row.setdefault("mode", "intraday")
        with self._lock:
            self._buffer.setdefault(stamp.date().isoformat(), []).append(row)

    def _loop(self) -> None:
        while not self._stop.wait(self._interval):
            try:
                self.flush()
            except Exception as exc:      # noqa: BLE001 - never break trading
                logger.error("[paper-decisions] flush failed: %s", exc, exc_info=True)
        try:
            self.flush()
        except Exception as exc:          # noqa: BLE001
            logger.error("[paper-decisions] final flush failed: %s", exc, exc_info=True)

    def flush(self) -> int:
        with self._lock:
            buffer, self._buffer = self._buffer, {}
        if not buffer:
            return 0
        if shutil.disk_usage(self._root).free < MIN_FREE_BYTES:
            logger.warning("[paper-decisions] disk below 1 GB — dropping %d rows",
                           sum(len(rows) for rows in buffer.values()))
            return 0
        written = 0
        for day, rows in buffer.items():
            folder = self._root / day
            folder.mkdir(parents=True, exist_ok=True)
            path = folder / "decisions.parquet"
            frame = pd.DataFrame(rows)
            if path.is_file():
                frame = pd.concat([pd.read_parquet(path), frame], ignore_index=True)
            frame = frame[COLUMNS]
            temp = path.with_suffix(".tmp")
            frame.to_parquet(temp, index=False, compression="zstd")
            temp.replace(path)
            written += len(rows)
        self._prune()
        return written

    def _prune(self) -> None:
        now = time.time()
        if now - self._last_prune < 86400:
            return
        self._last_prune = now
        today = datetime.now().date()
        for folder in self._root.glob("2*"):
            try:
                day = datetime.fromisoformat(folder.name).date()
            except ValueError:
                logger.debug("[paper-decisions] skipping non-date dir %s", folder.name)
                continue
            if (today - day).days > RETENTION_DAYS:
                try:
                    from lib.archive import archive_paths
                    dest = self._root.parent / "archive" / self._root.name
                    archive_paths(self._root, [folder], day.isoformat(), dest)
                except Exception:
                    logger.exception("[paper-decisions] archive failed for %s; keeping data", folder)

    def stop(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=5)


_recorder: DecisionRecorder | None = None


def get_decision_recorder() -> DecisionRecorder:
    global _recorder
    if _recorder is None:
        _recorder = DecisionRecorder()
    return _recorder


def reset_decisions_for_tests(root: str | None) -> DecisionRecorder:
    global _recorder
    if _recorder is not None:
        _recorder.stop()
    _recorder = DecisionRecorder(root=root, flush_interval=3600)
    return _recorder
