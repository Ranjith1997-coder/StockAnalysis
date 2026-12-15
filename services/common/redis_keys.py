"""Canonical Redis keys and loaders shared by every service.

The live option chain is expiry-scoped: ``data:options_live:{SYM}:{EXP}``.
A legacy alias ``data:options_live:{SYM}`` is mirrored for one release. Readers
that know the position's expiry must use the keyed hash so a leg can never be
priced from another contract.
"""

from __future__ import annotations


def options_live_key(symbol: str, expiry: str | None = None) -> str:
    if expiry:
        return f"data:options_live:{symbol}:{str(expiry)[:10]}"
    return f"data:options_live:{symbol}"


def options_agg_key(symbol: str) -> str:
    return f"data:options_agg:{symbol}"


def chain_expiry(redis, symbol: str) -> str:
    """Expiry string of the live chain (empty when the aggregate is missing)."""
    raw = redis.hget(options_agg_key(symbol), "expiry")
    return (raw or "").strip()[:10]


def load_options_live(redis, symbol: str, expiry: str | None = None) -> dict:
    """Expiry-keyed chain, falling back to the legacy alias for one release."""
    if expiry:
        raw = redis.hgetall(options_live_key(symbol, expiry))
        if raw:
            return raw
    return redis.hgetall(options_live_key(symbol))
