"""Alert hub core: classification, Telegram routing, SQLite store and queries.

Used by `notification-service` (writer: consumer of `notification:jobs`) and
`stockanalysis-ui` (read-only queries + mark-read/preferences). Pure helpers
(classification, routing) are testable without Redis or Telegram.

Design: docs/alerts-design.md
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import sqlite3
from contextlib import closing
from datetime import datetime, timedelta
from html import unescape
from html.parser import HTMLParser
from pathlib import Path
from zoneinfo import ZoneInfo

from lib.alert_payload import build_structured, strip_leading_decor
from lib.logging_util import get_logger

logger = get_logger("alerts")

IST = ZoneInfo("Asia/Kolkata")
KINDS = ("system", "session", "paper", "live_options", "positional", "intraday")
PRIORITIES = ("CRITICAL", "HIGH", "MEDIUM", "LOW", "INFO")
_PRIORITY_RANK = {p: i for i, p in enumerate(PRIORITIES)}
TELEGRAM_MODES = ("ops_only", "off")
PREF_DEFAULTS = {"sound": "off", "dup_window_min": "10"}
_BLOCK_TAGS = {"p", "div", "li", "tr", "h1", "h2", "h3", "h4", "pre", "blockquote", "section"}
_BR_TAGS = {"br"}
_SCHEMA = """
CREATE TABLE IF NOT EXISTS alerts (
  id                INTEGER PRIMARY KEY AUTOINCREMENT,
  ts                TEXT NOT NULL,
  kind              TEXT NOT NULL,
  priority          TEXT NOT NULL,
  source            TEXT,
  symbol            TEXT,
  title             TEXT NOT NULL,
  body_text         TEXT NOT NULL,
  body_html         TEXT,
  payload_json      TEXT,
  link_json         TEXT,
  action_required   INTEGER NOT NULL DEFAULT 0,
  telegram_forward  INTEGER NOT NULL DEFAULT 0,
  telegram_sent     INTEGER NOT NULL DEFAULT 0,
  telegram_error    TEXT,
  dedupe_hash       TEXT,
  dup_count         INTEGER NOT NULL DEFAULT 1,
  read              INTEGER NOT NULL DEFAULT 0,
  score             REAL,
  setup             TEXT,
  direction         TEXT
);
CREATE INDEX IF NOT EXISTS idx_alerts_ts ON alerts(ts DESC);
CREATE INDEX IF NOT EXISTS idx_alerts_kind_read ON alerts(kind, read, ts DESC);
CREATE INDEX IF NOT EXISTS idx_alerts_kind_ts ON alerts(kind, ts DESC, id);
CREATE INDEX IF NOT EXISTS idx_alerts_symbol_upper_ts ON alerts(UPPER(symbol), ts DESC);
CREATE INDEX IF NOT EXISTS idx_alerts_dedupe ON alerts(dedupe_hash, ts DESC);

CREATE TABLE IF NOT EXISTS alert_preferences (
  key   TEXT PRIMARY KEY,
  value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS telegram_log (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  ts TEXT,
  alert_id INTEGER,
  chat_type TEXT,
  ok INTEGER,
  status_code INTEGER,
  error TEXT
);
CREATE INDEX IF NOT EXISTS idx_telegram_log_ts ON telegram_log(ts DESC);
"""


def default_db_path(data_dir: str | Path | None = None) -> Path:
    env = os.environ.get("ALERTS_DB_PATH")
    if env:
        return Path(env)
    base = Path(data_dir) if data_dir else Path(__file__).resolve().parents[1] / "data"
    return base / "alerts.db"


def connect(db_path: str | Path, *, read_only: bool = False,
            timeout: float = 5.0) -> sqlite3.Connection:
    path = Path(db_path)
    if read_only:
        conn = sqlite3.connect(f"file:{path.resolve().as_posix()}?mode=ro", uri=True,
                               timeout=timeout)
    else:
        path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(path), timeout=timeout)
        conn.execute("PRAGMA journal_mode=WAL")
    conn.execute(f"PRAGMA busy_timeout={int(timeout * 1000)}")
    conn.row_factory = sqlite3.Row
    return conn


def init_db(db_path: str | Path) -> None:
    with closing(connect(db_path)) as conn:
        conn.executescript(_SCHEMA)
        cols = {row["name"] for row in conn.execute("PRAGMA table_info(alerts)")}
        for col, ctype in (("score", "REAL"), ("setup", "TEXT"), ("direction", "TEXT")):
            if col not in cols:
                conn.execute(f"ALTER TABLE alerts ADD COLUMN {col} {ctype}")
        conn.commit()


# ── HTML → text ──────────────────────────────────────────────────────────

class _TextExtractor(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []

    def handle_starttag(self, tag, attrs):
        if tag in _BR_TAGS:
            self.parts.append("\n")
        elif tag in _BLOCK_TAGS:
            self.parts.append("\n")
        elif tag == "td":
            self.parts.append(" ")

    def handle_endtag(self, tag):
        if tag in _BLOCK_TAGS:
            self.parts.append("\n")

    def handle_data(self, data):
        self.parts.append(data)


def html_to_text(html_text: str) -> str:
    if not html_text:
        return ""
    parser = _TextExtractor()
    try:
        parser.feed(html_text)
        parser.close()
    except Exception as exc:  # malformed HTML must never drop an alert
        logger.debug("[alerts] HTML parse fallback: %s", exc)
        return unescape(re.sub(r"<[^>]+>", " ", html_text)).strip()
    text = "".join(parser.parts).replace("\r\n", "\n").replace("\r", "\n")
    text = re.sub(r"[ \t]+\n", "\n", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


def _norm_for_hash(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip().lower()


def _as_bool(value) -> bool:
    return str(value or "").strip().lower() in ("1", "true", "yes", "on")


def _parse_ts(value, now: datetime) -> str:
    if isinstance(value, datetime):
        dt = value
    elif value:
        raw = str(value).strip()
        try:
            if raw.replace(".", "", 1).isdigit():
                dt = datetime.fromtimestamp(float(raw), IST)
            else:
                dt = datetime.fromisoformat(raw)
        except (ValueError, OverflowError, OSError):
            try:
                dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
            except ValueError:
                dt = now
    else:
        dt = now
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=IST)
    return dt.astimezone(IST).isoformat(timespec="seconds")


def _parse_link(fields: dict) -> dict | None:
    raw = fields.get("link_json")
    if not raw:
        return None
    data = raw if isinstance(raw, dict) else None
    if data is None:
        try:
            data = json.loads(str(raw))
        except ValueError as exc:
            logger.debug("[alerts] bad link_json: %s", exc)
            return None
    if not isinstance(data, dict):
        return None
    page = str(data.get("page") or "")
    if page not in ("positions", "market", "decision", "daily"):
        return None
    out = {"page": page}
    if data.get("symbol"):
        out["symbol"] = str(data["symbol"])
    if data.get("position_id"):
        out["position_id"] = str(data["position_id"])
    if data.get("decision_id"):
        out["decision_id"] = str(data["decision_id"])
    return out


def _first_line(text: str, max_len: int = 140) -> str:
    for line in text.splitlines():
        clean = line.strip().strip("*").strip()
        if clean:
            return clean[:max_len]
    return "(empty alert)"


def classify_alert(fields: dict, now: datetime | None = None) -> dict:
    """Turn a notification:jobs message into a structured alert record."""
    now = now or datetime.now(IST)
    message = str(fields.get("message") or "")
    parse_mode = str(fields.get("parse_mode") or "").upper()
    body_text = html_to_text(message) if parse_mode == "HTML" else unescape(message).strip()
    if not body_text:
        body_text = "(empty alert)"
    source = str(fields.get("message_type") or "general")
    chat_type = str(fields.get("chat_type") or "intraday")
    symbol = str(fields.get("symbol") or "").strip() or None
    text_l = body_text.lower()

    meta: dict = {}
    raw_meta = fields.get("meta_json")
    if isinstance(raw_meta, str) and raw_meta:
        try:
            parsed_meta = json.loads(raw_meta)
            if isinstance(parsed_meta, dict):
                meta = parsed_meta
        except (ValueError, TypeError) as exc:
            logger.debug("[alerts] bad meta_json: %s", exc)
    elif isinstance(raw_meta, dict):
        meta = raw_meta

    explicit_kind = str(fields.get("alert_kind") or meta.get("alert_kind") or "").strip().lower()
    if explicit_kind in KINDS:
        kind = explicit_kind
    elif any(w in text_l for w in ("analysis started", "post-market report ready",
                                    "premarket report ready", "session started")):
        kind = "session"
    elif source in ("crash", "stale_data", "startup", "shutdown"):
        kind = "system"
    elif chat_type == "live_options":
        kind = "live_options"
    elif chat_type == "positional":
        kind = "positional"
    elif any(w in text_l for w in (
            "watchdog", "fatal crash", "traceback", "stale data", "service down",
            "crashed", "cannot connect to redis", "degraded", "stalled",
            "sensibull auth", "auth expired", "auth token", "llm budget",
            "battery", "disk space", "disk usage", "capture failed",
            "stale options", "options aggregate", "healthcheck")):
        kind = "system"
    elif "paper" in text_l and any(
            w in text_l for w in ("entry", "exit", "position", "p&l", "closed", "opened", "pnl")):
        kind = "paper"
    else:
        kind = "intraday"

    explicit_priority = str(fields.get("priority") or meta.get("priority") or "").strip().upper()
    if explicit_priority in PRIORITIES:
        priority = explicit_priority
    elif kind == "session":
        priority = "INFO"
    elif source == "crash":
        priority = "CRITICAL"
    elif source == "stale_data":
        priority = "HIGH"
    elif source in ("startup", "shutdown"):
        priority = "INFO"
    elif kind == "system":
        if any(w in text_l for w in (
                "watchdog", "reconnect", "degraded", "stalled", "traceback",
                "crashed", "fatal", "killed")):
            priority = "CRITICAL"
        elif any(w in text_l for w in (
                "stale", "expired", "auth", "battery", "disk", "budget",
                "failed", "failure", "down")):
            priority = "HIGH"
        else:
            priority = "MEDIUM"
    elif kind == "paper":
        priority = "HIGH" if any(
            w in text_l for w in ("exit", "closed", "stop_loss", "stop loss",
                                  "kill", "expiry settlement", "square_off", "square-off")
        ) else "MEDIUM"
    elif kind == "live_options":
        priority = "MEDIUM"
    elif kind == "positional":
        priority = "MEDIUM"
    else:
        priority = "MEDIUM"

    explicit_action = fields.get("action_required")
    if explicit_action in (None, ""):
        action_required = kind == "system" and priority in ("CRITICAL", "HIGH")
    else:
        action_required = _as_bool(explicit_action)

    structured = build_structured(body_text, symbol=symbol, priority=priority, meta=meta)
    title_priority = structured.get("title_priority")
    if explicit_priority not in PRIORITIES and title_priority in PRIORITIES:
        priority = title_priority
    structured["priority"] = priority

    clean_title = strip_leading_decor(_first_line(body_text))
    title = str(fields.get("alert_title") or "").strip()[:140] or clean_title[:140] or "(empty alert)"
    dedupe_source = json.dumps(structured, sort_keys=True, separators=(",", ":"), default=str)
    dedupe = hashlib.sha256(
        f"{kind}|{symbol or ''}|{source}|{dedupe_source}".encode("utf-8")
    ).hexdigest()[:32]
    payload = {
        "schema_version": 2,
        "chat_type": chat_type,
        "message_type": source,
        "structured": structured,
    }
    for key in ("alert_kind", "priority", "alert_title"):
        if fields.get(key):
            payload[key] = str(fields[key])
    if meta:
        payload["meta"] = meta
    score = meta.get("score", fields.get("score"))
    try:
        score = float(score) if score not in (None, "") else None
    except (TypeError, ValueError):
        score = None
    if score is None:
        score = structured.get("score")
    if score is None:
        match = re.search(r"score\s*[:=]?\s*([0-9]+(?:\.[0-9]+)?)", text_l)
        if match:
            try:
                score = float(match.group(1))
            except ValueError:
                score = None
    setup_data = structured.get("setup_data") or {}
    setup = meta.get("setup") or fields.get("setup") or setup_data.get("type") or None
    direction = meta.get("direction") or fields.get("direction") or structured.get("direction") or None
    if setup_data.get("type") == "RANGE_BOUND_SETUP":
        direction = "NEUTRAL"
    elif setup_data.get("direction"):
        direction = setup_data["direction"]
    return {
        "ts": _parse_ts(fields.get("timestamp"), now),
        "kind": kind,
        "priority": priority,
        "source": source,
        "symbol": symbol or structured.get("symbol"),
        "title": title,
        "body_text": "",
        "body_html": None,
        "payload_json": json.dumps(payload),
        "link_json": json.dumps(_parse_link(fields)) if _parse_link(fields) else None,
        "action_required": 1 if action_required else 0,
        "dedupe_hash": dedupe,
        "score": score,
        "setup": str(setup) if setup else None,
        "direction": str(direction).upper() if direction else None,
    }


def decide_telegram_forward(kind: str, priority: str, action_required: bool,
                            mode: str | None = None, prefs: dict | None = None) -> bool:
    """Ops-only Telegram policy.

    Trading/signal/composite/paper/session alerts are dashboard-only. Only
    critical system/ops events (or ops action-required events) escalate.
    ``mode``/``prefs`` are accepted for backwards compatibility; ``mode='off'``
    disables Telegram entirely.
    """
    if str(os.environ.get("TELEGRAM_OPS_ENABLED", "true")).strip().lower() in ("0", "false", "off", "no"):
        return False
    if mode is not None and str(mode).strip().lower() == "off":
        return False
    return kind == "system" and (priority in ("CRITICAL", "HIGH") or bool(action_required))


# ── Store ────────────────────────────────────────────────────────────────

class AlertStore:
    def __init__(self, db_path: str | Path | None = None):
        self.path = Path(db_path) if db_path else default_db_path()
        init_db(self.path)

    def preferences(self) -> dict:
        return get_preferences(self.path)

    def insert(self, alert: dict, *, dup_window_min: int = 10,
               now: datetime | None = None) -> dict:
        now = now or datetime.now(IST)
        cutoff = (now - timedelta(minutes=dup_window_min)).astimezone(IST).isoformat(timespec="seconds")
        with closing(connect(self.path)) as conn:
            if not alert.get("action_required") and alert.get("priority") != "CRITICAL":
                row = conn.execute(
                    "SELECT id, dup_count FROM alerts WHERE dedupe_hash = ? AND ts >= ? "
                    "AND action_required = 0 AND priority != 'CRITICAL' "
                    "ORDER BY id DESC LIMIT 1",
                    (alert["dedupe_hash"], cutoff),
                ).fetchone()
                if row is not None:
                    conn.execute("UPDATE alerts SET dup_count = dup_count + 1 WHERE id = ?",
                                 (row["id"],))
                    conn.commit()
                    return {"id": int(row["id"]), "duplicate": True,
                            "dup_count": int(row["dup_count"]) + 1}
            cur = conn.execute(
                """INSERT INTO alerts (ts, kind, priority, source, symbol, title,
                       body_text, body_html, payload_json, link_json, action_required,
                       telegram_forward, telegram_sent, dedupe_hash, dup_count, read,
                       score, setup, direction)
                   VALUES (?,?,?,?,?,?,'',NULL,?,?,?,?,0,?,1,0,?,?,?)""",
                (alert["ts"], alert["kind"], alert["priority"], alert["source"],
                 alert["symbol"], alert["title"],
                 alert["payload_json"], alert["link_json"], alert["action_required"],
                 1 if alert.get("telegram_forward") else 0, alert["dedupe_hash"],
                 alert.get("score"), alert.get("setup"), alert.get("direction")),
            )
            conn.commit()
            return {"id": int(cur.lastrowid), "duplicate": False, "dup_count": 1}

    def record_telegram(self, alert_id: int, *, ok: bool, chat_type: str | None = None,
                        status_code: int | None = None, error: str | None = None) -> None:
        ts = datetime.now(IST).isoformat(timespec="seconds")
        with closing(connect(self.path)) as conn:
            conn.execute(
                "UPDATE alerts SET telegram_sent = ?, telegram_error = ? WHERE id = ?",
                (1 if ok else 0, None if ok else (error or "send failed")[:500], alert_id),
            )
            conn.execute(
                "INSERT INTO telegram_log (ts, alert_id, chat_type, ok, status_code, error) "
                "VALUES (?,?,?,?,?,?)",
                (ts, alert_id, chat_type, 1 if ok else 0, status_code,
                 None if ok else (error or "send failed")[:500]),
            )
            conn.commit()


def process_job(store: AlertStore, fields: dict, *, mode: str | None = None,
                now: datetime | None = None) -> dict:
    """Classify → decide routing → persist one notification:jobs message."""
    mode = mode if mode is not None else os.environ.get("ALERT_TELEGRAM_MODE", "ops_only")
    prefs = store.preferences()
    alert = classify_alert(fields, now=now)
    alert["telegram_forward"] = decide_telegram_forward(
        alert["kind"], alert["priority"], bool(alert["action_required"]), mode, prefs)
    try:
        window = int(prefs.get("dup_window_min", "10"))
    except (TypeError, ValueError):
        window = 10
    result = store.insert(alert, dup_window_min=max(1, min(window, 120)), now=now)
    return {**alert, **result}


# ── Queries / UI helpers ─────────────────────────────────────────────────

def get_preferences(db_path: str | Path | None = None) -> dict:
    path = Path(db_path) if db_path else default_db_path()
    prefs = dict(PREF_DEFAULTS)
    if not path.exists():
        return prefs
    try:
        with closing(connect(path, read_only=True)) as conn:
            rows = conn.execute("SELECT key, value FROM alert_preferences").fetchall()
    except sqlite3.Error as exc:
        logger.warning("[alerts] preferences read failed: %s", exc)
        return prefs
    for row in rows:
        if row["key"] in PREF_DEFAULTS:
            prefs[row["key"]] = str(row["value"])
    return prefs


def set_preferences(db_path: str | Path, updates: dict) -> dict:
    cleaned: dict[str, str] = {}
    for key, value in updates.items():
        if key not in PREF_DEFAULTS:
            raise ValueError(f"unknown preference {key!r}")
        if key == "sound":
            norm = str(value).strip().lower()
            if norm not in ("on", "off"):
                raise ValueError(f"{key} must be 'on' or 'off'")
            cleaned[key] = norm
        elif key == "dup_window_min":
            try:
                num = int(value)
            except (TypeError, ValueError) as exc:
                raise ValueError("dup_window_min must be an integer") from exc
            if not (1 <= num <= 120):
                raise ValueError("dup_window_min must be in [1, 120]")
            cleaned[key] = str(num)
    init_db(db_path)
    with closing(connect(db_path)) as conn:
        for key, value in cleaned.items():
            conn.execute(
                "INSERT INTO alert_preferences (key, value) VALUES (?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                (key, value),
            )
        conn.commit()
    return get_preferences(db_path)


def _row_to_item(row: sqlite3.Row) -> dict:
    def _json(raw):
        if not raw:
            return None
        try:
            return json.loads(raw)
        except (TypeError, ValueError):
            return None

    item = {
        "id": int(row["id"]),
        "ts": row["ts"],
        "kind": row["kind"],
        "priority": row["priority"],
        "source": row["source"],
        "symbol": row["symbol"],
        "title": row["title"],
        "body_text": row["body_text"] or None,
        "payload": _json(row["payload_json"]),
        "link": _json(row["link_json"]),
        "action_required": bool(row["action_required"]),
        "telegram_forward": bool(row["telegram_forward"]),
        "telegram_sent": bool(row["telegram_sent"]),
        "telegram_error": row["telegram_error"],
        "dup_count": int(row["dup_count"]),
        "read": bool(row["read"]),
        "score": row["score"],
        "setup": row["setup"],
        "direction": row["direction"],
    }
    return item


def list_alerts(db_path: str | Path | None, *, kind: str | None = None,
                priority: str | None = None, unread: bool | None = None,
                escalated: bool | None = None, symbol: str | None = None,
                q: str | None = None, before_id: int | None = None,
                limit: int = 50) -> dict:
    path = Path(db_path) if db_path else default_db_path()
    if not path.exists():
        return {"items": [], "has_more": False, "count": 0}
    limit = max(1, min(int(limit), 200))
    clauses: list[str] = []
    params: list = []
    if kind:
        k = str(kind).strip().lower()
        if k not in KINDS:
            raise ValueError(f"unknown kind {kind!r}")
        clauses.append("kind = ?")
        params.append(k)
    if priority:
        p = str(priority).strip().upper()
        if p not in PRIORITIES:
            raise ValueError(f"unknown priority {priority!r}")
        clauses.append("priority = ?")
        params.append(p)
    if unread:
        clauses.append("read = 0")
    if escalated:
        clauses.append("telegram_forward = 1")
    if symbol:
        clauses.append("symbol LIKE ?")
        params.append(f"%{str(symbol).strip().upper()}%")
    if q:
        clauses.append("(title LIKE ? OR COALESCE(payload_json,'') LIKE ? OR COALESCE(body_text,'') LIKE ? OR symbol LIKE ?)")
        needle = f"%{q}%"
        params.extend([needle, needle, needle, needle])
    if before_id is not None:
        clauses.append("id < ?")
        params.append(int(before_id))
    where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    sql = f"SELECT * FROM alerts {where} ORDER BY id DESC LIMIT ?"
    params.append(limit + 1)
    try:
        with closing(connect(path, read_only=True)) as conn:
            rows = conn.execute(sql, params).fetchall()
    except sqlite3.Error as exc:
        logger.warning("[alerts] list failed: %s", exc)
        raise RuntimeError("alerts database unavailable") from exc
    has_more = len(rows) > limit
    items = [_row_to_item(r) for r in rows[:limit]]
    return {"items": items, "has_more": has_more, "count": len(items)}


def alerts_summary(db_path: str | Path | None) -> dict:
    default = {"total": 0, "unread": 0, "by_kind": {}, "unread_by_kind": {},
               "highest_unread_priority": None, "escalation_failed": 0, "latest_id": None}
    path = Path(db_path) if db_path else default_db_path()
    if not path.exists():
        return default
    try:
        with closing(connect(path, read_only=True)) as conn:
            total = conn.execute("SELECT COUNT(*) FROM alerts").fetchone()[0]
            latest = conn.execute("SELECT MAX(id) FROM alerts").fetchone()[0]
            unread = conn.execute("SELECT COUNT(*) FROM alerts WHERE read = 0").fetchone()[0]
            by_kind = {r["kind"]: int(r["n"]) for r in conn.execute(
                "SELECT kind, COUNT(*) AS n FROM alerts GROUP BY kind")}
            unread_by_kind = {r["kind"]: int(r["n"]) for r in conn.execute(
                "SELECT kind, COUNT(*) AS n FROM alerts WHERE read = 0 GROUP BY kind")}
            failed = conn.execute(
                "SELECT COUNT(*) FROM alerts WHERE telegram_forward = 1 AND telegram_sent = 0 "
                "AND telegram_error IS NOT NULL").fetchone()[0]
            rows = conn.execute(
                "SELECT DISTINCT priority FROM alerts WHERE read = 0").fetchall()
    except sqlite3.Error as exc:
        logger.warning("[alerts] summary failed: %s", exc)
        return default
    highest = None
    for row in rows:
        pr = row["priority"]
        if highest is None or _PRIORITY_RANK.get(pr, 99) < _PRIORITY_RANK.get(highest, 99):
            highest = pr
    return {"total": int(total), "unread": int(unread), "by_kind": by_kind,
            "unread_by_kind": unread_by_kind, "highest_unread_priority": highest,
            "escalation_failed": int(failed), "latest_id": int(latest) if latest else None}


def mark_read(db_path: str | Path, alert_id: int) -> bool:
    path = Path(db_path)
    if not path.exists():
        return False
    with closing(connect(path)) as conn:
        cur = conn.execute("UPDATE alerts SET read = 1 WHERE id = ?", (int(alert_id),))
        conn.commit()
        return cur.rowcount > 0


def mark_all_read(db_path: str | Path, kind: str | None = None) -> int:
    path = Path(db_path)
    if not path.exists():
        return 0
    with closing(connect(path)) as conn:
        if kind:
            k = str(kind).strip().lower()
            if k not in KINDS:
                raise ValueError(f"unknown kind {kind!r}")
            cur = conn.execute("UPDATE alerts SET read = 1 WHERE read = 0 AND kind = ?", (k,))
        else:
            cur = conn.execute("UPDATE alerts SET read = 1 WHERE read = 0")
        conn.commit()
        return int(cur.rowcount)


def ack_alerts(db_path: str | Path, ids: list[int]) -> int:
    path = Path(db_path)
    if not path.exists() or not ids:
        return 0
    clean = [int(i) for i in ids][:500]
    placeholders = ",".join("?" for _ in clean)
    with closing(connect(path)) as conn:
        cur = conn.execute(
            f"UPDATE alerts SET read = 1 WHERE id IN ({placeholders}) AND read = 0", clean)
        conn.commit()
        return int(cur.rowcount)


# ── Revamp queries: session, grouped by stock, stock timeline, activity ──

def _day_clause(date_str: str | None, clauses: list, params: list) -> str:
    if not date_str:
        return ""
    clauses.append("ts LIKE ?")
    params.append(f"{str(date_str)[:10]}%")
    return ""


def alerts_session(db_path: str | Path | None, date_str: str | None = None) -> dict:
    path = Path(db_path) if db_path else default_db_path()
    if not path.exists():
        return {"items": [], "count": 0}
    clauses = ["kind = 'session'"]
    params: list = []
    _day_clause(date_str, clauses, params)
    try:
        with closing(connect(path, read_only=True)) as conn:
            rows = conn.execute(
                f"SELECT * FROM alerts WHERE {' AND '.join(clauses)} ORDER BY ts ASC",
                params,
            ).fetchall()
    except sqlite3.Error as exc:
        logger.warning("[alerts] session query failed: %s", exc)
        return {"items": [], "count": 0}
    items = [_row_to_item(r) for r in rows]
    return {"items": items, "count": len(items)}


def alerts_grouped(db_path: str | Path | None, date_str: str | None = None,
                   kind: str | None = None, unread: bool = False) -> dict:
    """Per-symbol alert summary for a date/kind (excludes rows without symbol)."""
    path = Path(db_path) if db_path else default_db_path()
    if not path.exists():
        return {"groups": [], "count": 0}
    clauses = ["symbol IS NOT NULL", "symbol != ''"]
    params: list = []
    _day_clause(date_str, clauses, params)
    if kind:
        k = str(kind).strip().lower()
        if k not in KINDS:
            raise ValueError(f"unknown kind {kind!r}")
        clauses.append("kind = ?")
        params.append(k)
    if unread:
        clauses.append("read = 0")
    try:
        with closing(connect(path, read_only=True)) as conn:
            rows = conn.execute(
                "SELECT id, ts, kind, priority, symbol, title, read, score, setup "
                f"FROM alerts WHERE {' AND '.join(clauses)} ORDER BY ts ASC, id ASC",
                params,
            ).fetchall()
    except sqlite3.Error as exc:
        logger.warning("[alerts] grouped query failed: %s", exc)
        return {"groups": [], "count": 0}
    groups: dict[str, dict] = {}
    for row in rows:
        sym = str(row["symbol"])
        ts = row["ts"]
        priority = row["priority"]
        title = row["title"]
        score = row["score"]
        kind = row["kind"]
        setup = row["setup"]
        g = groups.setdefault(sym, {
            "symbol": sym, "count": 0, "unread": 0, "highest_priority": None,
            "first_ts": ts, "last_ts": ts, "latest_title": title,
            "latest_score": None, "first_score": None, "setups": [], "kinds": {},
            "latest_id": int(row["id"]), "latest_priority": priority,
        })
        g["count"] += 1
        if not row["read"]:
            g["unread"] += 1
        if g["highest_priority"] is None or _PRIORITY_RANK[priority] < _PRIORITY_RANK.get(g["highest_priority"], 99):
            g["highest_priority"] = priority
        g["first_ts"] = min(g["first_ts"], ts)
        if ts >= g["last_ts"]:
            g["last_ts"] = ts
            g["latest_title"] = title
            g["latest_id"] = int(row["id"])
            g["latest_priority"] = priority
        if score is not None:
            if g["first_score"] is None:
                g["first_score"] = score
            g["latest_score"] = score
        if setup and setup not in g["setups"]:
            g["setups"].append(setup)
        g["kinds"][kind] = g["kinds"].get(kind, 0) + 1
    out = sorted(groups.values(), key=lambda x: x["last_ts"], reverse=True)
    return {"groups": out, "count": len(out)}


def alerts_stock(db_path: str | Path | None, symbol: str, date_str: str | None = None,
                 kind: str | None = None) -> dict:
    path = Path(db_path) if db_path else default_db_path()
    symbol = str(symbol or "").strip().upper()
    if not path.exists():
        return {"symbol": symbol, "items": [], "count": 0}
    clauses = ["UPPER(symbol) = ?"]
    params: list = [symbol]
    _day_clause(date_str, clauses, params)
    if kind:
        k = str(kind).strip().lower()
        if k not in KINDS:
            raise ValueError(f"unknown kind {kind!r}")
        clauses.append("kind = ?")
        params.append(k)
    try:
        with closing(connect(path, read_only=True)) as conn:
            rows = conn.execute(
                f"SELECT * FROM alerts WHERE {' AND '.join(clauses)} ORDER BY ts ASC, id ASC",
                params,
            ).fetchall()
    except sqlite3.Error as exc:
        logger.warning("[alerts] stock query failed: %s", exc)
        return {"symbol": symbol, "items": [], "count": 0}
    items = [_row_to_item(r) for r in rows]
    return {"symbol": symbol, "items": items, "count": len(items)}


def alerts_activity(db_path: str | Path | None, date_str: str | None = None,
                    kind: str | None = None, bucket_minutes: int = 15) -> dict:
    """15-minute bucket × symbol alert activity for the intraday heatmap."""
    path = Path(db_path) if db_path else default_db_path()
    bucket_minutes = max(5, min(int(bucket_minutes), 60))
    if not path.exists():
        return {"bucket_minutes": bucket_minutes, "buckets": [], "series": [], "totals": []}
    clauses = ["symbol IS NOT NULL", "symbol != ''"]
    params: list = []
    _day_clause(date_str, clauses, params)
    if kind:
        k = str(kind).strip().lower()
        if k not in KINDS:
            raise ValueError(f"unknown kind {kind!r}")
        clauses.append("kind = ?")
        params.append(k)
    try:
        with closing(connect(path, read_only=True)) as conn:
            rows = conn.execute(
                f"SELECT symbol, priority, ts FROM alerts WHERE {' AND '.join(clauses)}",
                params,
            ).fetchall()
    except sqlite3.Error as exc:
        logger.warning("[alerts] activity query failed: %s", exc)
        return {"bucket_minutes": bucket_minutes, "buckets": [], "series": [], "totals": []}
    buckets_start, buckets_end = 9 * 60, 15 * 60 + 45       # 09:00 .. 15:45 IST
    bucket_list = list(range(buckets_start, buckets_end + 1, bucket_minutes))

    def _label(minutes: int) -> str:
        return f"{minutes // 60:02d}:{minutes % 60:02d}"

    labels = [_label(b) for b in bucket_list]
    per_symbol: dict[str, list[int]] = {}
    totals = [0] * len(bucket_list)
    for row in rows:
        ts = str(row["ts"])
        try:
            hh, mm = int(ts[11:13]), int(ts[14:16])
        except (ValueError, IndexError) as exc:
            logger.debug("[alerts] bad alert ts %r: %s", ts, exc)
            continue
        minute = hh * 60 + mm
        if minute < buckets_start or minute > buckets_end:
            continue
        idx = (minute - buckets_start) // bucket_minutes
        if idx >= len(bucket_list):
            idx = len(bucket_list) - 1
        series = per_symbol.setdefault(str(row["symbol"]), [0] * len(bucket_list))
        series[idx] += 1
        totals[idx] += 1
    out_series = [{"symbol": sym, "counts": counts, "total": sum(counts)}
                  for sym, counts in per_symbol.items()]
    out_series.sort(key=lambda x: x["total"], reverse=True)
    return {"bucket_minutes": bucket_minutes, "buckets": labels,
            "series": out_series, "totals": totals}


# ── Maintenance / migration ──────────────────────────────────────────────

def _payload_has_structured(payload: dict | None) -> bool:
    return bool(isinstance(payload, dict) and isinstance(payload.get("structured"), dict))


def backfill_structured_payloads(db_path: str | Path, *, limit: int | None = None) -> int:
    """Convert legacy text-only alert rows into the structured v2 payload."""
    path = Path(db_path)
    if not path.exists():
        return 0
    updated = 0
    with closing(connect(path)) as conn:
        rows = conn.execute(
            "SELECT id, symbol, priority, body_text, body_html, payload_json FROM alerts "
            "WHERE COALESCE(body_text,'') != '' OR COALESCE(body_html,'') != '' "
            "ORDER BY id ASC"
        ).fetchall()
        for row in rows:
            if limit is not None and updated >= limit:
                break
            payload = {}
            if row["payload_json"]:
                try:
                    parsed = json.loads(row["payload_json"])
                    if isinstance(parsed, dict):
                        payload = parsed
                except (TypeError, ValueError):
                    payload = {}
            if _payload_has_structured(payload):
                continue
            text = row["body_text"] or html_to_text(row["body_html"] or "")
            if not text.strip():
                continue
            structured = build_structured(text, symbol=row["symbol"], priority=row["priority"])
            payload["schema_version"] = 2
            payload["structured"] = structured
            conn.execute("UPDATE alerts SET payload_json = ? WHERE id = ?",
                         (json.dumps(payload), int(row["id"])))
            updated += 1
        conn.commit()
    return updated


def clear_legacy_text(db_path: str | Path, *, only_structured: bool = True) -> int:
    """Drop persisted rendered text from legacy rows (after backfill)."""
    path = Path(db_path)
    if not path.exists():
        return 0
    cleared = 0
    with closing(connect(path)) as conn:
        rows = conn.execute(
            "SELECT id, payload_json FROM alerts "
            "WHERE COALESCE(body_text,'') != '' OR body_html IS NOT NULL"
        ).fetchall()
        for row in rows:
            if only_structured:
                payload = None
                if row["payload_json"]:
                    try:
                        payload = json.loads(row["payload_json"])
                    except (TypeError, ValueError):
                        payload = None
                if not _payload_has_structured(payload):
                    continue
            conn.execute("UPDATE alerts SET body_text = '', body_html = NULL WHERE id = ?",
                         (int(row["id"]),))
            cleared += 1
        conn.commit()
    return cleared


def purge_old_alerts(db_path: str | Path, *, retention_days: int = 90,
                     system_retention_days: int = 180,
                     now: datetime | None = None, dry_run: bool = False) -> int:
    """Delete alerts past retention (shorter for trading alerts, longer for system)."""
    path = Path(db_path)
    if not path.exists():
        return 0
    now = now or datetime.now(IST)
    trade_cutoff = (now - timedelta(days=max(1, int(retention_days)))).astimezone(IST).isoformat(timespec="seconds")
    system_cutoff = (now - timedelta(days=max(1, int(system_retention_days)))).astimezone(IST).isoformat(timespec="seconds")
    with closing(connect(path)) as conn:
        trade_count = conn.execute(
            "SELECT COUNT(*) FROM alerts WHERE kind != 'system' AND ts < ?", (trade_cutoff,)
        ).fetchone()[0]
        system_count = conn.execute(
            "SELECT COUNT(*) FROM alerts WHERE kind = 'system' AND ts < ?", (system_cutoff,)
        ).fetchone()[0]
        total = int(trade_count) + int(system_count)
        if not dry_run and total:
            conn.execute("DELETE FROM alerts WHERE kind != 'system' AND ts < ?", (trade_cutoff,))
            conn.execute("DELETE FROM alerts WHERE kind = 'system' AND ts < ?", (system_cutoff,))
            conn.commit()
    return total


def vacuum_db(db_path: str | Path) -> None:
    path = Path(db_path)
    if not path.exists():
        return
    with closing(connect(path)) as conn:
        conn.execute("VACUUM")
