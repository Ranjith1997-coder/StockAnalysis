"""InstrumentMaster: cached exchange dump with expiry selection that ignores
contracts which have already expired."""

from __future__ import annotations

from datetime import date

import pandas as pd

from services.market_data.instruments import (
    InstrumentMaster,
    expiries_on_or_after,
    expiry_date,
)


class _FakeKite:
    def __init__(self, rows):
        self.rows = rows
        self.calls = 0

    def instruments(self):
        self.calls += 1
        return self.rows


def _rows():
    return [
        {
            "instrument_token": 1,
            "segment": "NFO-OPT",
            "name": "NIFTY",
            "expiry": date(2026, 12, 1),
            "strike": 24000,
            "instrument_type": "CE",
            "tradingsymbol": "NIFTY26DEC24000CE",
        },
        {
            "instrument_token": 2,
            "segment": "NFO-OPT",
            "name": "NIFTY",
            "expiry": date(2026, 12, 15),
            "strike": 24000,
            "instrument_type": "CE",
            "tradingsymbol": "NIFTY26DEC15_24000CE",
        },
        {
            "instrument_token": 3,
            "segment": "NFO-OPT",
            "name": "NIFTY",
            "expiry": date(2026, 12, 22),
            "strike": 24000,
            "instrument_type": "PE",
            "tradingsymbol": "NIFTY26DEC22_24000PE",
        },
        {
            "instrument_token": 4,
            "segment": "BFO-OPT",
            "name": "SENSEX",
            "expiry": date(2026, 12, 17),
            "strike": 80000,
            "instrument_type": "CE",
            "tradingsymbol": "SENSEX26DEC80000CE",
        },
        {
            "instrument_token": 5,
            "segment": "NFO-FUT",
            "name": "NIFTY",
            "expiry": date(2026, 12, 24),
            "strike": 0,
            "instrument_type": "FUT",
            "tradingsymbol": "NIFTY26DECFUT",
        },
        {
            "instrument_token": 6,
            "segment": "NFO-FUT",
            "name": "NIFTY",
            "expiry": date(2027, 1, 28),
            "strike": 0,
            "instrument_type": "FUT",
            "tradingsymbol": "NIFTY27JANFUT",
        },
        {
            "instrument_token": 7,
            "segment": "NSE",
            "name": "INFY",
            "expiry": None,
            "strike": 0,
            "instrument_type": "",
            "tradingsymbol": "INFY",
        },
    ]


def test_refresh_caches_until_forced():
    now = [1000.0]
    kite = _FakeKite(_rows())
    master = InstrumentMaster(kite, ttl_seconds=900, now_fn=lambda: now[0])

    master.refresh()
    master.refresh()
    assert kite.calls == 1

    now[0] += 901
    master.refresh()
    assert kite.calls == 2

    master.refresh(force=True)
    assert kite.calls == 3


def test_options_and_futures_split_by_segment():
    master = InstrumentMaster(_FakeKite(_rows()), ttl_seconds=0)
    assert set(master.options()["segment"]) == {"NFO-OPT", "BFO-OPT"}
    assert set(master.futures()["segment"]) == {"NFO-FUT"}


def test_expiries_exclude_expired_contracts():
    master = InstrumentMaster(_FakeKite(_rows()), ttl_seconds=0)
    today = date(2026, 12, 15)
    assert master.option_expiries("NIFTY", today) == [
        date(2026, 12, 15),
        date(2026, 12, 22),
    ]
    assert master.option_expiries("SENSEX", today) == [date(2026, 12, 17)]
    assert master.futures_expiries("NIFTY", today) == [
        date(2026, 12, 24),
        date(2027, 1, 28),
    ]


def test_expiry_normalisation_handles_pandas_and_strings():
    assert expiry_date(pd.Timestamp("2026-12-15")) == date(2026, 12, 15)
    assert expiry_date("2026-12-15 00:00:00") == date(2026, 12, 15)
    assert expiry_date(None) is None
    assert expiry_date("not-a-date") is None
    assert expiries_on_or_after(
        [pd.Timestamp("2026-12-01"), "2026-12-16", None], date(2026, 12, 15)
    ) == [date(2026, 12, 16)]


def test_empty_dump_is_safe():
    master = InstrumentMaster(_FakeKite([]), ttl_seconds=0)
    assert master.options().empty
    assert master.option_expiries("NIFTY", date(2026, 12, 15)) == []
