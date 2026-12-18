"""Read models for the operator UI (UI-0).

Everything here is read-only: Redis hashes, parquet files, SQLite (read-only),
manifests on disk and whitelisted journald tails. Writes live in
``config_service`` / the ``paper:commands`` stream.
"""
from __future__ import annotations

import json
import os
import re
import sqlite3
import subprocess
import threading
import time
from contextlib import closing
from dataclasses import asdict
from datetime import date, datetime, time as dtime
from functools import lru_cache
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import pandas as pd

import common.constants as constant
from lib.logging_util import get_logger
from lib.alerts import (
    alerts_activity,
    alerts_grouped,
    alerts_session,
    alerts_stock,
    alerts_summary,
    connect as alerts_connect,
    default_db_path as alerts_db_path,
    get_preferences as get_alert_preferences,
    html_to_text,
    list_alerts,
)
from lib.daily_info import list_daily_dates, load_daily_info
from lib.fno.option_math import daily_expected_move, expected_move_sigma
from lib import live_quotes, market_hours, score_index, sector_rrg
from lib.pulse import (
    day_snapshots as pulse_day_snapshots,
    get_snapshot as pulse_get_snapshot,
    latest_meta as pulse_latest_meta,
    latest_snapshot as pulse_latest_snapshot,
)
from services.paper_trading.models import (
    ACCOUNT_KEY,
    POSITIONS_OPEN_KEY,
    PaperAccount,
)
from services.ui.settings import ALLOWED_LOG_UNITS, CORE_REGISTRY_SERVICES, Settings

logger = get_logger("ui-read")

IST_TZ = ZoneInfo("Asia/Kolkata")
MARKET_OPEN = dtime(9, 15)
MARKET_CLOSE = dtime(15, 30)
SCHEMA_VERSION = 1

_TOKEN_PATTERNS = (
    re.compile(r"bot\d+:[A-Za-z0-9_-]+"),
    re.compile(r"(?i)bearer\s+[A-Za-z0-9._-]+"),
)


def _now(now: datetime | None) -> datetime:
    return now if now is not None else datetime.now(IST_TZ)


def _f(value) -> float | None:
    if value in (None, ""):
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _i(value) -> int | None:
    if value in (None, ""):
        return None
    try:
        return int(float(value))
    except (TypeError, ValueError):
        return None


@lru_cache(maxsize=64)
def _trading_day_cached(day_iso: str) -> bool:
    day = date.fromisoformat(day_iso)
    try:
        from common.market_calendar import is_trading_day
        return bool(is_trading_day(day))
    except Exception as exc:
        logger.debug("[ui-read] calendar unavailable (%s) — weekday fallback", exc)
        return day.weekday() < 5


def session_state(now: datetime | None = None, trading_day: bool | None = None) -> dict:
    now = _now(now)
    day = now.date()
    if trading_day is None:
        trading_day = _trading_day_cached(day.isoformat())
    clock = now.time()
    if not trading_day:
        phase = "closed"
    elif clock < MARKET_OPEN:
        phase = "pre_open"
    elif clock <= MARKET_CLOSE:
        phase = "open"
    else:
        phase = "post_close"
    return {
        "phase": phase,
        "trading_day": bool(trading_day),
        "date": day.isoformat(),
        "time_ist": now.isoformat(timespec="seconds"),
    }


def _age_s(raw, now_ts: float) -> float | None:
    try:
        return max(0.0, now_ts - float(raw))
    except (TypeError, ValueError):
        return None


def _iv_pct(value) -> float | None:
    v = _f(value)
    if v is None:
        return None
    if 0 < v <= 1:
        v *= 100.0
    return round(v, 2)


def _ivp_normalize(value) -> float | None:
    v = _f(value)
    if v is None:
        return None
    if v <= 1:
        v *= 100.0
    return round(v, 1)


def _ivp_label(ivp: float | None) -> str | None:
    if ivp is None:
        return None
    if ivp < 10:
        return "VERY_LOW"
    if ivp < 20:
        return "LOW"
    if ivp > 85:
        return "VERY_HIGH"
    if ivp > 70:
        return "HIGH"
    return "NORMAL"


def _vix_regime(vix: float | None) -> str:
    if vix is None:
        return "UNKNOWN"
    if vix < 13:
        return "CALM"
    if vix < 18:
        return "NORMAL"
    if vix < 25:
        return "ELEVATED"
    return "PANIC"


def _india_vix(redis, now: datetime) -> dict | None:
    try:
        tick = redis.hgetall("data:tick:INDIA_VIX") or {}
    except Exception as exc:
        logger.debug("[ui-read] india vix read failed: %s", exc)
        return None
    spot = _f(tick.get("last_price"))
    if spot is None:
        return None
    prev_close = _f(tick.get("close"))
    change = _f(tick.get("change"))
    if change is None and prev_close:
        change = round((spot - prev_close) / prev_close * 100.0, 3)
    age = _age_s(tick.get("timestamp"), now.timestamp())
    return {
        "symbol": "INDIA_VIX", "spot": spot,
        "change_pct": round(change, 3) if change is not None else None,
        "prev_close": prev_close,
        "regime": _vix_regime(spot),
        "age_s": round(age, 1) if age is not None else None,
    }


def _indices(redis, session: dict, now: datetime) -> list[dict]:
    now_ts = now.timestamp()
    today = session["date"]
    out: list[dict] = []
    for symbol in constant.LIVE_OPTIONS_INDICES:
        try:
            agg = redis.hgetall(f"data:options_agg:{symbol}") or {}
            tick = redis.hgetall(f"data:tick:{symbol}") or {}
            futures = redis.hgetall(f"data:futures_live:{symbol}") or {}
            gex = redis.hgetall(f"data:gex_state:{symbol}") or {}
        except Exception as exc:
            logger.warning("[ui-read] index read failed for %s: %s", symbol, exc)
            out.append({"symbol": symbol, "dq": "ERROR", "error": "redis read failed"})
            continue
        expiry = str(agg.get("expiry") or "")[:10]
        age = _age_s(agg.get("last_updated"), now_ts)
        spot = _f(tick.get("last_price"))
        prev_close = _f(tick.get("close"))
        change = _f(tick.get("change"))
        if change is None and spot is not None and prev_close:
            change = round((spot - prev_close) / prev_close * 100.0, 3)
        keyed_fields = 0
        if expiry:
            try:
                keyed_fields = int(redis.hlen(f"data:options_live:{symbol}:{expiry}") or 0)
            except Exception as exc:
                logger.debug("[ui-read] hlen failed for %s: %s", symbol, exc)
        chain_ok = bool(expiry) and expiry >= today
        if not session["trading_day"]:
            dq = "CLOSED"
        elif session["phase"] != "open":
            dq = "OK" if chain_ok else "STALE"
        elif not chain_ok:
            dq = "STALE"
        elif age is None or age > 10 or keyed_fields <= 0:
            dq = "DEGRADED"
        else:
            dq = "OK"
        dte_business = _i(agg.get("dte_business"))
        straddle = _f(agg.get("atm_straddle_premium"))
        sigma = expected_move_sigma(straddle) if straddle else None
        exp_move_1d = daily_expected_move(straddle, dte_business) if straddle else None
        fut_ltp = _f(futures.get("current_ltp"))
        if fut_ltp is None:
            fut_ltp = _f(agg.get("future_price"))
        basis = round(fut_ltp - spot, 2) if (fut_ltp is not None and spot is not None) else None
        pcr_raw = _f(agg.get("live_pcr"))
        pcr = round(pcr_raw, 3) if (pcr_raw is not None and pcr_raw > 0) else None
        ivp = _ivp_normalize(agg.get("atm_iv_percentile"))
        out.append({
            "symbol": symbol,
            "spot": spot,
            "change_pct": round(change, 3) if change is not None else None,
            "expiry": expiry,
            "dte_business": dte_business,
            "dte_calendar": _i(agg.get("dte_calendar")),
            "atm_strike": _f(agg.get("atm_strike")),
            "straddle": straddle,
            "atm_iv": _iv_pct(agg.get("atm_iv")),
            "atm_iv_ce": _iv_pct(agg.get("atm_iv_ce")),
            "atm_iv_pe": _iv_pct(agg.get("atm_iv_pe")),
            "ivp": ivp,
            "ivp_label": _ivp_label(ivp),
            "iv_skew": round(_f(agg.get("iv_skew")), 2) if _f(agg.get("iv_skew")) is not None else None,
            "live_pcr": pcr_raw,
            "pcr": pcr,
            "max_pain": _f(agg.get("max_pain_strike")),
            "max_oi_ce_strike": _f(agg.get("max_oi_ce_strike")),
            "max_oi_pe_strike": _f(agg.get("max_oi_pe_strike")),
            "exp_move_1d": round(exp_move_1d, 2) if exp_move_1d else None,
            "exp_move_sigma": round(sigma, 2) if sigma else None,
            "exp_move_low": round(spot - sigma, 2) if (sigma and spot is not None) else None,
            "exp_move_high": round(spot + sigma, 2) if (sigma and spot is not None) else None,
            "future_ltp": round(fut_ltp, 2) if fut_ltp is not None else None,
            "basis": basis,
            "gex_total": _f(gex.get("gex_total")),
            "gex_regime": str(gex.get("gex_regime") or "").upper() or None,
            "gex_flip_level": _f(gex.get("gex_flip_level")),
            "agg_age_s": round(age, 1) if age is not None else None,
            "chain_ok": chain_ok,
            "keyed_fields": keyed_fields,
            "dq": dq,
        })
    return out


def _scan_keys(redis, pattern: str) -> list[str]:
    client = getattr(redis, "_client", None)
    if client is not None and hasattr(client, "scan_iter"):
        return list(client.scan_iter(pattern))
    keys = getattr(redis, "keys", None)
    if callable(keys):
        return list(keys(pattern))
    return []


def _services(redis, now: datetime) -> list[dict]:
    now_ts = now.timestamp()
    entries: list[dict] = []
    seen: set[str] = set()
    try:
        keys = sorted(_scan_keys(redis, "service:registry:*"))
    except Exception as exc:
        logger.warning("[ui-read] registry scan failed: %s", exc)
        keys = []
    for key in keys:
        name = key.split("service:registry:", 1)[-1]
        try:
            mapping = redis.hgetall(key) or {}
        except Exception as exc:
            logger.debug("[ui-read] registry read failed for %s: %s", key, exc)
            continue
        status = mapping.get("status", "unknown")
        age = _age_s(mapping.get("last_heartbeat"), now_ts)
        seen.add(name.split(":", 1)[0])
        entries.append({
            "name": name,
            "status": status,
            "age_s": round(age, 1) if age is not None else None,
            "version": mapping.get("version"),
            "commit": mapping.get("commit"),
            "ok": status in ("healthy", "starting", "idle") and (age is None or age < 120),
        })
    for core in CORE_REGISTRY_SERVICES:
        if core not in seen:
            entries.append({"name": core, "status": "missing", "age_s": None,
                            "version": None, "commit": None, "ok": False})
    entries.sort(key=lambda item: item["name"])
    return entries


def _account(redis) -> dict:
    raw = redis.hgetall(ACCOUNT_KEY) or {}
    return asdict(PaperAccount.from_redis_mapping(raw))


def _load_open_positions(redis) -> list[dict]:
    raw = redis.hgetall(POSITIONS_OPEN_KEY) or {}
    positions: list[dict] = []
    for pid, payload in raw.items():
        try:
            data = json.loads(payload)
        except (ValueError, TypeError) as exc:
            logger.warning("[ui-read] malformed open position %s: %s", pid, exc)
            continue
        data.setdefault("position_id", pid)
        positions.append(data)
    return positions


def _position_unrealized(pos: dict) -> float | None:
    legs = pos.get("legs") or []
    try:
        lots = int(legs[0].get("lots") or 0) if legs else 0
        qty = int(pos.get("lot_size") or 0) * lots
        if not qty or pos.get("entry_credit") is None:
            return None
        debit_units = sum(
            (float(leg.get("current_premium") or 0.0) if leg.get("side") == "SELL"
             else -float(leg.get("current_premium") or 0.0))
            for leg in legs
        )
        return round(float(pos["entry_credit"]) - debit_units * qty, 2)
    except (KeyError, TypeError, ValueError) as exc:
        logger.debug("[ui-read] unrealized calc failed for %s: %s", pos.get("position_id"), exc)
        return None


def get_positions(redis, settings: Settings, now: datetime | None = None) -> dict:
    now = _now(now)
    now_ts = now.timestamp()
    positions = _load_open_positions(redis)
    agg_expiry_cache: dict[str, str] = {}
    live_cache: dict[tuple[str, str], dict] = {}
    for pos in positions:
        symbol = str(pos.get("symbol") or "")
        expiry = str(pos.get("expiry") or "")[:10]
        if symbol not in agg_expiry_cache:
            try:
                agg_expiry_cache[symbol] = str(
                    redis.hget(f"data:options_agg:{symbol}", "expiry") or ""
                )[:10]
            except Exception as exc:
                logger.debug("[ui-read] agg expiry read failed for %s: %s", symbol, exc)
                agg_expiry_cache[symbol] = ""
        chain_expiry = agg_expiry_cache[symbol]
        pos["chain_expiry"] = chain_expiry
        pos["chain_matches"] = bool(expiry) and expiry == chain_expiry
        cache_key = (symbol, expiry)
        if cache_key not in live_cache:
            try:
                live_cache[cache_key] = (
                    redis.hgetall(f"data:options_live:{symbol}:{expiry}") if expiry else {}
                )
            except Exception as exc:
                logger.debug("[ui-read] options_live read failed for %s: %s", symbol, exc)
                live_cache[cache_key] = {}
        live = live_cache[cache_key] or {}
        for leg in pos.get("legs", []):
            field = f"{float(leg.get('strike') or 0)}_{leg.get('option_type', '')}"
            tick = None
            raw_tick = live.get(field)
            if raw_tick:
                try:
                    tick = json.loads(raw_tick)
                except (ValueError, TypeError) as exc:
                    logger.debug("[ui-read] bad tick %s %s: %s", symbol, field, exc)
            if tick is None:
                leg["live_found"] = False
                continue
            leg["live_found"] = True
            leg["bid"] = tick.get("bid")
            leg["ask"] = tick.get("ask")
            leg["bid_qty1"] = tick.get("bid_qty1")
            leg["ask_qty1"] = tick.get("ask_qty1")
            recv = _f(tick.get("recv_ts"))
            leg["quote_age_s"] = round(max(0.0, now_ts - recv), 1) if recv is not None else None
        pos["unrealized_est"] = _position_unrealized(pos)
    return {
        "schema_version": SCHEMA_VERSION,
        "as_of": now.isoformat(timespec="seconds"),
        "count": len(positions),
        "positions": positions,
    }


def _json_safe(value: Any) -> Any:
    if value is None:
        return None
    if hasattr(value, "item"):
        try:
            value = value.item()
        except (ValueError, TypeError):
            return str(value)
    if isinstance(value, float) and value != value:
        return None
    if isinstance(value, (pd.Timestamp, datetime)):
        return value.isoformat()
    return value


def _validate_day(date_str: str | None, now: datetime | None = None) -> str:
    if not date_str:
        return _now(now).date().isoformat()
    return date.fromisoformat(str(date_str)[:10]).isoformat()


def get_decisions(settings: Settings, date_str: str | None = None, *,
                  limit: int = 100, action: str | None = None,
                  reason: str | None = None, symbol: str | None = None,
                  strategy: str | None = None) -> dict:
    day = _validate_day(date_str)
    limit = max(1, min(int(limit), 1000))
    path = Path(settings.data_dir) / "paper_decisions" / day / "decisions.parquet"
    if not path.exists():
        return {"schema_version": SCHEMA_VERSION, "date": day, "missing": True,
                "count": 0, "items": []}
    try:
        frame = pd.read_parquet(path)
    except Exception as exc:
        logger.error("[ui-read] decisions read failed (%s): %s", path, exc)
        raise RuntimeError("decisions file unreadable") from exc
    if action:
        frame = frame[frame["action"] == action]
    if reason:
        frame = frame[frame["reason"] == reason]
    if symbol:
        frame = frame[frame["symbol"] == symbol]
    if strategy:
        frame = frame[frame["strategy"] == strategy]
    if "ts" in frame.columns:
        frame = frame.sort_values("ts")
    frame = frame.tail(limit)
    rows = []
    for row in frame.to_dict("records"):
        clean = {k: _json_safe(v) for k, v in row.items()}
        detail_raw = clean.pop("detail_json", None)
        clean.pop("config_versions", None)
        clean["has_detail"] = isinstance(detail_raw, str) and bool(detail_raw)
        if not clean.get("decision_id"):
            clean["decision_id"] = None
        rows.append(clean)
    rows.reverse()
    return {"schema_version": SCHEMA_VERSION, "date": day, "missing": False,
            "count": len(rows), "items": rows}


def get_decision_detail(settings: Settings, date_str: str, decision_id: str) -> dict | None:
    """One decision row + its parsed DecisionTrace (None for legacy rows)."""
    day = _validate_day(date_str)
    path = Path(settings.data_dir) / "paper_decisions" / day / "decisions.parquet"
    if not path.exists():
        return None
    try:
        frame = pd.read_parquet(path)
    except Exception as exc:
        logger.error("[ui-read] decisions read failed (%s): %s", path, exc)
        raise RuntimeError("decisions file unreadable") from exc
    if "decision_id" not in frame.columns:
        return None
    match = frame[frame["decision_id"] == decision_id]
    if match.empty:
        return None
    clean = {k: _json_safe(v) for k, v in match.iloc[-1].to_dict().items()}
    detail_raw = clean.pop("detail_json", None)
    clean.pop("config_versions", None)
    detail = None
    if isinstance(detail_raw, str) and detail_raw:
        try:
            detail = json.loads(detail_raw)
        except ValueError as exc:
            logger.warning("[ui-read] detail_json unparseable for %s: %s", decision_id, exc)
    clean["has_detail"] = isinstance(detail, dict)
    return {"schema_version": SCHEMA_VERSION, "date": day, "item": clean, "detail": detail}


def get_rejections(redis, date_str: str | None = None,
                   now: datetime | None = None) -> dict:
    day = _validate_day(date_str, now)
    try:
        raw = redis.hgetall(f"paper:rejections:{day}") or {}
    except Exception as exc:
        logger.warning("[ui-read] rejections read failed: %s", exc)
        raw = {}
    items = []
    for field, count in raw.items():
        c = _i(count)
        if c is None:
            continue
        parts = str(field).split(":")
        items.append({
            "field": field,
            "symbol": parts[0] if len(parts) > 0 else "",
            "strategy": parts[1] if len(parts) > 1 else "",
            "reason": ":".join(parts[2:]) if len(parts) > 2 else "",
            "count": c,
        })
    items.sort(key=lambda item: item["count"], reverse=True)
    return {"schema_version": SCHEMA_VERSION, "date": day,
            "total": sum(item["count"] for item in items), "items": items}


def get_trades(settings: Settings, limit: int = 100, symbol: str | None = None,
               strategy: str | None = None, from_ts: float | None = None,
               to_ts: float | None = None) -> dict:
    limit = max(1, min(int(limit), 1000))
    path = Path(settings.data_dir) / "paper_trades.db"
    if not path.exists():
        return {"schema_version": SCHEMA_VERSION, "missing": True, "count": 0, "items": []}
    clauses = []
    params: list[Any] = []
    if symbol:
        clauses.append("symbol = ?")
        params.append(symbol)
    if strategy:
        clauses.append("strategy = ?")
        params.append(strategy)
    if from_ts is not None:
        clauses.append("COALESCE(exit_ts, entry_ts) >= ?")
        params.append(float(from_ts))
    if to_ts is not None:
        clauses.append("COALESCE(exit_ts, entry_ts) <= ?")
        params.append(float(to_ts))
    where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    query = (f"SELECT * FROM trades {where} "
             "ORDER BY COALESCE(exit_ts, entry_ts) DESC LIMIT ?")
    params.append(limit)
    uri = f"file:{path.resolve().as_posix()}?mode=ro"
    try:
        with closing(sqlite3.connect(uri, uri=True)) as conn:
            conn.row_factory = sqlite3.Row
            rows = [dict(row) for row in conn.execute(query, params).fetchall()]
    except sqlite3.Error as exc:
        logger.error("[ui-read] ledger read failed: %s", exc)
        raise RuntimeError("trade ledger unreadable") from exc
    for row in rows:
        try:
            row["legs"] = json.loads(row.get("legs_json") or "[]")
        except (ValueError, TypeError):
            row["legs"] = []
        for key in ("entry_ts", "exit_ts"):
            value = row.get(key)
            if value is not None:
                try:
                    row[f"{key[:-3]}_iso"] = datetime.fromtimestamp(
                        float(value), IST_TZ).isoformat(timespec="seconds")
                except (TypeError, ValueError, OSError):
                    row[f"{key[:-3]}_iso"] = None
    return {"schema_version": SCHEMA_VERSION, "missing": False,
            "count": len(rows), "items": rows}


def _timers_state(timeout: float = 6.0) -> dict:
    """Research timers from systemd (JSON output); never raises."""
    try:
        proc = subprocess.run(
            ["systemctl", "list-timers", "research-*", "--all", "--no-pager", "-o", "json"],
            capture_output=True, text=True, timeout=timeout,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        logger.debug("[ui-read] timers unavailable: %s", exc)
        return {"items": [], "error": str(exc)[:120]}
    if proc.returncode != 0:
        return {"items": [], "error": (proc.stderr or "systemctl failed").strip()[:120]}
    try:
        raw = json.loads(proc.stdout or "[]")
    except ValueError as exc:
        logger.debug("[ui-read] invalid timers json: %s", exc)
        return {"items": [], "error": "invalid timer json"}

    def _iso(us) -> str | None:
        try:
            value = int(us)
        except (TypeError, ValueError):
            return None
        if value <= 0:
            return None
        try:
            return datetime.fromtimestamp(value / 1e6, IST_TZ).isoformat(timespec="seconds")
        except (ValueError, OSError, OverflowError):
            return None

    items = []
    for t in raw if isinstance(raw, list) else []:
        if not isinstance(t, dict):
            continue
        items.append({"unit": t.get("unit"), "activates": t.get("activates"),
                      "next": _iso(t.get("next")), "last": _iso(t.get("last"))})
    items.sort(key=lambda item: str(item.get("unit")))
    return {"items": items, "error": None}


def get_ops_state(settings: Settings, now: datetime | None = None) -> dict:
    now = _now(now)
    today = now.date().isoformat()
    data_dir = Path(settings.data_dir)

    capture: dict = {"date": today, "present": False}
    manifest_path = data_dir / "options_history" / "eod" / today / "manifest.json"
    if manifest_path.exists():
        try:
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            rows = manifest.get("rows") or {}
            capture.update({
                "present": True,
                "files": manifest.get("files"),
                "chain_keys": sum(1 for k in rows if str(k).startswith("chain:")),
                "snapshots_taken": manifest.get("snapshots_taken"),
                "expected_snapshots": manifest.get("expected_snapshots"),
            })
        except (OSError, ValueError) as exc:
            logger.warning("[ui-read] capture manifest unreadable: %s", exc)
            capture["error"] = "manifest unreadable"

    archive_root = data_dir / "archive" / "options_history"
    manifests = sorted(archive_root.glob("*/*.manifest.json")) if archive_root.exists() else []
    latest_archive = None
    if manifests:
        try:
            latest = json.loads(manifests[-1].read_text(encoding="utf-8"))
            latest_archive = {"day": latest.get("day"), "files": len(latest.get("files", []))}
        except (OSError, ValueError) as exc:
            logger.debug("[ui-read] archive manifest unreadable: %s", exc)
            latest_archive = {"day": manifests[-1].name, "files": None}

    shadow_path = data_dir / "shadow" / "s_a.parquet"
    shadow: dict = {"present": shadow_path.exists()}
    if shadow_path.exists():
        try:
            import pyarrow.parquet as pq
            shadow["rows"] = int(pq.ParquetFile(shadow_path).metadata.num_rows)
            shadow["modified"] = datetime.fromtimestamp(
                shadow_path.stat().st_mtime, IST_TZ).isoformat(timespec="seconds")
        except Exception as exc:
            logger.debug("[ui-read] shadow ledger unreadable: %s", exc)

    return {
        "schema_version": SCHEMA_VERSION,
        "capture": capture,
        "archive": {"count": len(manifests), "latest": latest_archive},
        "shadow": shadow,
        "backup_target_configured": bool(os.environ.get("BACKUP_TARGET")),
        "timers": _timers_state(),
    }


def scrub_log(text: str) -> str:
    for pattern in _TOKEN_PATTERNS:
        text = pattern.sub("[redacted]", text)
    return text


def get_logs(unit: str, lines: int = 200) -> dict:
    if unit not in ALLOWED_LOG_UNITS:
        raise ValueError(f"unit {unit!r} is not in the log allowlist")
    lines = max(10, min(int(lines), 500))
    try:
        proc = subprocess.run(
            ["journalctl", "-u", unit, "-n", str(lines), "--no-pager", "-o", "short-iso"],
            capture_output=True, text=True, timeout=10,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise RuntimeError(f"journalctl failed: {exc}") from exc
    if proc.returncode != 0:
        raise RuntimeError((proc.stderr or "journalctl failed").strip()[:300])
    return {"schema_version": SCHEMA_VERSION, "unit": unit, "lines": lines,
            "text": scrub_log(proc.stdout)}


def get_overview(redis, settings: Settings, now: datetime | None = None) -> dict:
    now = _now(now)
    session = session_state(now)
    indices = _indices(redis, session, now)
    services = _services(redis, now)
    try:
        account = _account(redis)
    except Exception as exc:
        logger.warning("[ui-read] account read failed: %s", exc)
        account = {}
    try:
        positions = get_positions(redis, settings, now)["positions"]
    except Exception as exc:
        logger.warning("[ui-read] positions read failed: %s", exc)
        positions = []
    open_r = 0.0
    for pos in positions:
        if pos.get("risk_unit"):
            try:
                open_r += float(pos.get("r_multiple") or 0.0)
            except (TypeError, ValueError) as exc:
                logger.debug("[ui-read] bad r_multiple: %s", exc)
    if account:
        account["open_r_used"] = round(open_r, 4)
    try:
        alerts = get_decisions(settings, date_str=session["date"], limit=15)["items"]
    except Exception as exc:
        logger.warning("[ui-read] alerts unavailable: %s", exc)
        alerts = []
    try:
        entry_gate = str(redis.get("paper:entry_gate") or "OPEN")
    except Exception as exc:
        logger.debug("[ui-read] entry gate read failed: %s", exc)
        entry_gate = "UNKNOWN"
    deployed_sha = next((s.get("commit") for s in services if s.get("commit")), None)
    if not deployed_sha:
        deployed_sha = settings.commit
    ops = get_ops_state(settings, now)
    try:
        alert_db = alerts_db_path(settings.data_dir)
        alert_summary = alerts_summary(alert_db)
        latest_items = list_alerts(alert_db, limit=1)["items"]
        if latest_items:
            top = latest_items[0]
            alert_summary["latest"] = {k: top.get(k) for k in
                                       ("id", "title", "kind", "priority", "symbol", "ts", "payload")}
    except Exception as exc:
        logger.warning("[ui-read] alert summary failed: %s", exc)
        alert_summary = {"total": 0, "unread": 0, "by_kind": {}, "unread_by_kind": {},
                         "highest_unread_priority": None, "escalation_failed": 0,
                         "latest_id": None}
    return {
        "schema_version": SCHEMA_VERSION,
        "as_of": now.isoformat(timespec="seconds"),
        "session": {**session, "deployed_sha": deployed_sha},
        "indices": indices,
        "india_vix": _india_vix(redis, now),
        "services": services,
        "account": account,
        "positions": positions,
        "alerts": alerts,
        "alert_summary": alert_summary,
        "pulse_meta": pulse_latest_meta(settings.data_dir),
        "entry_gate": entry_gate,
        "ops": ops,
    }


def build_snapshot(redis, settings: Settings, now: datetime | None = None) -> dict:
    now = _now(now)
    return {
        "overview": get_overview(redis, settings, now),
        "positions": get_positions(redis, settings, now),
    }


def get_market_snapshot(redis, settings: Settings, symbol: str,
                        now: datetime | None = None) -> dict:
    """Live chain ladder for one index from the expiry-keyed options_live hash."""
    symbol = str(symbol or "").upper()
    if symbol not in constant.LIVE_OPTIONS_INDICES:
        raise ValueError(f"unknown symbol {symbol!r}")
    now = _now(now)
    now_ts = now.timestamp()
    agg = redis.hgetall(f"data:options_agg:{symbol}") or {}
    tick = redis.hgetall(f"data:tick:{symbol}") or {}
    futures = redis.hgetall(f"data:futures_live:{symbol}") or {}
    gex = redis.hgetall(f"data:gex_state:{symbol}") or {}
    expiry = str(agg.get("expiry") or "")[:10]
    live = redis.hgetall(f"data:options_live:{symbol}:{expiry}") if expiry else {}

    strikes: dict[float, dict] = {}
    for field, raw in (live or {}).items():
        if "_" not in str(field):
            continue
        try:
            strike_str, option_type = str(field).rsplit("_", 1)
            strike = float(strike_str)
            tick_data = json.loads(raw) if isinstance(raw, str) else raw
        except (ValueError, TypeError) as exc:
            logger.debug("[ui-read] bad chain row %s %s: %s", symbol, field, exc)
            continue
        if option_type not in ("CE", "PE") or not isinstance(tick_data, dict):
            continue
        bid = _f(tick_data.get("bid"))
        ask = _f(tick_data.get("ask"))
        two_sided = bool(bid and ask and ask >= bid)
        mid = round((bid + ask) / 2.0, 2) if two_sided else None
        recv = _f(tick_data.get("recv_ts"))
        row = {
            "ltp": _f(tick_data.get("ltp")),
            "bid": bid, "ask": ask, "mid": mid,
            "spread_ticks": round((ask - bid) / 0.05, 1) if two_sided else None,
            "quote_age_s": round(max(0.0, now_ts - recv), 1) if recv is not None else None,
            "bid_qty1": tick_data.get("bid_qty1"),
            "ask_qty1": tick_data.get("ask_qty1"),
            "oi": _f(tick_data.get("oi")),
            "open_oi": _f(tick_data.get("open_oi")),
            "prev_oi": _f(tick_data.get("prev_oi")),
            "has_oi": bool(tick_data.get("has_oi", True)),
            "volume": _f(tick_data.get("volume")),
            "iv": _f(tick_data.get("iv")),
            "delta": _f(tick_data.get("delta")),
            "gamma": _f(tick_data.get("gamma")),
            "theta": _f(tick_data.get("theta")),
            "vega": _f(tick_data.get("vega")),
        }
        oi0, oi1 = row["open_oi"], row["oi"]
        row["oi_change"] = round(oi1 - oi0, 2) if (oi0 is not None and oi1 is not None) else None
        strikes.setdefault(strike, {"strike": strike, "ce": None, "pe": None})[
            option_type.lower()] = row

    atm = _f(agg.get("atm_strike"))
    ladder = []
    for strike in sorted(strikes):
        item = strikes[strike]
        item["is_atm"] = bool(atm is not None and abs(strike - atm) < 1e-6)
        item["atm_distance"] = round(strike - atm, 2) if atm is not None else None
        ladder.append(item)

    spot = _f(tick.get("last_price"))
    prev_close = _f(tick.get("close"))
    change_pct = _f(tick.get("change"))
    if change_pct is None and spot is not None and prev_close:
        change_pct = round((spot - prev_close) / prev_close * 100.0, 3)
    fut_ltp = _f(futures.get("current_ltp"))
    basis = round(fut_ltp - spot, 2) if (fut_ltp is not None and spot is not None) else None
    snapshot = {
        "symbol": symbol, "expiry": expiry,
        "spot": spot, "change_pct": change_pct,
        "future_ltp": fut_ltp, "basis": basis,
        "dte_business": _i(agg.get("dte_business")),
        "atm_strike": atm,
        "atm_straddle": _f(agg.get("atm_straddle_premium")),
        "atm_iv": _f(agg.get("atm_iv")),
        "live_pcr": _f(agg.get("live_pcr")),
        "max_pain": _f(agg.get("max_pain_strike")),
        "max_oi_ce": _f(agg.get("max_oi_ce_strike")),
        "max_oi_pe": _f(agg.get("max_oi_pe_strike")),
        "gex_total": _f(gex.get("gex_total")),
        "gex_regime": gex.get("gex_regime"),
        "gex_flip_level": _f(gex.get("gex_flip_level")),
        "agg_age_s": _age_s(agg.get("last_updated"), now_ts),
        "chain_ok": bool(expiry) and expiry >= now.date().isoformat(),
        "chain_fields": len(live or {}),
    }
    return {
        "schema_version": SCHEMA_VERSION,
        "as_of": now.isoformat(timespec="seconds"),
        "snapshot": snapshot,
        "strikes": ladder,
    }


def get_shadow_state(settings: Settings, forward_start: str = "2026-12-16") -> dict:
    path = Path(settings.data_dir) / "shadow" / "s_a.parquet"
    if not path.exists():
        return {"schema_version": SCHEMA_VERSION, "present": False, "rows": [],
                "summary": {"forward_rows": 0, "in_sample_rows": 0,
                            "forward_pnl": 0.0, "in_sample_pnl": 0.0,
                            "gate_needed": 30}}
    try:
        frame = pd.read_parquet(path)
    except Exception as exc:
        logger.warning("[ui-read] shadow ledger unreadable: %s", exc)
        return {"schema_version": SCHEMA_VERSION, "present": False, "rows": [],
                "summary": {"forward_rows": 0, "in_sample_rows": 0,
                            "forward_pnl": 0.0, "in_sample_pnl": 0.0,
                            "gate_needed": 30}}
    pnl_col = "net_pnl" if "net_pnl" in frame.columns else (
        "pnl" if "pnl" in frame.columns else None)
    rows = []
    for row in frame.to_dict("records"):
        clean = {k: _json_safe(v) for k, v in row.items()}
        rows.append(clean)

    def _pnl(records):
        if not pnl_col:
            return 0.0
        total = 0.0
        for rec in records:
            val = rec.get(pnl_col)
            if isinstance(val, (int, float)) and val == val:
                total += float(val)
        return round(total, 2)

    forward = [r for r in rows if str(r.get("date") or "") >= forward_start]
    in_sample = [r for r in rows if str(r.get("date") or "") < forward_start]
    for r in rows:
        r["bucket"] = "forward" if str(r.get("date") or "") >= forward_start else "in_sample"
    rows.sort(key=lambda r: str(r.get("date") or ""), reverse=True)
    return {
        "schema_version": SCHEMA_VERSION,
        "present": True,
        "rows": rows,
        "summary": {
            "forward_rows": len(forward), "in_sample_rows": len(in_sample),
            "forward_pnl": _pnl(forward), "in_sample_pnl": _pnl(in_sample),
            "forward_wins": sum(1 for r in forward
                                if pnl_col and isinstance(r.get(pnl_col), (int, float)) and r[pnl_col] > 0),
            "gate_needed": 30,
        },
    }


def get_lab_runs(settings: Settings, limit: int = 10) -> dict:
    root = Path(settings.data_dir) / "backtest_results" / "strategy_lab"
    if not root.exists():
        return {"schema_version": SCHEMA_VERSION, "runs": []}
    runs = []
    for path in sorted((p for p in root.iterdir() if p.is_dir()),
                       key=lambda p: p.stat().st_mtime, reverse=True)[:max(1, min(limit, 50))]:
        preview = []
        report = path / "report.md"
        if report.exists():
            try:
                preview = report.read_text(encoding="utf-8").splitlines()[:12]
            except OSError as exc:
                logger.debug("[ui-read] lab report unreadable %s: %s", report, exc)
        runs.append({
            "name": path.name,
            "modified": datetime.fromtimestamp(path.stat().st_mtime, IST_TZ).isoformat(timespec="seconds"),
            "files": sorted(p.name for p in path.iterdir())[:20],
            "preview": preview,
        })
    return {"schema_version": SCHEMA_VERSION, "runs": runs}


def get_alerts(settings: Settings, *, kind: str | None = None, priority: str | None = None,
               unread: bool = False, escalated: bool = False, symbol: str | None = None,
               q: str | None = None, before_id: int | None = None,
               limit: int = 50) -> dict:
    return list_alerts(alerts_db_path(settings.data_dir), kind=kind, priority=priority,
                       unread=unread, escalated=escalated, symbol=symbol, q=q,
                       before_id=before_id, limit=limit)


def get_alerts_summary(settings: Settings) -> dict:
    return alerts_summary(alerts_db_path(settings.data_dir))


def get_alerts_preferences(settings: Settings) -> dict:
    return {"preferences": get_alert_preferences(alerts_db_path(settings.data_dir))}


def get_market_intraday(settings: Settings, symbol: str,
                        date_str: str | None = None) -> dict:
    """Intraday spot/futures series from the captured snapshot context."""
    import re as _re

    symbol = str(symbol or "").upper()
    if symbol not in constant.LIVE_OPTIONS_INDICES:
        raise ValueError(f"unknown symbol {symbol!r}")
    root = Path(settings.data_dir) / "options_history" / "context" / symbol
    if date_str:
        day = _validate_day(date_str)
    else:
        if not root.exists():
            return {"schema_version": SCHEMA_VERSION, "symbol": symbol,
                    "date": None, "points": [], "missing": True}
        days = sorted(p.name for p in root.iterdir()
                      if p.is_dir() and _re.fullmatch(r"\d{4}-\d{2}-\d{2}", p.name))
        if not days:
            return {"schema_version": SCHEMA_VERSION, "symbol": symbol,
                    "date": None, "points": [], "missing": True}
        day = days[-1]
    files = sorted((root / day).glob("*.parquet"))
    if not files:
        return {"schema_version": SCHEMA_VERSION, "symbol": symbol,
                "date": day, "points": [], "missing": True}
    frames = []
    for file in files:
        try:
            frames.append(pd.read_parquet(file))
        except Exception as exc:
            logger.debug("[ui-read] context file unreadable %s: %s", file, exc)
    if not frames:
        return {"schema_version": SCHEMA_VERSION, "symbol": symbol,
                "date": day, "points": [], "missing": True}
    frame = pd.concat(frames, ignore_index=True)
    if "ts" in frame.columns:
        frame = frame.sort_values("ts")
    step = max(1, len(frame) // 400)
    if step > 1:
        frame = frame.iloc[::step]
    points = []
    for row in frame.to_dict("records"):
        ts = row.get("ts")
        if hasattr(ts, "isoformat"):
            ts = ts.isoformat()
        ts = str(ts)
        if not _re.search(r"([+-]\d{2}:\d{2}|Z)$", ts):
            ts += "+05:30"
        iv = _f(row.get("atm_iv_near"))
        iv_pct = round(iv * 100.0, 2) if iv is not None and iv <= 1.0 else iv
        points.append({
            "ts": ts, "spot": _f(row.get("spot")),
            "future": _f(row.get("future_price")),
            "straddle": _f(row.get("atm_straddle")),
            "pcr": _f(row.get("live_pcr")),
            "atm_iv": round(iv_pct, 2) if iv_pct is not None else None,
        })
    return {"schema_version": SCHEMA_VERSION, "symbol": symbol, "date": day,
            "points": points, "missing": False}


def get_latest_signals(redis, settings: Settings) -> dict:
    """Latest analysis result per (index, mode) with score + criteria summary."""
    client = getattr(redis, "_client", redis)
    try:
        entries = client.xrevrange("analysis:results", max="+", min="-", count=3000)
    except Exception as exc:
        logger.warning("[ui-read] analysis:results read failed: %s", exc)
        entries = []
    seen: dict[tuple[str, str], dict] = {}
    for _entry_id, fields in entries or []:
        try:
            symbol = str(fields.get("symbol") or "")
            if symbol not in constant.LIVE_OPTIONS_INDICES:
                continue
            sr_raw = fields.get("score_result_json")
            if not sr_raw or sr_raw == "{}":
                continue
            score_result = json.loads(sr_raw)
            if not isinstance(score_result, dict):
                continue
            mode = str(fields.get("mode") or "intraday")
            key = (symbol, mode)
            if key in seen:
                continue
            analysis = json.loads(fields.get("analysis_json") or "{}")
            categories: dict[str, list[str]] = {}
            setups: dict[str, Any] = {}
            if isinstance(analysis, dict):
                for bucket in ("BULLISH", "BEARISH", "NEUTRAL"):
                    values = analysis.get(bucket) or {}
                    if isinstance(values, dict):
                        categories[bucket] = sorted(str(k) for k in values.keys())
                        for setup_key in ("RANGE_BOUND_SETUP", "SKEW_FADE_SETUP",
                                          "GAMMA_TRAP", "CONFLUENCE"):
                            if setup_key in values:
                                setups[setup_key] = values[setup_key]
            try:
                ts_num = float(fields.get("timestamp") or 0)
            except (TypeError, ValueError):
                ts_num = 0.0
            ts_iso = (datetime.fromtimestamp(ts_num, IST_TZ).isoformat(timespec="seconds")
                      if ts_num > 0 else None)
            seen[key] = {
                "symbol": symbol, "mode": mode, "ts": ts_iso,
                "trend_found": str(fields.get("trend_found")).lower() == "true",
                "priority": score_result.get("priority"),
                "total_score": score_result.get("total_score"),
                "base_score": score_result.get("base_score"),
                "alignment_bonus": score_result.get("alignment_bonus"),
                "dominant_sentiment": score_result.get("dominant_sentiment"),
                "confidence_pct": score_result.get("confidence_pct"),
                "signal_alignment": score_result.get("signal_alignment"),
                "priority_value": score_result.get("priority_value"),
                "message_text": html_to_text(str(fields.get("message") or "")),
                "categories": categories, "setups": setups,
                "breakdown": score_result.get("breakdown"),
                "shadow": score_result.get("shadow"),
                "weights_version": score_result.get("weights_version"),
                "cycle_id": fields.get("cycle_id"),
            }
            if len(seen) >= 6:
                break
        except (ValueError, TypeError, AttributeError) as exc:
            logger.debug("[ui-read] bad analysis result row: %s", exc)
            continue
    items = sorted(seen.values(),
                   key=lambda it: (it["symbol"], 0 if it["mode"] == "intraday" else 1))
    return {"schema_version": SCHEMA_VERSION, "count": len(items), "items": items}


def _score_series_for(settings: Settings, symbol: str, date_str: str,
                      max_points: int = 80) -> list[dict]:
    history_root = Path(settings.data_dir) / "analysis_history"
    return score_index.get_symbol_series(history_root, symbol, date_str, max_points)


_GROUPED_CACHE: dict[tuple, tuple[tuple, float, dict]] = {}
_GROUPED_LOCKS: dict[tuple, threading.Lock] = {}
_GROUPED_CACHE_GUARD = threading.Lock()
_GROUPED_CACHE_TTL = 15.0
_GROUPED_CACHE_MAX = 32


def _alerts_data_version(db_path: str | Path) -> tuple:
    try:
        with closing(alerts_connect(db_path, read_only=True)) as conn:
            row = conn.execute(
                "SELECT COUNT(*), COALESCE(SUM(read),0), COALESCE(MAX(id),0), "
                "COALESCE(SUM(dup_count),0) FROM alerts"
            ).fetchone()
        return tuple(int(v or 0) for v in row)
    except Exception as exc:
        logger.debug("[ui-read] alerts version query failed: %s", exc)
        return (-1,)


def _build_alerts_grouped(settings: Settings, db, day: str, kind: str,
                          unread: bool) -> dict:
    data = alerts_grouped(db, day, kind=kind or None, unread=unread)
    daily = score_index.load_daily_scores(Path(settings.data_dir) / "analysis_history", day)
    for group in data["groups"]:
        points = daily.get(str(group.get("symbol") or "").upper(), [])
        series = score_index.downsample(points, 80)
        group["spark"] = score_index.spark_from_series(series, 24)
        if series:
            group["latest_score"] = series[-1]["score"]
            group["first_score"] = series[0]["score"]
            group["score_delta"] = round(series[-1]["score"] - series[0]["score"], 2)
        elif group.get("latest_score") is not None and group.get("first_score") is not None:
            group["score_delta"] = round(group["latest_score"] - group["first_score"], 2)
    return {"schema_version": SCHEMA_VERSION, "date": day, "kind": kind,
            "count": data["count"], "groups": data["groups"]}


def get_alerts_grouped(settings: Settings, date_str: str | None = None,
                       kind: str | None = None, unread: bool = False) -> dict:
    day = _validate_day(date_str)
    db = alerts_db_path(settings.data_dir)
    version = _alerts_data_version(db)
    key = (str(db), day, kind or "", bool(unread))
    now = time.time()
    with _GROUPED_CACHE_GUARD:
        cached = _GROUPED_CACHE.get(key)
        if cached and cached[0] == version and now - cached[1] < _GROUPED_CACHE_TTL:
            return cached[2]
        lock = _GROUPED_LOCKS.get(key)
        if lock is None:
            lock = threading.Lock()
            _GROUPED_LOCKS[key] = lock
    with lock:
        now = time.time()
        with _GROUPED_CACHE_GUARD:
            cached = _GROUPED_CACHE.get(key)
            if cached and cached[0] == version and now - cached[1] < _GROUPED_CACHE_TTL:
                return cached[2]
        result = _build_alerts_grouped(settings, db, day, kind or "", bool(unread))
        with _GROUPED_CACHE_GUARD:
            _GROUPED_CACHE[key] = (version, time.time(), result)
            if len(_GROUPED_CACHE) > _GROUPED_CACHE_MAX:
                oldest = sorted(_GROUPED_CACHE.items(), key=lambda kv: kv[1][1])[: len(_GROUPED_CACHE) - _GROUPED_CACHE_MAX]
                for old_key, _ in oldest:
                    _GROUPED_CACHE.pop(old_key, None)
        return result


def get_alert_stock(settings: Settings, symbol: str, date_str: str | None = None,
                    kind: str | None = None) -> dict:
    day = _validate_day(date_str)
    db = alerts_db_path(settings.data_dir)
    data = alerts_stock(db, symbol, day, kind=kind or None)
    series = _score_series_for(settings, data["symbol"], day)
    try:
        trades = get_trades(settings, limit=30, symbol=data["symbol"])["items"]
    except Exception as exc:
        logger.debug("[ui-read] trades for alert stock failed: %s", exc)
        trades = []
    return {"schema_version": SCHEMA_VERSION, "date": day, "symbol": data["symbol"],
            "count": data["count"], "alerts": data["items"],
            "score_series": series, "trades": trades[:20]}


def get_alerts_activity(settings: Settings, date_str: str | None = None,
                        kind: str | None = None, bucket_minutes: int = 15) -> dict:
    day = _validate_day(date_str)
    data = alerts_activity(alerts_db_path(settings.data_dir), day,
                           kind=kind or None, bucket_minutes=bucket_minutes)
    data["schema_version"] = SCHEMA_VERSION
    data["date"] = day
    return data


def get_alerts_session(settings: Settings, date_str: str | None = None) -> dict:
    day = _validate_day(date_str)
    data = alerts_session(alerts_db_path(settings.data_dir), day)
    data["schema_version"] = SCHEMA_VERSION
    data["date"] = day
    return data


def get_sector_rotation_rrg(settings: Settings, date_str: str | None = None,
                            from_date: str | None = None,
                            benchmark: str = "NIFTY", timeframe: str = "daily",
                            tail: int = 6, lookback: int = 20,
                            momentum_window: int = 5) -> dict:
    day = _validate_day(date_str) if date_str else None
    from_day = _validate_day(from_date) if from_date else None
    root = Path(settings.data_dir) / "eod_warehouse"
    return sector_rrg.compute_rrg(
        root, date_str=day, from_date=from_day, benchmark=benchmark, timeframe=timeframe,
        tail=tail, lookback=lookback, momentum_window=momentum_window,
    )


def get_daily_dates(settings: Settings) -> dict:
    dates = list_daily_dates(settings.data_dir)
    return {"schema_version": SCHEMA_VERSION, "dates": dates, "count": len(dates)}


def get_daily(settings: Settings, date_str: str) -> dict | None:
    day = _validate_day(date_str)
    doc = load_daily_info(settings.data_dir, day)
    if doc is None:
        return None
    doc.setdefault("schema_version", SCHEMA_VERSION)
    return doc


def get_pulse_latest(settings: Settings) -> dict:
    snap = pulse_latest_snapshot(settings.data_dir)
    return {"schema_version": SCHEMA_VERSION, "present": snap is not None, "snapshot": snap}


def get_pulse_day(settings: Settings, date_str: str | None = None) -> dict:
    day = _validate_day(date_str)
    snaps = pulse_day_snapshots(settings.data_dir, day)
    return {"schema_version": SCHEMA_VERSION, "date": day, "count": len(snaps), "snapshots": snaps}


def get_pulse_snapshot(settings: Settings, snap_id: int) -> dict | None:
    return pulse_get_snapshot(settings.data_dir, snap_id)


_LIVE_GLOBAL_CACHE: dict[str, tuple[float, dict]] = {}
LIVE_GROUPS = ("USA", "Europe", "Asia", "Rates & Dollar", "Commodities", "FX", "Crypto")
_LIVE_GROUP_VENUE = {
    "USA": "NYSE",
    "Europe": "LSE",
    "Asia": "TSE",
    "Rates & Dollar": market_hours.RATES_VENUE,
    "Commodities": market_hours.COMMODITY_VENUE,
    "FX": market_hours.FX_VENUE,
    "Crypto": market_hours.CRYPTO_VENUE,
}


def _live_symbol_entries(settings: Settings) -> list[tuple[str, str]]:
    """(tradingsymbol, yfinance symbol) for world + commodity + macro + FX + crypto."""
    entries: list[tuple[str, str]] = []
    path = Path(settings.data_dir) / "final_derivatives_list.json"
    try:
        data = json.loads(path.read_text(encoding="utf-8")).get("data", {})
    except (OSError, ValueError) as exc:
        logger.debug("[ui-read] symbol list unreadable: %s", exc)
        data = {}
    for item in (list(data.get("GlobalIndicesList", [])) + list(data.get("CommodityList", []))
                 + list(data.get("MacroList", []))):
        sym = str(item.get("tradingsymbol") or "")
        if sym:
            entries.append((sym, str(item.get("yfinancetradingsymbol") or sym)))
    if not any(sym == "USDINR" for sym, _ in entries):
        entries.append(("USDINR", "INR=X"))
    return entries


def _yf_live_quotes(settings: Settings) -> dict | None:
    """Direct short fetch (no storage) used only when the Redis cache is stale."""
    entries = _live_symbol_entries(settings)
    if not entries:
        return None
    try:
        import yfinance as yf
        symbols = [yf_sym for _, yf_sym in entries]
        intraday = yf.download(symbols, period="5d", interval="15m", group_by="ticker",
                               auto_adjust=True, progress=False)
    except Exception as exc:
        logger.debug("[ui-read] direct yf live fetch failed: %s", exc)
        return None
    try:
        daily = yf.download(symbols, period="10d", interval="1d", group_by="ticker",
                            auto_adjust=True, progress=False)
    except Exception as exc:
        logger.debug("[ui-read] direct yf daily fetch failed: %s", exc)
        daily = None
    now = _now(None)
    rows = []
    for sym, yf_sym in entries:
        try:
            lookup = live_quotes.canonical_symbol(sym)
            venue = market_hours.venue_for(lookup)
            is_open = None
            if venue:
                is_open = bool(market_hours.venue_status(venue, now).get("open"))
            quote = live_quotes.calculate_live_quote(
                live_quotes.extract_ticker_frame(intraday, yf_sym),
                live_quotes.extract_ticker_frame(daily, yf_sym),
                lookup,
                is_open=is_open,
            )
            if not quote:
                continue
            row = {"symbol": sym, "price": quote["price"], "chg_pct": quote["chg_pct"]}
            if quote.get("kind"):
                row["kind"] = quote["kind"]
            if "chg_bp" in quote:
                row["chg_bp"] = quote["chg_bp"]
            rows.append(row)
        except Exception as exc:
            logger.debug("[ui-read] direct quote failed for %s: %s", sym, exc)
    if not rows:
        return None
    return {"ts": _now(None).isoformat(timespec="seconds"), "source": "yfinance-direct", "quotes": rows}


def get_live_global(redis, settings: Settings, now: datetime | None = None) -> dict:
    """Latest world/commodity/FX quotes (ephemeral cache) + open/closed status."""
    now = _now(now)
    cache_key = str(settings.data_dir)
    cached = _LIVE_GLOBAL_CACHE.get(cache_key)
    import time as _time
    mon = _time.monotonic()
    if cached and mon - cached[0] < 15.0:
        return cached[1]

    payload = None
    stale = False
    source = ""
    try:
        raw = redis.get("data:live_quotes")
        if isinstance(raw, str) and raw:
            payload = json.loads(raw)
    except Exception as exc:
        logger.debug("[ui-read] live_quotes read failed: %s", exc)
    if isinstance(payload, dict):
        try:
            data_ts = datetime.fromisoformat(str(payload.get("ts"))).timestamp()
        except (ValueError, TypeError):
            data_ts = 0.0
        age = now.timestamp() - data_ts if data_ts else None
        if age is None or age > 1200:
            stale = True
            payload = None
    if payload is None:
        payload = _yf_live_quotes(settings)
        if payload is not None:
            stale = False
        else:
            snap = pulse_latest_snapshot(settings.data_dir)
            if snap:
                rows = []
                for rows_src in list((snap.get("commodities") or [])) + [
                        r for region in (snap.get("global") or {}).values() for r in (region or [])]:
                    rows.append({"symbol": rows_src.get("symbol"),
                                 "price": rows_src.get("price"),
                                 "chg_pct": rows_src.get("chg_pct")})
                payload = {"ts": snap.get("ts"), "source": "pulse_snapshot", "quotes": rows}
                stale = True

    groups: dict[str, dict] = {}
    for name in LIVE_GROUPS:
        st = market_hours.venue_status(_LIVE_GROUP_VENUE[name], now)
        groups[name] = {"open": False, "local_time": st.get("local_time", ""), "rows": []}
    data_ts_iso = None
    if isinstance(payload, dict):
        data_ts_iso = payload.get("ts")
        source = str(payload.get("source") or "")
        for q in payload.get("quotes") or []:
            sym = str(q.get("symbol") or "")
            if not sym:
                continue
            venue = market_hours.venue_for(sym)
            status = market_hours.venue_status(venue, now) if venue else {"open": False, "local_time": ""}
            grp = market_hours.quote_group(sym)
            row = {"symbol": sym, "price": q.get("price"), "chg_pct": q.get("chg_pct"),
                   "venue": venue, "open": bool(status.get("open"))}
            if q.get("kind"):
                row["kind"] = q["kind"]
            if q.get("chg_bp") is not None:
                row["chg_bp"] = q["chg_bp"]
            groups[grp]["rows"].append(row)
            if row["open"] and venue != market_hours.CME_VENUE:
                groups[grp]["open"] = True
    try:
        data_age = (now - datetime.fromisoformat(str(data_ts_iso))).total_seconds() if data_ts_iso else None
    except (ValueError, TypeError):
        data_age = None
    result = {
        "schema_version": SCHEMA_VERSION,
        "as_of": now.isoformat(timespec="seconds"),
        "data_as_of": data_ts_iso,
        "age_s": round(data_age, 1) if data_age is not None else None,
        "stale": stale,
        "source": source or "unavailable",
        "groups": groups,
    }
    _LIVE_GLOBAL_CACHE[cache_key] = (mon, result)
    return result
