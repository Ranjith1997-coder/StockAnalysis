"""Config store for the UI — UI-0 scope: live paper config + read-only flags.

Editing a paper config key validates against ``CONFIG_SCHEMA`` (the same schema
Telegram /paper_config uses), persists it in ``paper:config`` and sends the
``config_set`` command on ``paper:commands`` so paper-trading applies it live.
Every change is audited.
"""
from __future__ import annotations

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
        "flags": [dict(flag, read_only=True) for flag in PHASE0_FLAGS],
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
