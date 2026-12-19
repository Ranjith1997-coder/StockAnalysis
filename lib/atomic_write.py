"""Atomic parquet writes: fsync temp file then os.replace so a crash cannot truncate ledgers."""
from __future__ import annotations

import os
from pathlib import Path

from lib.logging_util import get_logger

logger = get_logger("atomic_write")


def atomic_write_parquet(frame, path) -> Path:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    frame.to_parquet(tmp, index=False)
    with open(tmp, "rb") as fh:
        os.fsync(fh.fileno())
    os.replace(tmp, path)
    try:
        dir_fd = os.open(path.parent, os.O_RDONLY)
        try:
            os.fsync(dir_fd)
        finally:
            os.close(dir_fd)
    except OSError as exc:
        logger.debug("[atomic_write] directory fsync skipped for %s: %s", path, exc)
    return path
