"""Config store for the UI — UI-0 scope: live paper config + read-only flags.

Editing a paper config key validates against ``CONFIG_SCHEMA`` (the same schema
Telegram /paper_config uses), persists it in ``paper:config`` and sends the
``config_set`` command on ``paper:commands`` so paper-trading applies it live.
Every change is audited.
"""
from __future__ import annotations

import os

from services.paper_trading.models import (
    CONFIG_KEY,
    CONFIG_SCHEMA,
    parse_config_value,
)

COMMANDS_STREAM = "paper:commands"

# Phase 0 operational flags live in the systemd unit / .env today. They are
# shown read-only until they move into the versioned config store (UI-2).
PHASE0_FLAGS = (
    {"key": "mark_policy", "env": "PAPER_MARK_POLICY", "default": "mid",
     "note": "mid marks; ltp restores legacy marking"},
    {"key": "entry_quote_gate", "env": "PAPER_ENTRY_QUOTE_GATE", "default": "strict",
     "note": "entry quote age/spread/depth checks"},
    {"key": "risk_mode", "env": "PAPER_RISK_MODE", "default": "r",
     "note": "r = max-loss sizing; margin = legacy"},
    {"key": "risk_unit_pct", "env": "PAPER_RISK_UNIT_PCT", "default": "0.01",
     "note": "1R as a fraction of capital"},
    {"key": "over_risk_unit_max", "env": "PAPER_OVER_RISK_UNIT_MAX", "default": "1.25",
     "note": "single-lot over-R exception (flagged)"},
    {"key": "pinn_mode", "env": "PAPER_PINN_MODE", "default": "shadow",
     "note": "shadow records PINN only; enforce restores the veto"},
    {"key": "settlement_mode", "env": "PAPER_SETTLEMENT_MODE", "default": "official",
     "note": "official close; last_tick restores the old path"},
    {"key": "ws_watchdog_mode", "env": "WS_WATCHDOG_MODE", "default": "enforce",
     "note": "market-data unit flag"},
)


class ConfigValidationError(ValueError):
    """Invalid config key, value or missing reason."""


def _paper_schema() -> dict:
    schema = {}
    for key, (typ, lo, hi) in CONFIG_SCHEMA.items():
        schema[key] = {"type": typ.__name__, "min": lo, "max": hi}
    return schema


def paper_config_state(redis) -> dict:
    raw = redis.hgetall(CONFIG_KEY) or {}
    values: dict = {}
    for key in CONFIG_SCHEMA:
        if key in raw:
            parsed = parse_config_value(key, raw[key])
            if parsed is not None:
                values[key] = parsed
    return {
        "domain": "paper",
        "version": "paper:live",
        "schema": _paper_schema(),
        "values": values,
        "raw": {k: raw[k] for k in raw},
        "flags": [
            dict(flag, read_only=True,
                 active=os.environ.get(flag["env"], flag["default"]),
                 overridden=os.environ.get(flag["env"], flag["default"]) != flag["default"])
            for flag in PHASE0_FLAGS
        ],
    }


def update_paper_config(redis, audit, *, key: str, value, user: str, ip: str,
                        reason: str) -> dict:
    if key not in CONFIG_SCHEMA:
        raise ConfigValidationError(
            f"unsupported config key {key!r}; supported: {', '.join(CONFIG_SCHEMA)}"
        )
    typ, lo, hi = CONFIG_SCHEMA[key]
    parsed = parse_config_value(key, value)
    if parsed is None:
        raise ConfigValidationError(
            f"invalid value {value!r} for {key}: expected {typ.__name__} in [{lo}, {hi}]"
        )
    reason = str(reason or "").strip()
    if not reason:
        raise ConfigValidationError("a reason is required for config changes")

    before_raw = redis.hget(CONFIG_KEY, key)
    new_value = str(parsed)
    redis.hset(CONFIG_KEY, mapping={key: new_value})
    redis.xadd(COMMANDS_STREAM,
               {"command": "config_set", "key": key, "value": new_value},
               maxlen=100)
    entry = audit.record({
        "user": user,
        "ip": ip,
        "action": "config_set",
        "entity": f"paper.{key}",
        "before": before_raw,
        "after": new_value,
        "reason": reason,
        "version": "paper:live",
        "result": "ok",
    })
    return {"key": key, "value": parsed, "applied": True, "audit_ts": entry["ts"]}


ENTRY_GATE_KEY = "paper:entry_gate"


class ActionValidationError(ValueError):
    """Invalid operator action (mode, target or missing typed confirmation)."""


def set_entry_gate(redis, audit, *, mode: str, user: str, ip: str,
                   confirm: str, reason: str = "") -> dict:
    normalized = str(mode or "").upper().strip()
    if normalized not in ("OPEN", "PAUSED"):
        raise ActionValidationError("mode must be OPEN or PAUSED")
    expected = "PAUSE" if normalized == "PAUSED" else "RESUME"
    if str(confirm or "").strip().upper() != expected:
        raise ActionValidationError(f"type {expected} to confirm")
    before = str(redis.get(ENTRY_GATE_KEY) or "OPEN")
    redis.set(ENTRY_GATE_KEY, normalized)
    redis.xadd(COMMANDS_STREAM,
               {"command": "pause" if normalized == "PAUSED" else "resume"}, maxlen=100)
    audit.record({
        "user": user, "ip": ip, "action": "entry_gate",
        "entity": "paper.entry_gate", "before": before, "after": normalized,
        "reason": (reason or "").strip() or f"confirmed {expected}", "result": "ok",
    })
    return {"ok": True, "entry_gate": normalized}


def request_close(redis, audit, *, position_id: str, user: str, ip: str,
                  confirm: str) -> dict:
    if str(confirm or "").strip().upper() != "CLOSE":
        raise ActionValidationError("type CLOSE to confirm")
    if not position_id or position_id == "all":
        raise ActionValidationError("position_id is required (use flatten for all)")
    if redis.hget("paper:positions:open", position_id) is None:
        raise ActionValidationError("position not found")
    redis.xadd(COMMANDS_STREAM, {"command": "close", "position_id": position_id}, maxlen=100)
    audit.record({
        "user": user, "ip": ip, "action": "close_position",
        "entity": f"paper.position.{position_id}", "before": "open",
        "after": "close requested", "reason": "confirmed CLOSE", "result": "queued",
    })
    return {"ok": True, "queued": True, "position_id": position_id}


def request_flatten(redis, audit, *, user: str, ip: str, confirm: str) -> dict:
    if str(confirm or "").strip().upper() != "FLATTEN":
        raise ActionValidationError("type FLATTEN to confirm")
    redis.xadd(COMMANDS_STREAM, {"command": "close", "position_id": "all"}, maxlen=100)
    audit.record({
        "user": user, "ip": ip, "action": "flatten_all", "entity": "paper.positions",
        "before": "open", "after": "close all requested", "reason": "confirmed FLATTEN",
        "result": "queued",
    })
    return {"ok": True, "queued": True, "position_id": "all"}
