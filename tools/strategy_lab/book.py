from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import datetime, time
from typing import Iterable

from tools.options_backtest.loader import DayData, Snapshot
from tools.options_backtest.context import DEFAULT_LOT_SIZES


@dataclass(frozen=True)
class Quote:
    ltp: float
    bid: float
    ask: float
    oi: float = 0.0

    def fill(self, action: str) -> tuple[float | None, bool]:
        touch = self.ask if action == "BUY" else self.bid
        try:
            touch = float(touch or 0.0)
        except (TypeError, ValueError):
            touch = 0.0
        if touch > 0:
            return touch, True
        try:
            last = float(self.ltp or 0.0)
        except (TypeError, ValueError):
            last = 0.0
        return (last, False) if last > 0 else (None, False)


def _number(value) -> float | None:
    try:
        if value is None:
            return None
        number = float(value)
        return number if math.isfinite(number) else None
    except (TypeError, ValueError):
        return None


@dataclass
class DayBook:
    symbol: str
    date: str
    expiry: str
    lot_size: int
    times: list[datetime]
    spots: list[float]
    straddles: list[float]
    quotes: list[dict[tuple[float, str], Quote]]

    @classmethod
    def from_day(cls, day: DayData, lot_size: int | None = None,
                 include_cas: bool = False) -> "DayBook":
        snapshots: list[Snapshot] = day.snapshots(include_cas=include_cas)
        times: list[datetime] = []
        spots: list[float] = []
        straddles: list[float] = []
        quotes: list[dict[tuple[float, str], Quote]] = []
        for snap in snapshots:
            if snap.spot <= 0:
                continue
            book: dict[tuple[float, str], Quote] = {}
            for row in snap.frame.itertuples(index=False):
                strike = _number(row.strike)
                if strike is None:
                    continue
                book[(strike, str(row.side))] = Quote(
                    ltp=_number(row.ltp) or 0.0,
                    bid=_number(row.bid) or 0.0,
                    ask=_number(row.ask) or 0.0,
                    oi=_number(getattr(row, "oi", None)) or 0.0,
                )
            straddle = _number(snap.ctx.get("atm_straddle"))
            if straddle is None or straddle <= 0:
                atm = _number(snap.ctx.get("atm_strike"))
                if atm is not None:
                    ce, _ = book.get((atm, "CE"), Quote(0, 0, 0)).fill("BUY")
                    pe, _ = book.get((atm, "PE"), Quote(0, 0, 0)).fill("BUY")
                    if ce and pe:
                        straddle = ce + pe
            if not straddle or straddle <= 0:
                continue
            times.append(snap.ts)
            spots.append(snap.spot)
            straddles.append(straddle)
            quotes.append(book)
        expiry = snapshots[0].expiry if snapshots else ""
        return cls(
            symbol=day.symbol,
            date=day.date,
            expiry=expiry,
            lot_size=lot_size or DEFAULT_LOT_SIZES.get(day.symbol, 75),
            times=times,
            spots=spots,
            straddles=straddles,
            quotes=quotes,
        )

    def index_at_or_after(self, when: time) -> int | None:
        for index, ts in enumerate(self.times):
            if ts.time() >= when:
                return index
        return None

    def strikes(self, index: int) -> list[float]:
        return sorted({strike for strike, _ in self.quotes[index]})

    def liquid_strikes(self, index: int, side: str) -> list[float]:
        return sorted({
            strike for (strike, option_side), quote in self.quotes[index].items()
            if option_side == side and quote.bid > 0 and quote.ask > 0 and quote.ltp > 0
        })

    def fill(self, index: int, strike: float, side: str, action: str) -> tuple[float | None, bool]:
        quote = self.quotes[index].get((strike, side))
        return quote.fill(action) if quote else (None, False)

    def quote(self, index: int, strike: float, side: str) -> Quote | None:
        return self.quotes[index].get((strike, side))

    def __len__(self) -> int:
        return len(self.times)


def strikes_at_or_beyond(strikes: Iterable[float], target: float, direction: str) -> float | None:
    ordered = sorted(strikes)
    if direction == "down":
        candidates = [strike for strike in ordered if strike <= target]
        return candidates[-1] if candidates else None
    candidates = [strike for strike in ordered if strike >= target]
    return candidates[0] if candidates else None


def next_strike(strikes: Iterable[float], strike: float, direction: str) -> float | None:
    ordered = sorted(set(strikes))
    if strike not in ordered:
        return None
    index = ordered.index(strike)
    if direction == "down":
        return ordered[index - 1] if index > 0 else None
    return ordered[index + 1] if index + 1 < len(ordered) else None
