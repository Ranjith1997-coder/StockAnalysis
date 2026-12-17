"""Versioned configuration store (UI-2).

Domain ``weights`` manages scoring weights and thresholds:

- ``config:weights:active``            current active record (JSON)
- ``config:weights:version:<n>``       immutable versions
- ``config:weights:versions``          hash version -> summary
- ``config:weights:drafts``            hash draft_id -> draft (JSON)
- ``config:weights:shadow``            shadow document evaluated alongside active
- ``config:weights:ack``               hash service -> last acked version

Readers (``common/scoring.py``) cache the active/shadow doc for a few seconds
and fall back to code defaults if Redis or the document is unavailable. The UI
service is the writer: draft → validate → preview → (shadow) → activate →
rollback. Every mutation is audited by the UI audit log.

Design: docs/ui-design.md §5, docs/config-store.md
"""
from __future__ import annotations

import json
import os
import secrets
import time
from datetime import datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import common.constants as constants
from lib.logging_util import get_logger

logger = get_logger("config-store")
IST = ZoneInfo("Asia/Kolkata")

DOMAINS = ("weights",)
RESERVED_ZERO_WEIGHTS = ("RANGE_BOUND_SETUP", "SKEW_FADE_SETUP", "GAMMA_TRAP", "GEX_REGIME")
WEIGHT_MIN, WEIGHT_MAX = 0, 40
THRESHOLD_KEYS = ("NOTIFICATION_PRIORITY", "MIN_NOTIFICATION_SCORE",
                  "MIN_NOTIFICATION_SCORE_POSITIONAL", "SIGNAL_ALIGNMENT_BONUS")
PRIORITY_KEYS = ("LOW", "MEDIUM", "HIGH", "CRITICAL")
BONUS_KEYS = ("ALL_BULLISH", "ALL_BEARISH", "MIXED", "CONFIRMATION")
CACHE_TTL_S = 5.0
_CLIENT = None
_CACHE: dict[str, tuple[float, Any]] = {}


class ConfigError(ValueError):
    """Invalid configuration document or operation."""


# ── defaults / validation ────────────────────────────────────────────────

def default_weights_doc() -> dict:
    return {
        "weights": dict(constants.ANALYSIS_WEIGHTS),
        "thresholds": {
            "NOTIFICATION_PRIORITY": dict(constants.NOTIFICATION_PRIORITY),
            "MIN_NOTIFICATION_SCORE": int(constants.MIN_NOTIFICATION_SCORE),
            "MIN_NOTIFICATION_SCORE_POSITIONAL": int(constants.MIN_NOTIFICATION_SCORE_POSITIONAL),
            "SIGNAL_ALIGNMENT_BONUS": dict(constants.SIGNAL_ALIGNMENT_BONUS),
        },
    }


def _as_int(value, name: str) -> int:
    if isinstance(value, bool):
        raise ConfigError(f"{name} must be an integer")
    if isinstance(value, float):
        if not value.is_integer():
            raise ConfigError(f"{name} must be an integer")
        return int(value)
    if isinstance(value, int):
        return value
    if isinstance(value, str):
        try:
            return int(value.strip())
        except ValueError as exc:
            raise ConfigError(f"{name} must be an integer") from exc
    raise ConfigError(f"{name} must be an integer")


def _as_float(value, name: str) -> float:
    if isinstance(value, bool):
        raise ConfigError(f"{name} must be a number")
    try:
        return float(value)
    except (TypeError, ValueError) as exc:
        raise ConfigError(f"{name} must be a number") from exc


def validate_weights_doc(doc: Any) -> dict:
    """Validate and normalise a weights document; raises ConfigError."""
    if not isinstance(doc, dict):
        raise ConfigError("document must be an object")
    raw_weights = doc.get("weights")
    if not isinstance(raw_weights, dict):
        raise ConfigError("weights must be an object")
    defaults = default_weights_doc()["weights"]
    known = {k.upper(): k for k in defaults}
    cleaned_weights: dict[str, int] = {}
    for key, value in raw_weights.items():
        canonical = known.get(str(key).upper())
        if canonical is None:
            raise ConfigError(f"unknown weight key {key!r}")
        weight = _as_int(value, f"weights.{canonical}")
        if not (WEIGHT_MIN <= weight <= WEIGHT_MAX):
            raise ConfigError(f"weights.{canonical} must be in [{WEIGHT_MIN}, {WEIGHT_MAX}]")
        if canonical in RESERVED_ZERO_WEIGHTS and weight != 0:
            raise ConfigError(f"weights.{canonical} is reserved and must stay 0")
        cleaned_weights[canonical] = weight
    # fill omitted keys from defaults so a doc is always complete
    for key, value in defaults.items():
        cleaned_weights.setdefault(key, int(value))

    raw_thresholds = doc.get("thresholds") or {}
    if not isinstance(raw_thresholds, dict):
        raise ConfigError("thresholds must be an object")
    unknown_thresholds = [k for k in raw_thresholds if k not in THRESHOLD_KEYS]
    if unknown_thresholds:
        raise ConfigError(f"unknown threshold keys: {', '.join(map(str, unknown_thresholds))}")

    defaults_th = default_weights_doc()["thresholds"]
    # notification priority levels
    raw_prio = raw_thresholds.get("NOTIFICATION_PRIORITY", defaults_th["NOTIFICATION_PRIORITY"])
    if not isinstance(raw_prio, dict):
        raise ConfigError("NOTIFICATION_PRIORITY must be an object")
    prio: dict[str, int] = {}
    for key in PRIORITY_KEYS:
        if key not in raw_prio:
            raise ConfigError(f"NOTIFICATION_PRIORITY.{key} is required")
        val = _as_int(raw_prio[key], f"NOTIFICATION_PRIORITY.{key}")
        if not (0 <= val <= 1000):
            raise ConfigError(f"NOTIFICATION_PRIORITY.{key} must be in [0, 1000]")
        prio[key] = val
    if not (prio["LOW"] < prio["MEDIUM"] < prio["HIGH"] < prio["CRITICAL"]):
        raise ConfigError("NOTIFICATION_PRIORITY must satisfy LOW < MEDIUM < HIGH < CRITICAL")

    min_intraday = _as_int(raw_thresholds.get("MIN_NOTIFICATION_SCORE",
                                              defaults_th["MIN_NOTIFICATION_SCORE"]),
                           "MIN_NOTIFICATION_SCORE")
    min_positional = _as_int(raw_thresholds.get("MIN_NOTIFICATION_SCORE_POSITIONAL",
                                                defaults_th["MIN_NOTIFICATION_SCORE_POSITIONAL"]),
                             "MIN_NOTIFICATION_SCORE_POSITIONAL")
    for name, val in (("MIN_NOTIFICATION_SCORE", min_intraday),
                      ("MIN_NOTIFICATION_SCORE_POSITIONAL", min_positional)):
        if not (0 <= val <= 1000):
            raise ConfigError(f"{name} must be in [0, 1000]")

    raw_bonus = raw_thresholds.get("SIGNAL_ALIGNMENT_BONUS",
                                   defaults_th["SIGNAL_ALIGNMENT_BONUS"])
    if not isinstance(raw_bonus, dict):
        raise ConfigError("SIGNAL_ALIGNMENT_BONUS must be an object")
    bonuses: dict[str, float] = {}
    for key in BONUS_KEYS:
        if key not in raw_bonus:
            raise ConfigError(f"SIGNAL_ALIGNMENT_BONUS.{key} is required")
        val = _as_float(raw_bonus[key], f"SIGNAL_ALIGNMENT_BONUS.{key}")
        if not (0.5 <= val <= 3.0):
            raise ConfigError(f"SIGNAL_ALIGNMENT_BONUS.{key} must be in [0.5, 3.0]")
        bonuses[key] = round(val, 3)

    return {
        "weights": cleaned_weights,
        "thresholds": {
            "NOTIFICATION_PRIORITY": prio,
            "MIN_NOTIFICATION_SCORE": min_intraday,
            "MIN_NOTIFICATION_SCORE_POSITIONAL": min_positional,
            "SIGNAL_ALIGNMENT_BONUS": bonuses,
        },
    }


def diff_docs(old: dict, new: dict) -> dict:
    """Flat diff {path: {from, to}} between two normalised documents."""
    out: dict[str, dict] = {}
    for section in ("weights", "thresholds"):
        old_sec = (old or {}).get(section) or {}
        new_sec = (new or {}).get(section) or {}
        for key in sorted(set(old_sec) | set(new_sec), key=str):
            ov, nv = old_sec.get(key), new_sec.get(key)
            if isinstance(ov, dict) or isinstance(nv, dict):
                ov_d = ov if isinstance(ov, dict) else {}
                nv_d = nv if isinstance(nv, dict) else {}
                for sub in sorted(set(ov_d) | set(nv_d)):
                    if ov_d.get(sub) != nv_d.get(sub):
                        out[f"{section}.{key}.{sub}"] = {"from": ov_d.get(sub), "to": nv_d.get(sub)}
            elif ov != nv:
                out[f"{section}.{key}"] = {"from": ov, "to": nv}
    return out


def weights_groups() -> dict[str, list[str]]:
    """Group weight keys for the UI (best-effort by name/constants)."""
    technical = set(getattr(constants, "TECHNICAL_ANALYSES", set()))
    options = set(getattr(constants, "OPTIONS_ANALYSES", set()))
    groups: dict[str, list[str]] = {"setups": [], "options": [], "technical": [],
                                    "candlestick": [], "other": []}
    for key in sorted(constants.ANALYSIS_WEIGHTS):
        if key in RESERVED_ZERO_WEIGHTS:
            groups["setups"].append(key)
        elif key in options or any(tok in key.upper() for tok in (
                "OI", "GEX", "PCR", "MAX_PAIN", "IV", "OPTION", "VIX", "FUTURES", "BASIS")):
            groups["options"].append(key)
        elif key in technical:
            groups["technical"].append(key)
        elif "CANDLE" in key.upper() or "PATTERN" in key.upper():
            groups["candlestick"].append(key)
        else:
            groups["other"].append(key)
    return {k: v for k, v in groups.items() if v}


# ── Redis access ─────────────────────────────────────────────────────────

def _key(domain: str, *parts: str) -> str:
    return ":".join(("config", domain, *parts))


def _default_client():
    global _CLIENT
    if _CLIENT is not None:
        return _CLIENT
    url = os.environ.get("REDIS_URL")
    if not url:
        return None
    try:
        import redis as sync_redis
        _CLIENT = sync_redis.from_url(url, decode_responses=True,
                                      socket_connect_timeout=0.2, socket_timeout=0.5)
    except Exception as exc:
        logger.debug("[config-store] redis client unavailable: %s", exc)
        return None
    return _CLIENT


def _invalidate(domain: str = "weights") -> None:
    _CACHE.pop(domain, None)
    _CACHE.pop(f"{domain}:shadow", None)


def _get_json(client, key: str):
    if client is None:
        return None
    try:
        raw = client.get(key)
        if not raw or not isinstance(raw, str):
            return None
        return json.loads(raw)
    except Exception as exc:
        logger.debug("[config-store] read %s failed: %s", key, exc)
        return None


def get_active_doc(domain: str = "weights") -> dict | None:
    """Cached active record {version, doc, updated_at, updated_by, reason}."""
    now = time.monotonic()
    cached = _CACHE.get(domain)
    if cached is not None and cached[0] > now:
        return cached[1]
    record = _get_json(_default_client(), _key(domain, "active"))
    if record is not None and not isinstance(record, dict):
        record = None
    _CACHE[domain] = (now + CACHE_TTL_S, record)
    return record


def get_shadow_doc(domain: str = "weights") -> dict | None:
    """Cached shadow record {doc, created_at, created_by, source_version}."""
    key = f"{domain}:shadow"
    now = time.monotonic()
    cached = _CACHE.get(key)
    if cached is not None and cached[0] > now:
        return cached[1]
    record = _get_json(_default_client(), _key(domain, "shadow"))
    if record is not None and not isinstance(record, dict):
        record = None
    _CACHE[key] = (now + CACHE_TTL_S, record)
    return record


def _now_iso() -> str:
    return datetime.now(IST).isoformat(timespec="seconds")


def _direct_record(client, domain: str) -> dict | None:
    record = _get_json(client, _key(domain, "active"))
    return record if isinstance(record, dict) else None


# ── drafts / shadow / activate / rollback (writer side, UI service) ─────

def list_drafts(client, domain: str = "weights") -> list[dict]:
    try:
        raw = client.hgetall(_key(domain, "drafts")) or {}
    except Exception as exc:
        logger.warning("[config-store] drafts read failed: %s", exc)
        return []
    drafts = []
    for payload in raw.values():
        try:
            drafts.append(json.loads(payload))
        except (ValueError, TypeError) as exc:
            logger.debug("[config-store] bad draft row: %s", exc)
    drafts.sort(key=lambda d: str(d.get("updated_at") or ""), reverse=True)
    return drafts


def get_draft(client, draft_id: str, domain: str = "weights") -> dict:
    try:
        raw = client.hget(_key(domain, "drafts"), draft_id)
    except Exception as exc:
        raise ConfigError(f"draft store unavailable: {exc}") from exc
    if not raw:
        raise ConfigError(f"draft {draft_id!r} not found")
    try:
        draft = json.loads(raw)
    except (ValueError, TypeError) as exc:
        raise ConfigError(f"draft {draft_id!r} is unreadable") from exc
    if not isinstance(draft, dict):
        raise ConfigError(f"draft {draft_id!r} is unreadable")
    return draft


def create_draft(client, domain: str = "weights", *, user: str = "",
                 reason: str = "") -> dict:
    active = _direct_record(client, domain)
    doc = (active or {}).get("doc") or default_weights_doc()
    doc = validate_weights_doc(doc)
    draft_id = secrets.token_hex(4)
    ts = _now_iso()
    draft = {"draft_id": draft_id, "base_version": int((active or {}).get("version") or 0),
             "doc": doc, "created_at": ts, "created_by": user or "operator",
             "reason": reason or "", "updated_at": ts}
    client.hset(_key(domain, "drafts"), mapping={draft_id: json.dumps(draft)})
    return draft


def update_draft(client, draft_id: str, doc: dict, domain: str = "weights", *,
                 reason: str | None = None) -> dict:
    draft = get_draft(client, draft_id, domain)
    draft["doc"] = validate_weights_doc(doc)
    draft["updated_at"] = _now_iso()
    if reason is not None:
        draft["reason"] = reason
    client.hset(_key(domain, "drafts"), mapping={draft_id: json.dumps(draft)})
    return draft


def discard_draft(client, draft_id: str, domain: str = "weights") -> bool:
    get_draft(client, draft_id, domain)
    client.hdel(_key(domain, "drafts"), draft_id)
    return True


def set_shadow(client, domain: str = "weights", *, draft_id: str | None = None,
               doc: dict | None = None, user: str = "") -> dict:
    if draft_id:
        draft = get_draft(client, draft_id, domain)
        doc = draft["doc"]
    if doc is None:
        raise ConfigError("draft_id or doc is required")
    cleaned = validate_weights_doc(doc)
    active = _direct_record(client, domain)
    record = {"doc": cleaned, "created_by": user or "operator",
              "created_at": _now_iso(),
              "source_version": int((active or {}).get("version") or 0),
              "source_draft": draft_id}
    client.set(_key(domain, "shadow"), json.dumps(record))
    _invalidate(domain)
    return record


def clear_shadow(client, domain: str = "weights") -> None:
    try:
        client.delete(_key(domain, "shadow"))
    except Exception as exc:
        logger.debug("[config-store] clear shadow failed: %s", exc)
    _invalidate(domain)


def _write_mirror(app_dir: str | Path | None, domain: str, record: dict) -> None:
    if not app_dir:
        return
    try:
        import yaml
        folder = Path(app_dir) / "configs" / "runtime"
        folder.mkdir(parents=True, exist_ok=True)
        (folder / f"{domain}.yaml").write_text(
            yaml.safe_dump(record, sort_keys=False), encoding="utf-8")
    except Exception as exc:
        logger.warning("[config-store] mirror write failed: %s", exc)


def _store_version(client, domain: str, record: dict) -> None:
    payload = json.dumps(record)
    client.set(_key(domain, f"version:{record['version']}"), payload)
    client.set(_key(domain, "active"), payload)
    summary = {k: record.get(k) for k in ("version", "updated_at", "updated_by",
                                          "reason", "parent_version")}
    client.hset(_key(domain, "versions"),
                mapping={str(record["version"]): json.dumps(summary)})


def activate_draft(client, draft_id: str, domain: str = "weights", *,
                   user: str = "", reason: str = "",
                   app_dir: str | Path | None = None) -> dict:
    reason = str(reason or "").strip()
    if not reason:
        raise ConfigError("a reason is required to activate a configuration")
    draft = get_draft(client, draft_id, domain)
    cleaned = validate_weights_doc(draft["doc"])
    active = _direct_record(client, domain)
    new_version = int((active or {}).get("version") or 0) + 1
    record = {"version": new_version, "doc": cleaned,
              "updated_at": _now_iso(), "updated_by": user or "operator",
              "reason": reason,
              "parent_version": int((active or {}).get("version") or 0)}
    _store_version(client, domain, record)
    client.hdel(_key(domain, "drafts"), draft_id)
    _invalidate(domain)
    _write_mirror(app_dir, domain, record)
    return record


def rollback(client, target_version: int, domain: str = "weights", *,
             user: str = "", reason: str = "",
             app_dir: str | Path | None = None) -> dict:
    reason = str(reason or "").strip()
    if not reason:
        raise ConfigError("a reason is required to roll back a configuration")
    target = _get_json(client, _key(domain, f"version:{int(target_version)}"))
    if not isinstance(target, dict):
        raise ConfigError(f"version {target_version} not found")
    cleaned = validate_weights_doc(target["doc"])
    active = _direct_record(client, domain)
    new_version = int((active or {}).get("version") or 0) + 1
    record = {"version": new_version, "doc": cleaned,
              "updated_at": _now_iso(), "updated_by": user or "operator",
              "reason": reason, "parent_version": int(target_version)}
    _store_version(client, domain, record)
    _invalidate(domain)
    _write_mirror(app_dir, domain, record)
    return record


def get_version(client, version: int, domain: str = "weights") -> dict | None:
    record = _get_json(client, _key(domain, f"version:{int(version)}"))
    return record if isinstance(record, dict) else None


def list_versions(client, domain: str = "weights") -> list[dict]:
    try:
        raw = client.hgetall(_key(domain, "versions")) or {}
    except Exception as exc:
        logger.warning("[config-store] versions read failed: %s", exc)
        return []
    out = []
    for payload in raw.values():
        try:
            out.append(json.loads(payload))
        except (ValueError, TypeError) as exc:
            logger.debug("[config-store] bad version row: %s", exc)
            continue
    out.sort(key=lambda v: int(v.get("version") or 0), reverse=True)
    return out


def ack(client, domain: str, version: int, service: str) -> None:
    """Record that a consumer process has seen ``version`` (best-effort)."""
    if client is None or not service or not version:
        return
    try:
        client.hset(_key(domain, "ack"), mapping={service: str(int(version))})
    except Exception as exc:
        logger.debug("[config-store] ack write failed: %s", exc)


def get_acks(client, domain: str = "weights") -> dict[str, int]:
    try:
        raw = client.hgetall(_key(domain, "ack")) or {}
    except Exception as exc:
        logger.debug("[config-store] acks read failed: %s", exc)
        return {}
    out = {}
    for svc, val in raw.items():
        try:
            out[str(svc)] = int(val)
        except (TypeError, ValueError) as exc:
            logger.debug("[config-store] bad ack value %r: %s", val, exc)
            continue
    return out
