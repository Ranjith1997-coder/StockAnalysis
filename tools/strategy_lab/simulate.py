from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, time
from typing import Callable

from services.paper_trading.models import compute_transaction_costs, exchange_charges_pct_for

from .book import DayBook, Quote
from .structures import Leg, Structure

SQUARE_OFF = time(15, 15)
LATEST_ENTRY = time(14, 0)

CostModel = Callable[[list[tuple[float, str]], int], float]


def cost_model_for(symbol: str) -> CostModel:
    exchange_pct = exchange_charges_pct_for(symbol)

    def model(trades: list[tuple[float, str]], qty: int) -> float:
        return compute_transaction_costs(
            trades, qty, exchange_charges_pct=exchange_pct,
        )

    return model


@dataclass
class TradeResult:
    symbol: str
    date: str
    family: str
    short_f: float
    wing_f: float
    entry_label: str
    target: float
    stop_mult: float
    trend: str = ""
    status: str = "ok"
    reason: str = ""
    entry_ts: datetime | None = None
    exit_ts: datetime | None = None
    exit_reason: str = ""
    expiry: str = ""
    spot_entry: float = 0.0
    straddle_entry: float = 0.0
    qty: int = 0
    width: float = 0.0
    credit_per_unit: float = 0.0
    max_loss_per_unit: float = 0.0
    max_loss_rs: float = 0.0
    entry_cost: float = 0.0
    exit_cost: float = 0.0
    gross_pnl: float = 0.0
    net_pnl: float = 0.0
    r_multiple: float = 0.0
    mae_ratio: float = 0.0
    mfe_ratio: float = 1.0
    day_move: float = 0.0
    entry_touch: bool = False
    exit_touch_legs: int = 0
    short_put: float | None = None
    short_call: float | None = None
    long_put: float | None = None
    long_call: float | None = None


def _closing_action(action: str) -> str:
    return "BUY" if action == "SELL" else "SELL"


def _entry_fills(
    book: DayBook, index: int, legs: tuple[Leg, ...],
) -> tuple[list[float] | None, bool, str]:
    fills: list[float] = []
    touched = True
    for leg in legs:
        price, touch = book.fill(index, leg.strike, leg.side, leg.action)
        if price is None:
            return None, False, "entry_no_quote"
        fills.append(price)
        touched = touched and touch
    return fills, touched, ""


def _debit_at(
    last: dict[tuple[float, str], Quote], legs: tuple[Leg, ...],
) -> tuple[float | None, int]:
    debit = 0.0
    touches = 0
    for leg in legs:
        quote = last.get((leg.strike, leg.side))
        if quote is None:
            return None, 0
        price, touch = quote.fill(_closing_action(leg.action))
        if price is None:
            return None, 0
        touches += int(touch)
        debit += price if leg.action == "SELL" else -price
    return debit, touches


def simulate_trade(
    book: DayBook,
    structure: Structure,
    entry_index: int,
    entry_label: str,
    target: float,
    stop_mult: float,
    cost_model: CostModel | None = None,
    square_off: time = SQUARE_OFF,
) -> TradeResult:
    qty = book.lot_size
    costs = cost_model or cost_model_for(book.symbol)
    result = TradeResult(
        symbol=book.symbol,
        date=book.date,
        family=structure.family,
        short_f=0.0,
        wing_f=0.0,
        entry_label=entry_label,
        target=target,
        stop_mult=stop_mult,
        expiry=book.expiry,
        qty=qty,
        width=structure.width,
        short_put=structure.short_put,
        short_call=structure.short_call,
        long_put=structure.long_put,
        long_call=structure.long_call,
    )
    if entry_index >= len(book) - 1:
        result.status, result.reason = "skipped", "no_exit_window"
        return result
    if book.times[entry_index].time() > LATEST_ENTRY:
        result.status, result.reason = "skipped", "late_entry"
        return result

    fills, touched, reason = _entry_fills(book, entry_index, structure.legs)
    if fills is None:
        result.status, result.reason = "skipped", reason
        return result
    if not touched:
        result.status, result.reason = "skipped", "entry_no_touch"
        return result
    gross = sum(
        fill if leg.action == "SELL" else -fill
        for leg, fill in zip(structure.legs, fills)
    )
    if gross <= 0:
        result.status, result.reason = "skipped", "nonpositive_credit"
        return result
    max_loss_per_unit = structure.width - gross
    if max_loss_per_unit <= 0:
        result.status, result.reason = "skipped", "credit_exceeds_width"
        return result

    entry_cost = costs(
        [(fill, leg.action) for leg, fill in zip(structure.legs, fills)], qty,
    )
    result.entry_ts = book.times[entry_index]
    result.spot_entry = book.spots[entry_index]
    result.straddle_entry = book.straddles[entry_index]
    result.credit_per_unit = gross
    result.max_loss_per_unit = max_loss_per_unit
    result.max_loss_rs = max_loss_per_unit * qty
    result.entry_cost = entry_cost
    result.entry_touch = True

    last: dict[tuple[float, str], Quote] = {}
    for leg in structure.legs:
        quote = book.quote(entry_index, leg.strike, leg.side)
        if quote is not None:
            last[(leg.strike, leg.side)] = quote

    exit_index: int | None = None
    exit_reason = ""
    exit_debit: float | None = None
    exit_touches = 0
    mae = 0.0
    mfe = 1.0
    for index in range(entry_index + 1, len(book)):
        for leg in structure.legs:
            quote = book.quote(index, leg.strike, leg.side)
            if quote is not None:
                last[(leg.strike, leg.side)] = quote
        debit, touches = _debit_at(last, structure.legs)
        if debit is None:
            continue
        ratio = debit / gross
        mae = max(mae, ratio)
        mfe = min(mfe, ratio)
        if ratio >= 1.0 + stop_mult:
            exit_index, exit_reason, exit_debit, exit_touches = index, "stop", debit, touches
            break
        if ratio <= 1.0 - target:
            exit_index, exit_reason, exit_debit, exit_touches = index, "target", debit, touches
            break
        if book.times[index].time() >= square_off or index == len(book) - 1:
            exit_index, exit_reason, exit_debit, exit_touches = index, "time", debit, touches
            break
    if exit_index is None or exit_debit is None:
        result.status, result.reason = "skipped", "no_exit_quote"
        return result

    closing = [
        (last[(leg.strike, leg.side)].fill(_closing_action(leg.action))[0], _closing_action(leg.action))
        for leg in structure.legs
    ]
    if any(price is None for price, _ in closing):
        result.status, result.reason = "skipped", "no_exit_quote"
        return result
    exit_cost = costs(
        [(float(price), action) for price, action in closing], qty,
    )
    net_pnl = (gross - exit_debit) * qty - entry_cost - exit_cost
    result.exit_ts = book.times[exit_index]
    result.exit_reason = exit_reason
    result.exit_cost = exit_cost
    result.gross_pnl = (gross - exit_debit) * qty
    result.net_pnl = net_pnl
    result.r_multiple = net_pnl / result.max_loss_rs if result.max_loss_rs else 0.0
    result.mae_ratio = mae
    result.mfe_ratio = mfe
    result.exit_touch_legs = exit_touches
    return result
