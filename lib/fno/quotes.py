"""Leg quote quality: one place decides whether a bid/ask can be trusted.

Paper trading, the capture and the backtester used to act on last-traded
prices with no age, spread or size check. A leg that last printed ten minutes
ago in an illiquid wing could trigger a stop or be filled at a price nobody
would trade at.

Policies (Phase 0 INT-4, recalibrated 2026-12-18):
- entry: two-sided, spread <= max(2 ticks, 2.5 %), socket feed healthy
  (watchdog state normal + ws2 tick within WS_FEED_MAX_AGE_S), and the leg
  quote itself within ENTRY_QUOTE_MAX_AGE_S (a long sanity limit, 120 s).
  Zerodha sends ticks only when a book changes, so an untraded wing's resting
  quote has no recent tick while it is still valid; feed liveness belongs to
  the socket (see socket_feed_healthy), not to each leg.
- mark: two-sided, <= 60 s old, spread <= max(5 ticks, 10 %)

A quote is "received" when market-data stored the tick (``recv_ts``), not when
the exchange stamped it: a frozen WebSocket must age out.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from datetime import datetime
from typing import Optional

from lib.fno.conventions import DEFAULT_TICK_SIZE
from lib.logging_util import get_logger

logger = get_logger("fno.quotes")


def _env_float(name: str, default: float) -> float:
    try:
        return float(os.environ.get(name, default))
    except (TypeError, ValueError):
        return default


ENTRY_QUOTE_MAX_AGE_S = _env_float("QUOTE_ENTRY_MAX_AGE_S", 120.0)
WS_FEED_MAX_AGE_S = _env_float("QUOTE_WS_FEED_MAX_AGE_S", 10.0)
WS_FEED_CLOCK_SKEW_S = 15.0
MARK_QUOTE_MAX_AGE_S = _env_float("QUOTE_MARK_MAX_AGE_S", 60.0)
STALE_HOLD_S = _env_float("QUOTE_STALE_HOLD_S", 120.0)
ENTRY_MAX_SPREAD_FRAC = _env_float("QUOTE_ENTRY_MAX_SPREAD_FRAC", 0.025)
MARK_MAX_SPREAD_FRAC = _env_float("QUOTE_MARK_MAX_SPREAD_FRAC", 0.10)
ENTRY_MIN_SPREAD_TICKS = 2.0
MARK_MIN_SPREAD_TICKS = 5.0


def _f(value) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return 0.0


def _epoch(value) -> Optional[float]:
    """Best-effort epoch seconds from a float, datetime or ISO-ish string."""
    if value is None or value == "":
        return None
    if isinstance(value, datetime):
        return value.timestamp()
    try:
        number = float(value)
        return number if number > 0 else None
    except (TypeError, ValueError) as exc:
        logger.debug("[quotes] timestamp %r is not numeric: %s", value, exc)
    try:
        return datetime.fromisoformat(str(value)).timestamp()
    except ValueError:
        return None


def _lenient_ts(value) -> Optional[float]:
    """Some ticks JSON-serialise a datetime as 'YYYY-MM-DD HH:MM:SS.ffffff'."""
    epoch = _epoch(value)
    if epoch is not None:
        return epoch
    try:
        return datetime.fromisoformat(str(value).replace("T", " ")).timestamp()
    except ValueError:
        return None


def max_spread_ticks(
    mid: float, tick_size: float, frac: float, floor_ticks: float
) -> float:
    if mid <= 0 or tick_size <= 0:
        return floor_ticks
    return max(floor_ticks, (frac * mid) / tick_size)


def socket_feed_healthy(state, last_tick_ts, now: float,
                        max_age_s: float = WS_FEED_MAX_AGE_S,
                        clock_skew_s: float = WS_FEED_CLOCK_SKEW_S) -> tuple[bool, str]:
    """Options-feed liveness from market-data's watchdog telemetry.

    Healthy means watchdog state ``normal`` and the last WS2 tick is fresh.
    This is the real frozen-feed detector; ``recv_ts`` per leg cannot tell an
    unchanged resting book from a dead socket.
    """
    st = (state or "").strip().lower()
    try:
        age = float(now) - float(last_tick_ts)
    except (TypeError, ValueError):
        return False, f"watchdog state={st or 'missing'}, ws2_last_tick missing"
    if st != "normal":
        return False, f"watchdog state={st or 'missing'} (ws2 tick age {age:.1f}s)"
    if age < -clock_skew_s or age > max_age_s:
        return False, f"ws2_last_tick age {age:.1f}s (limit {max_age_s:g}s)"
    return True, f"state=normal ws2 tick age {age:.1f}s"


@dataclass(frozen=True)
class LegQuote:
    bid: float
    ask: float
    bid_qty: int
    ask_qty: int
    last: float
    last_trade_ts: Optional[float]
    recv_ts: Optional[float]
    tick_size: float = DEFAULT_TICK_SIZE

    @classmethod
    def from_tick(cls, tick: dict, tick_size: float = DEFAULT_TICK_SIZE) -> "LegQuote":
        tick = tick or {}
        bid = _f(tick.get("bid"))
        ask = _f(tick.get("ask"))
        bid_qty = int(_f(tick.get("bid_qty1")))
        ask_qty = int(_f(tick.get("ask_qty1")))
        if (bid_qty <= 0 or ask_qty <= 0) and isinstance(tick.get("depth"), dict):
            depth = tick["depth"]
            bid_qty = bid_qty or _depth_qty(depth, "buy")
            ask_qty = ask_qty or _depth_qty(depth, "sell")
        recv_ts = _lenient_ts(tick.get("recv_ts"))
        if recv_ts is None:
            recv_ts = _lenient_ts(tick.get("timestamp"))
        return cls(
            bid=bid,
            ask=ask,
            bid_qty=bid_qty,
            ask_qty=ask_qty,
            last=_f(tick.get("ltp") or tick.get("last_price")),
            last_trade_ts=_lenient_ts(tick.get("last_trade_time")),
            recv_ts=recv_ts,
            tick_size=tick_size,
        )

    @property
    def two_sided(self) -> bool:
        return self.bid > 0 and self.ask > 0 and self.ask >= self.bid

    @property
    def mid(self) -> Optional[float]:
        if not self.two_sided:
            return None
        return (self.bid + self.ask) / 2.0

    @property
    def spread_ticks(self) -> Optional[float]:
        if not self.two_sided or self.tick_size <= 0:
            return None
        return (self.ask - self.bid) / self.tick_size

    def age_s(self, now: float) -> Optional[float]:
        if self.recv_ts is None:
            return None
        return max(0.0, float(now) - self.recv_ts)

    def _within_spread(self, frac: float, floor_ticks: float) -> bool:
        mid = self.mid
        if mid is None:
            return False
        limit = max_spread_ticks(mid, self.tick_size, frac, floor_ticks)
        return (self.spread_ticks or 0.0) <= limit

    @property
    def entry_spread_ok(self) -> bool:
        return self.two_sided and self._within_spread(
            ENTRY_MAX_SPREAD_FRAC, ENTRY_MIN_SPREAD_TICKS
        )

    def entry_ok(self, now: float, min_qty: int = 0) -> bool:
        age = self.age_s(now)
        if age is None or age > ENTRY_QUOTE_MAX_AGE_S:
            return False
        if not self.entry_spread_ok:
            return False
        return self.bid_qty >= min_qty and self.ask_qty >= min_qty

    def mark_ok(self, now: float) -> bool:
        age = self.age_s(now)
        if age is None or age > MARK_QUOTE_MAX_AGE_S:
            return False
        return self._within_spread(MARK_MAX_SPREAD_FRAC, MARK_MIN_SPREAD_TICKS)

    def mark(self, now: float) -> Optional[float]:
        return self.mid if self.mark_ok(now) else None

    def touch(self, side: str) -> Optional[float]:
        """Price for a new order in direction ``side`` (SELL hits bid, BUY lifts ask)."""
        if not self.two_sided:
            return None
        return self.bid if side == "SELL" else self.ask

    def liquidation_price(self, position_side: str) -> Optional[float]:
        """Price to CLOSE an open leg: short (SELL) leg is bought at ask,
        long (BUY) leg is sold at bid."""
        if not self.two_sided:
            return None
        return self.ask if position_side == "SELL" else self.bid


def _depth_qty(depth: dict, side: str) -> int:
    try:
        levels = depth.get(side) or []
        return int(_f(levels[0].get("quantity"))) if levels else 0
    except (AttributeError, TypeError, IndexError):
        return 0
