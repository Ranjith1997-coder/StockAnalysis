"""Append-only audit trail for UI actions (file + Redis stream)."""
from __future__ import annotations

import json
from collections import deque
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from lib.logging_util import get_logger

logger = get_logger("ui-audit")
IST = ZoneInfo("Asia/Kolkata")
AUDIT_STREAM = "config:audit"
AUDIT_FILE = "config_audit.jsonl"


class AuditLog:
    def __init__(self, data_dir: Path | str, redis=None):
        self._path = Path(data_dir) / AUDIT_FILE
        self._redis = redis

    @property
    def path(self) -> Path:
        return self._path

    def record(self, entry: dict) -> dict:
        row = {"ts": datetime.now(IST).isoformat(timespec="seconds"), **entry}
        try:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            with self._path.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(row, default=str) + "\n")
        except OSError as exc:
            logger.error("[ui-audit] file write failed (%s): %s", self._path, exc)
        if self._redis is not None:
            try:
                fields = {
                    k: json.dumps(v, default=str) if isinstance(v, (dict, list)) else str(v)
                    for k, v in row.items()
                }
                self._redis.xadd(AUDIT_STREAM, fields, maxlen=10000)
            except Exception as exc:
                logger.warning("[ui-audit] redis stream write failed: %s", exc)
        return row

    def recent(self, limit: int = 100, action: str | None = None,
               entity: str | None = None) -> list[dict]:
        limit = max(1, min(int(limit), 1000))
        if not self._path.exists():
            return []
        try:
            with self._path.open("r", encoding="utf-8") as fh:
                tail = deque(fh, maxlen=limit * 4)
        except OSError as exc:
            logger.warning("[ui-audit] read failed: %s", exc)
            return []
        rows: list[dict] = []
        for line in reversed(tail):
            line = line.strip()
            if not line:
                continue
            try:
                row = json.loads(line)
            except ValueError as exc:
                logger.debug("[ui-audit] skipping malformed audit line: %s", exc)
                continue
            if action and row.get("action") != action:
                continue
            if entity and row.get("entity") != entity:
                continue
            rows.append(row)
            if len(rows) >= limit:
                break
        return rows
