"""Instrument master for market-data.

One cached source for the exchange instrument dump: segments, expiries,
strikes, lots and tokens. Startup and the daily contract roll read expiries
from here (never from "the first row of the dump", which can be a contract
that already expired).

The dump endpoint is public (no auth) and large; it is cached and refreshed at
most every ``ttl_seconds`` unless a caller forces it.
"""

from __future__ import annotations

import threading
import time
from datetime import date
from typing import Callable, Iterable

import pandas as pd

from lib.logging_util import get_logger

logger = get_logger("market-data.instruments")

OPTION_SEGMENTS = ("NFO-OPT", "BFO-OPT")
FUTURES_SEGMENTS = ("NFO-FUT", "BFO-FUT")


def expiry_date(value) -> date | None:
    """Normalise a pandas/datetime/date/ISO expiry to ``date``."""
    if value is None:
        return None
    if isinstance(value, pd.Timestamp):
        return None if pd.isna(value) else value.date()
    if isinstance(value, date):
        return value
    try:
        return date.fromisoformat(str(value)[:10])
    except (TypeError, ValueError):
        return None


def expiries_on_or_after(expiries: Iterable, today: date) -> list[date]:
    """Sorted future expiries; expired contracts in the dump are ignored."""
    days = {d for d in (expiry_date(value) for value in expiries) if d and d >= today}
    return sorted(days)


class InstrumentMaster:
    def __init__(
        self,
        kite,
        ttl_seconds: float = 900.0,
        now_fn: Callable[[], float] | None = None,
    ):
        self._kite = kite
        self._ttl = float(ttl_seconds)
        self._now = now_fn or time.monotonic
        self._lock = threading.RLock()
        self._frame: pd.DataFrame | None = None
        self._fetched_at = 0.0

    @property
    def fetched_at(self) -> float:
        return self._fetched_at

    def refresh(self, force: bool = False) -> pd.DataFrame:
        with self._lock:
            fresh = (
                self._frame is not None and (self._now() - self._fetched_at) < self._ttl
            )
            if fresh and not force:
                return self._frame
            rows = self._kite.instruments()
            frame = pd.DataFrame(rows)
            if frame.empty:
                logger.warning("[instruments] exchange dump returned no rows")
            self._frame = frame
            self._fetched_at = self._now()
            logger.info("[instruments] refreshed: %d rows", len(frame))
            return frame

    def _segment(self, segments: tuple[str, ...], refresh: bool = True) -> pd.DataFrame:
        frame = self.refresh() if refresh else (self._frame if self._frame is not None else self.refresh())
        if frame.empty or "segment" not in frame.columns:
            return pd.DataFrame()
        return frame[frame["segment"].isin(segments)].copy()

    def options(self, refresh: bool = True) -> pd.DataFrame:
        return self._segment(OPTION_SEGMENTS, refresh=refresh)

    def futures(self, refresh: bool = True) -> pd.DataFrame:
        return self._segment(FUTURES_SEGMENTS, refresh=refresh)

    def option_expiries(self, symbol: str, today: date | None = None,
                        refresh: bool = True) -> list[date]:
        today = today or date.today()
        frame = self.options(refresh=refresh)
        if frame.empty or "name" not in frame.columns:
            return []
        return expiries_on_or_after(frame.loc[frame["name"] == symbol, "expiry"], today)

    def futures_expiries(self, symbol: str, today: date | None = None) -> list[date]:
        today = today or date.today()
        frame = self.futures()
        if frame.empty or "name" not in frame.columns:
            return []
        return expiries_on_or_after(frame.loc[frame["name"] == symbol, "expiry"], today)
