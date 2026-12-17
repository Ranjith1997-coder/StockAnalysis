"""5-minute market pulse snapshots (Overview home page).

One snapshot per intraday cycle (+ EOD): indices, top/bottom movers, breadth,
commodities, global indices, paper snapshot. Stored in data/pulse.db; latest
cached in Redis data:pulse:latest and announced on channel pulse:new.
"""
from __future__ import annotations

import json
import sqlite3
from contextlib import closing
from pathlib import Path

from lib.daily_info import _clean, default_data_dir
from lib.logging_util import get_logger

logger = get_logger("pulse")

_SCHEMA = """
CREATE TABLE IF NOT EXISTS pulse_snapshots (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  ts TEXT NOT NULL,
  date TEXT NOT NULL,
  cycle INTEGER NOT NULL DEFAULT 0,
  payload_json TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_pulse_date ON pulse_snapshots(date, id);
"""


def default_db(data_dir: str | Path | None = None) -> Path:
    base = Path(data_dir) if data_dir else default_data_dir()
    return base / "pulse.db"


def _conn(path: Path, read_only: bool = False) -> sqlite3.Connection:
    if read_only:
        conn = sqlite3.connect(f"file:{path.resolve().as_posix()}?mode=ro", uri=True, timeout=5)
    else:
        path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(path), timeout=5)
        conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA busy_timeout=5000")
    conn.row_factory = sqlite3.Row
    return conn


def init_db(path: str | Path) -> None:
    with closing(_conn(Path(path))) as conn:
        conn.executescript(_SCHEMA)
        conn.commit()


def save_snapshot(doc: dict, redis=None, data_dir: str | Path | None = None) -> dict:
    path = default_db(data_dir)
    init_db(path)
    payload = _clean(doc)
    ts = str(payload.get("ts") or "")
    date_str = str(payload.get("date") or ts[:10])
    cycle = int(payload.get("cycle") or 0)
    payload["ts"] = ts
    payload["date"] = date_str
    payload["cycle"] = cycle
    with closing(_conn(path)) as conn:
        cur = conn.execute(
            "INSERT INTO pulse_snapshots (ts, date, cycle, payload_json) VALUES (?,?,?,?)",
            (ts, date_str, cycle, json.dumps(payload, default=str)),
        )
        conn.commit()
        snap_id = int(cur.lastrowid)
    record = {**payload, "id": snap_id}
    if redis is not None:
        try:
            redis.set("data:pulse:latest", json.dumps(record, default=str))
        except Exception as exc:
            logger.debug("[pulse] redis latest write failed: %s", exc)
        try:
            redis.publish("pulse:new", json.dumps({
                "id": snap_id, "ts": ts, "cycle": cycle, "date": date_str}))
        except Exception as exc:
            logger.debug("[pulse] redis publish failed: %s", exc)
    return record


def _row_doc(row: sqlite3.Row) -> dict:
    try:
        doc = json.loads(row["payload_json"])
    except (ValueError, TypeError):
        doc = {}
    if not isinstance(doc, dict):
        doc = {}
    doc["id"] = int(row["id"])
    doc.setdefault("ts", row["ts"])
    doc.setdefault("date", row["date"])
    doc.setdefault("cycle", int(row["cycle"] or 0))
    return doc


def latest_snapshot(data_dir: str | Path | None = None) -> dict | None:
    path = default_db(data_dir)
    if not path.exists():
        return None
    try:
        with closing(_conn(path, read_only=True)) as conn:
            row = conn.execute("SELECT * FROM pulse_snapshots ORDER BY id DESC LIMIT 1").fetchone()
    except sqlite3.Error as exc:
        logger.debug("[pulse] latest read failed: %s", exc)
        return None
    return _row_doc(row) if row else None


def latest_meta(data_dir: str | Path | None = None) -> dict | None:
    path = default_db(data_dir)
    if not path.exists():
        return None
    try:
        with closing(_conn(path, read_only=True)) as conn:
            row = conn.execute(
                "SELECT id, ts, date, cycle FROM pulse_snapshots ORDER BY id DESC LIMIT 1"
            ).fetchone()
    except sqlite3.Error as exc:
        logger.debug("[pulse] meta read failed: %s", exc)
        return None
    if not row:
        return None
    return {"latest_id": int(row["id"]), "ts": row["ts"], "date": row["date"],
            "cycle": int(row["cycle"] or 0)}


def day_snapshots(data_dir: str | Path | None, date_str: str) -> list[dict]:
    path = default_db(data_dir)
    if not path.exists():
        return []
    try:
        with closing(_conn(path, read_only=True)) as conn:
            rows = conn.execute(
                "SELECT * FROM pulse_snapshots WHERE date = ? ORDER BY id ASC", (date_str,)
            ).fetchall()
    except sqlite3.Error as exc:
        logger.debug("[pulse] day read failed: %s", exc)
        return []
    return [_row_doc(r) for r in rows]


def get_snapshot(data_dir: str | Path | None, snap_id: int) -> dict | None:
    path = default_db(data_dir)
    if not path.exists():
        return None
    try:
        with closing(_conn(path, read_only=True)) as conn:
            row = conn.execute("SELECT * FROM pulse_snapshots WHERE id = ?", (int(snap_id),)).fetchone()
    except sqlite3.Error as exc:
        logger.debug("[pulse] snapshot read failed: %s", exc)
        return None
    return _row_doc(row) if row else None
