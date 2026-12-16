from __future__ import annotations

from dataclasses import dataclass

from .book import DayBook, next_strike, strikes_at_or_beyond

FAMILIES = ("iron_condor", "put_spread", "call_spread")


@dataclass(frozen=True)
class Leg:
    strike: float
    side: str
    action: str


@dataclass(frozen=True)
class Structure:
    family: str
    legs: tuple[Leg, ...]
    width: float
    short_put: float | None = None
    short_call: float | None = None
    long_put: float | None = None
    long_call: float | None = None


def _short_strike(book: DayBook, index: int, side: str, stripe: str, target: float) -> float | None:
    return strikes_at_or_beyond(book.liquid_strikes(index, side), target, stripe)


def _long_strike(book: DayBook, index: int, side: str, stripe: str, target: float,
                 short: float) -> float | None:
    liquid = book.liquid_strikes(index, side)
    strike = strikes_at_or_beyond(liquid, target, stripe)
    if strike is None:
        if not liquid:
            return None
        strike = liquid[0] if stripe == "down" else liquid[-1]
    if stripe == "down" and strike >= short:
        strike = next_strike(liquid, short, "down")
    if stripe == "up" and strike <= short:
        strike = next_strike(liquid, short, "up")
    return strike


def build_structure(
    book: DayBook,
    index: int,
    family: str,
    short_f: float,
    wing_f: float,
) -> Structure | None:
    if family not in FAMILIES:
        raise ValueError(f"unknown family {family!r}")
    if short_f <= 0 or wing_f <= 0:
        return None
    spot = book.spots[index]
    straddle = book.straddles[index]
    short_put = short_call = long_put = long_call = None
    if family in ("iron_condor", "put_spread"):
        short_put = _short_strike(book, index, "PE", "down", spot - short_f * straddle)
        if short_put is None:
            return None
        long_put = _long_strike(
            book, index, "PE", "down", spot - (short_f + wing_f) * straddle, short_put,
        )
        if long_put is None or long_put >= short_put:
            return None
    if family in ("iron_condor", "call_spread"):
        short_call = _short_strike(book, index, "CE", "up", spot + short_f * straddle)
        if short_call is None:
            return None
        long_call = _long_strike(
            book, index, "CE", "up", spot + (short_f + wing_f) * straddle, short_call,
        )
        if long_call is None or long_call <= short_call:
            return None

    if family == "iron_condor":
        if not (long_put < short_put < spot < short_call < long_call):
            return None
        width = max(short_put - long_put, long_call - short_call)
        legs = (
            Leg(short_put, "PE", "SELL"),
            Leg(long_put, "PE", "BUY"),
            Leg(short_call, "CE", "SELL"),
            Leg(long_call, "CE", "BUY"),
        )
    elif family == "put_spread":
        if not (long_put < short_put < spot):
            return None
        width = short_put - long_put
        legs = (Leg(short_put, "PE", "SELL"), Leg(long_put, "PE", "BUY"))
    else:
        if not (spot < short_call < long_call):
            return None
        width = long_call - short_call
        legs = (Leg(short_call, "CE", "SELL"), Leg(long_call, "CE", "BUY"))
    if width <= 0:
        return None
    return Structure(
        family=family,
        legs=legs,
        width=width,
        short_put=short_put,
        short_call=short_call,
        long_put=long_put,
        long_call=long_call,
    )
