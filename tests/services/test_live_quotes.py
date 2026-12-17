"""Tests for exchange-local live quote calculation (world/commodity/FX)."""
from __future__ import annotations

import json
from zoneinfo import ZoneInfo

import pandas as pd

from lib import live_quotes
from services.ui import read_models as rm
from services.ui.settings import Settings
from tests.services.ui_fakes import FakeRedis

NY = ZoneInfo("America/New_York")
IST = ZoneInfo("Asia/Kolkata")
TOKYO = ZoneInfo("Asia/Tokyo")
LONDON = ZoneInfo("Europe/London")


def _frame(closes: dict[pd.Timestamp, float]) -> pd.DataFrame:
    idx = pd.DatetimeIndex(list(closes.keys()))
    return pd.DataFrame({"Close": list(closes.values())}, index=idx)


def _ist_frame(points: list[tuple[pd.Timestamp, float]]) -> pd.DataFrame:
    closes = {pd.Timestamp(ts).tz_convert(IST): val for ts, val in points}
    return _frame(closes)


def _daily(points: dict[str, float]) -> pd.DataFrame:
    idx = pd.DatetimeIndex([pd.Timestamp(day) for day in points.keys()])
    return pd.DataFrame({"Close": list(points.values())}, index=idx)


def test_us_session_uses_exchange_local_prev_close_not_ist_midnight():
    intraday = _ist_frame([
        (pd.Timestamp("2026-12-15 10:00", tz=NY), 6900.0),
        (pd.Timestamp("2026-12-15 15:45", tz=NY), 6895.0),
        (pd.Timestamp("2026-12-16 12:00", tz=NY), 6950.0),
        (pd.Timestamp("2026-12-16 13:15", tz=NY), 6936.0),
        (pd.Timestamp("2026-12-16 15:45", tz=NY), 6974.08),
        (pd.Timestamp("2026-12-17 12:00", tz=NY), 7172.08),
    ])
    daily = _daily({"2026-12-15": 6900.0, "2026-12-16": 6974.08, "2026-12-17": 7175.86})
    q = live_quotes.calculate_live_quote(intraday, daily, "SPX", is_open=True)
    assert q["price"] == 7172.08
    assert q["prev_close"] == 6974.08
    assert q["chg_pct"] == 2.84


def test_daily_lag_uses_intraday_price_and_last_daily_close():
    intraday = _frame({
        pd.Timestamp("2026-12-16 15:15", tz=TOKYO): 58064.75,
        pd.Timestamp("2026-12-17 15:15", tz=TOKYO): 59689.06,
    })
    daily = _daily({"2026-12-15": 58198.21, "2026-12-16": 58033.11})
    q = live_quotes.calculate_live_quote(intraday, daily, "NIKKEI", is_open=False)
    assert q["price"] == 59689.06
    assert q["prev_close"] == 58033.11
    assert q["chg_pct"] == 2.85


def test_closed_market_uses_official_daily_close():
    intraday = _frame({
        pd.Timestamp("2026-12-16 16:15", tz=LONDON): 10501.52,
        pd.Timestamp("2026-12-17 16:15", tz=LONDON): 10589.24,
    })
    daily = _daily({"2026-12-16": 10496.6, "2026-12-17": 10596.25})
    closed = live_quotes.calculate_live_quote(intraday, daily, "FTSE", is_open=False)
    assert closed["price"] == 10596.25
    assert closed["prev_close"] == 10496.6
    assert closed["chg_pct"] == 0.95
    open_q = live_quotes.calculate_live_quote(intraday, daily, "FTSE", is_open=True)
    assert open_q["price"] == 10589.24
    assert open_q["chg_pct"] == 0.88


def test_fallback_without_daily_groups_by_local_session():
    intraday = _ist_frame([
        (pd.Timestamp("2026-12-15 15:45", tz=NY), 6900.0),
        (pd.Timestamp("2026-12-16 13:15", tz=NY), 6936.0),
        (pd.Timestamp("2026-12-16 15:45", tz=NY), 6974.08),
        (pd.Timestamp("2026-12-17 12:00", tz=NY), 7172.08),
    ])
    q = live_quotes.calculate_live_quote(intraday, None, "SPX", is_open=True)
    assert q["price"] == 7172.08
    assert q["prev_close"] == 6974.08
    assert q["chg_pct"] == 2.84


def test_market_timezone_maps_aliases_and_venues():
    assert live_quotes.market_timezone("^GSPC") == "America/New_York"
    assert live_quotes.market_timezone("SPX") == "America/New_York"
    assert live_quotes.market_timezone("NIKKEI") == "Asia/Tokyo"
    assert live_quotes.market_timezone("^HSI") == "Asia/Hong_Kong"
    assert live_quotes.market_timezone("FTSE") == "Europe/London"
    assert live_quotes.market_timezone("GOLD") == "America/New_York"
    assert live_quotes.market_timezone("USDINR") == "America/New_York"
    assert live_quotes.market_timezone("^TNX") == "America/New_York"
    assert live_quotes.market_timezone("DX-Y.NYB") == "America/New_York"
    assert live_quotes.market_timezone("^AXJO") == "Australia/Sydney"
    assert live_quotes.market_timezone("BTC-USD") == "UTC"


def test_yield_symbol_returns_bp_change():
    intraday = _frame({
        pd.Timestamp("2026-12-16 15:45", tz=NY): 4.95,
        pd.Timestamp("2026-12-17 15:45", tz=NY): 4.98,
    })
    daily = _daily({"2026-12-16": 4.95, "2026-12-17": 4.98})
    q = live_quotes.calculate_live_quote(intraday, daily, "US10Y", is_open=True)
    assert q["kind"] == "yield"
    assert q["price"] == 4.98
    assert q["chg_bp"] == 3.0
    assert q["chg_pct"] == 0.61


def test_fetch_live_global_quotes_uses_daily_reference(monkeypatch):
    from services.data_gateway import yfinance_fetcher as yf_mod

    idx_intraday = pd.DatetimeIndex([
        pd.Timestamp("2026-12-16 13:15", tz=NY).tz_convert(IST),
        pd.Timestamp("2026-12-16 15:45", tz=NY).tz_convert(IST),
        pd.Timestamp("2026-12-17 12:00", tz=NY).tz_convert(IST),
    ])
    cols = pd.MultiIndex.from_tuples([("^GSPC", "Close")])
    intraday = pd.DataFrame([[6936.0], [6974.08], [7172.08]], index=idx_intraday, columns=cols)
    idx_daily = pd.DatetimeIndex([pd.Timestamp("2026-12-16"), pd.Timestamp("2026-12-17")])
    daily = pd.DataFrame([[6974.08], [7172.08]], index=idx_daily, columns=cols)

    calls = []

    def fake_download(symbols, period="5d", interval="15m", **kwargs):
        calls.append((tuple(symbols), interval))
        return intraday if interval == "15m" else daily

    monkeypatch.setattr(yf_mod.yf, "download", fake_download)
    monkeypatch.setattr(yf_mod.market_hours, "venue_status", lambda venue, now: {"open": True})
    redis = FakeRedis()
    yf_mod.fetch_live_global_quotes(redis, [], ["^GSPC"], yf_to_key_map={"^GSPC": "SPX"})
    payload = json.loads(redis.kv["data:live_quotes"])
    row = payload["quotes"][0]
    assert row == {"symbol": "SPX", "price": 7172.08, "chg_pct": 2.84}
    assert (("^GSPC",), "15m") in calls and (("^GSPC",), "1d") in calls


def test_ui_direct_yf_live_quotes_uses_daily_reference(tmp_path, monkeypatch):
    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True)
    (data_dir / "final_derivatives_list.json").write_text(json.dumps({"data": {
        "GlobalIndicesList": [{"tradingsymbol": "SPX", "yfinancetradingsymbol": "^GSPC"}],
        "CommodityList": [],
    }}))
    idx_intraday = pd.DatetimeIndex([
        pd.Timestamp("2026-12-16 13:15", tz=NY).tz_convert(IST),
        pd.Timestamp("2026-12-16 15:45", tz=NY).tz_convert(IST),
        pd.Timestamp("2026-12-17 12:00", tz=NY).tz_convert(IST),
    ])
    cols = pd.MultiIndex.from_tuples([("^GSPC", "Close")])
    intraday = pd.DataFrame([[6936.0], [6974.08], [7172.08]], index=idx_intraday, columns=cols)
    idx_daily = pd.DatetimeIndex([pd.Timestamp("2026-12-16"), pd.Timestamp("2026-12-17")])
    daily = pd.DataFrame([[6974.08], [7172.08]], index=idx_daily, columns=cols)

    import yfinance as yf

    monkeypatch.setattr(yf, "download", lambda symbols, period="5d", interval="15m", **kw:
                        intraday if interval == "15m" else daily)
    monkeypatch.setattr(rm.market_hours, "venue_status", lambda venue, now: {"open": True})
    payload = rm._yf_live_quotes(Settings(data_dir=data_dir))
    rows = {r["symbol"]: r for r in payload["quotes"]}
    assert rows["SPX"] == {"symbol": "SPX", "price": 7172.08, "chg_pct": 2.84}
