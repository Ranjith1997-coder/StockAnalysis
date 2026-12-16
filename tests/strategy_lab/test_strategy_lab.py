from __future__ import annotations

from datetime import datetime, timedelta

import pytest

from tools.strategy_lab.book import DayBook, Quote
from tools.strategy_lab.grid import configs, day_gate
from tools.strategy_lab.simulate import simulate_trade
from tools.strategy_lab.structures import Leg, Structure, build_structure


def _book(times, spots, straddles, quotes, symbol="NIFTY", date="2026-12-10",
          expiry="2026-12-15", lot_size=75):
    return DayBook(
        symbol=symbol, date=date, expiry=expiry, lot_size=lot_size,
        times=times, spots=spots, straddles=straddles, quotes=quotes,
    )


def _quote(ltp, bid, ask):
    return Quote(ltp=ltp, bid=bid, ask=ask)


def _ic_quotes(short_bid=2.0, short_ask=2.2, long_bid=0.4, long_ask=0.5):
    return {
        (90.0, "PE"): _quote((short_bid + short_ask) / 2, short_bid, short_ask),
        (85.0, "PE"): _quote((long_bid + long_ask) / 2, long_bid, long_ask),
        (110.0, "CE"): _quote((short_bid + short_ask) / 2, short_bid, short_ask),
        (115.0, "CE"): _quote((long_bid + long_ask) / 2, long_bid, long_ask),
    }


def _strikes_quotes(missing=None):
    quotes = _ic_quotes()
    if missing:
        quotes.pop(missing)
    return quotes


def _base_book(quotes, *, straddle=10.0):
    start = datetime(2026, 12, 10, 9, 45)
    times = [start, start + timedelta(minutes=5), start + timedelta(minutes=10),
             datetime(2026, 12, 10, 15, 15)]
    return _book(times, [100.0] * 4, [straddle] * 4, quotes)


def test_structure_selection_rounds_to_listed_strikes():
    book = _base_book([{}] * 4)
    strikes = [80, 85, 90, 95, 100, 105, 110, 115, 120]
    for index in range(4):
        book.quotes[index] = {(strike, side): _quote(1, 1, 1)
                              for strike in strikes for side in ("CE", "PE")}
    structure = build_structure(book, 0, "iron_condor", 1.0, 0.5)
    assert structure is not None
    assert structure.short_put == 90
    assert structure.long_put == 85
    assert structure.short_call == 110
    assert structure.long_call == 115
    assert structure.width == 5


def test_structure_nudges_when_wing_collides():
    book = _base_book([{}] * 4)
    strikes = [80, 85, 90, 95, 100, 105, 110, 115, 120]
    for index in range(4):
        book.quotes[index] = {(strike, side): _quote(1, 1, 1)
                              for strike in strikes for side in ("CE", "PE")}
    structure = build_structure(book, 0, "put_spread", 0.6, 0.05)
    assert structure is not None
    assert structure.short_put == 90
    assert structure.long_put == 85


def test_target_exit_uses_touch_prices_and_zero_costs():
    book = _base_book([
        _ic_quotes(short_bid=2.0, short_ask=2.2, long_bid=0.4, long_ask=0.5),
        _ic_quotes(short_bid=1.4, short_ask=1.6, long_bid=0.2, long_ask=0.3),
        _ic_quotes(short_bid=0.8, short_ask=0.9, long_bid=0.2, long_ask=0.3),
        _ic_quotes(),
    ])
    structure = build_structure(book, 0, "iron_condor", 1.0, 0.5)
    result = simulate_trade(book, structure, 0, "09:45", target=0.5, stop_mult=1.0,
                            cost_model=lambda trades, qty: 0.0)
    assert result.status == "ok"
    assert result.credit_per_unit == pytest.approx(3.0)
    assert result.max_loss_per_unit == pytest.approx(2.0)
    assert result.exit_reason == "target"
    assert result.exit_ts == book.times[2]
    assert result.net_pnl == pytest.approx(120.0)


def test_stop_exit_beats_target_on_same_snapshot():
    book = _base_book([
        _ic_quotes(),
        _ic_quotes(short_bid=3.6, short_ask=3.8, long_bid=1.1, long_ask=1.3),
        _ic_quotes(short_bid=0.1, short_ask=0.2, long_bid=0.0, long_ask=0.1),
        _ic_quotes(),
    ])
    structure = build_structure(book, 0, "iron_condor", 1.0, 0.5)
    result = simulate_trade(book, structure, 0, "09:45", target=0.5, stop_mult=0.7,
                            cost_model=lambda trades, qty: 0.0)
    assert result.status == "ok"
    assert result.exit_reason == "stop"
    assert result.net_pnl == pytest.approx(-180.0)
    assert result.mae_ratio >= 1.7


def test_time_square_off_at_1515():
    book = _base_book([_ic_quotes()] * 4)
    structure = build_structure(book, 0, "iron_condor", 1.0, 0.5)
    result = simulate_trade(book, structure, 0, "09:45", target=0.5, stop_mult=5.0,
                            cost_model=lambda trades, qty: 0.0)
    assert result.status == "ok"
    assert result.exit_reason == "time"
    assert result.exit_ts.time().strftime("%H:%M") == "15:15"
    assert result.net_pnl == pytest.approx(-45.0)


def test_missing_exit_quote_carries_forward_last_price():
    book = _base_book([
        _ic_quotes(),
        _strikes_quotes(missing=(85.0, "PE")),
        _ic_quotes(short_bid=0.8, short_ask=1.0, long_bid=0.1, long_ask=0.2),
        _ic_quotes(),
    ])
    structure = build_structure(book, 0, "iron_condor", 1.0, 0.5)
    result = simulate_trade(book, structure, 0, "09:45", target=0.5, stop_mult=1.0,
                            cost_model=lambda trades, qty: 0.0)
    assert result.status == "ok"
    assert result.exit_reason in {"target", "time"}


def test_entry_requires_touch_price():
    quotes = _ic_quotes(short_bid=0.0, short_ask=2.2, long_bid=0.4, long_ask=0.5)
    book = _base_book([quotes] * 4)
    structure = Structure(
        family="iron_condor", width=5.0,
        legs=(
            Leg(90.0, "PE", "SELL"), Leg(85.0, "PE", "BUY"),
            Leg(110.0, "CE", "SELL"), Leg(115.0, "CE", "BUY"),
        ),
    )
    result = simulate_trade(book, structure, 0, "09:45", target=0.5, stop_mult=1.0,
                            cost_model=lambda trades, qty: 0.0)
    assert result.status == "skipped"
    assert result.reason == "entry_no_touch"


def test_day_gate_rejects_stale_expiry_and_implausible_straddle():
    quotes = [_ic_quotes()] * 600
    times = [datetime(2026, 12, 10, 9, 15) + timedelta(seconds=30 * i) for i in range(600)]
    stale = _book(times, [100.0] * 600, [10.0] * 600, quotes,
                  date="2026-12-10", expiry="2026-12-09")
    assert day_gate(stale) == "stale_expiry"
    wild = _book(times, [100.0] * 600, [2000.0] * 600, quotes,
                 date="2026-12-10", expiry="2026-12-15")
    assert day_gate(wild) == "implausible_straddle"
    fine = _book(times, [100.0] * 600, [10.0] * 600, quotes,
                 date="2026-12-10", expiry="2026-12-15")
    assert day_gate(fine) is None


def test_grid_has_expected_size():
    assert len(configs()) == 3 * 4 * 3 * 3 * 3 * 2 * 3


def test_put_spread_does_not_need_call_wing():
    book = _base_book([{}] * 4)
    strikes = [80, 85, 90, 95, 100, 105, 110, 115, 120]
    for index in range(4):
        book.quotes[index] = {(strike, "PE"): _quote(1, 1, 1) for strike in strikes}
    structure = build_structure(book, 0, "put_spread", 1.0, 0.5)
    assert structure is not None
    assert structure.short_put == 90
    assert structure.long_put == 85
    assert structure.short_call is None
    assert build_structure(book, 0, "iron_condor", 1.0, 0.5) is None


def test_wing_clamps_to_liquid_extreme():
    book = _base_book([{}] * 4)
    strikes = [80, 85, 90, 95, 100, 105, 110, 115, 120]
    for index in range(4):
        book.quotes[index] = {(strike, "PE"): _quote(1, 1, 1) for strike in strikes}
    structure = build_structure(book, 0, "put_spread", 1.0, 2.0)
    assert structure is not None
    assert structure.short_put == 90
    assert structure.long_put == 80


def test_configurable_square_off_time():
    from datetime import time
    book = _base_book([_ic_quotes()] * 4)
    structure = build_structure(book, 0, "iron_condor", 1.0, 0.5)
    result = simulate_trade(book, structure, 0, "09:45", target=0.5, stop_mult=5.0,
                            cost_model=lambda trades, qty: 0.0, square_off=time(9, 52))
    assert result.status == "ok"
    assert result.exit_reason == "time"
    assert result.exit_ts.time().strftime("%H:%M") == "09:55"
