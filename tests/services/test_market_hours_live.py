"""Venue open/closed status + live world/commodity quotes endpoint."""
from __future__ import annotations

import json
from datetime import datetime
from zoneinfo import ZoneInfo

from fastapi.testclient import TestClient

from lib import market_hours as mh
from lib.pulse import save_snapshot
from services.ui import read_models as rm
from services.ui.auth import hash_password
from services.ui.main import create_app
from services.ui.settings import Settings
from tests.services.ui_fakes import FakeRedis

IST = ZoneInfo("Asia/Kolkata")


def _utc(y, m, d, hh, mm=0):
    return datetime(y, m, d, hh, mm, tzinfo=ZoneInfo("UTC"))


def test_venue_status_world_sessions():
    midday_utc = _utc(2026, 12, 17, 10, 0)          # 10:00 UTC Thursday
    assert mh.venue_status("LSE", midday_utc)["open"] is True
    assert mh.venue_status("XETRA", midday_utc)["open"] is True
    assert mh.venue_status("NYSE", midday_utc)["open"] is False   # 05:00 ET
    assert mh.venue_status("TSE", midday_utc)["open"] is False    # 19:00 JST
    asia_morning = _utc(2026, 12, 17, 3, 0)         # 12:00 JST / 11:00 HKT / 11:00 CST
    assert mh.venue_status("TSE", asia_morning)["open"] is True
    assert mh.venue_status("HKEX", asia_morning)["open"] is True
    assert mh.venue_status("SSE", asia_morning)["open"] is True
    assert mh.venue_status("NYSE", asia_morning)["open"] is False
    us_open = _utc(2026, 12, 17, 17, 30)            # 12:30 ET
    assert mh.venue_status("NYSE", us_open)["open"] is True
    assert mh.venue_status("NASDAQ", us_open)["open"] is True
    assert mh.venue_status("INDIA", us_open)["open"] is False


def test_commodity_and_fx_sessions():
    thu_break = _utc(2026, 12, 17, 22, 0)           # 17:00 ET Thursday (daily break)
    assert mh.commodity_status(thu_break)["open"] is False
    thu_evening = _utc(2026, 12, 17, 23, 0)         # 18:00 ET
    assert mh.commodity_status(thu_evening)["open"] is True
    saturday = _utc(2026, 12, 19, 15, 0)
    assert mh.commodity_status(saturday)["open"] is False
    sunday_open = _utc(2026, 12, 20, 23, 0)         # Sunday 18:00 ET
    assert mh.commodity_status(sunday_open)["open"] is True
    fri_close = _utc(2026, 12, 18, 22, 0)           # Friday 17:00 ET
    assert mh.commodity_status(fri_close)["open"] is False
    assert mh.fx_status(_utc(2026, 12, 20, 22, 0))["open"] is True   # Sun 17:00 ET
    assert mh.fx_status(fri_close)["open"] is False


def test_quote_groups():
    assert mh.quote_group("SPX") == "USA"
    assert mh.quote_group("ES_FUT") == "USA"
    assert mh.quote_group("USVIX") == "USA"
    assert mh.quote_group("FTSE") == "Europe"
    assert mh.quote_group("STOXX50") == "Europe"
    assert mh.quote_group("NIKKEI") == "Asia"
    assert mh.quote_group("ASX200") == "Asia"
    assert mh.quote_group("TAIEX") == "Asia"
    assert mh.quote_group("US10Y") == "Rates & Dollar"
    assert mh.quote_group("DXY") == "Rates & Dollar"
    assert mh.quote_group("GOLD") == "Commodities"
    assert mh.quote_group("BRENT") == "Commodities"
    assert mh.quote_group("NATGAS") == "Commodities"
    assert mh.quote_group("USDINR") == "FX"
    assert mh.quote_group("USDJPY") == "FX"
    assert mh.quote_group("USDCNH") == "FX"
    assert mh.quote_group("BTC") == "Crypto"
    assert mh.quote_group("ETH") == "Crypto"


def test_extended_venues_and_sessions():
    us_open = _utc(2026, 12, 17, 17, 30)            # 12:30 ET
    assert mh.venue_status("CBOE", us_open)["open"] is True
    assert mh.venue_status("CME", us_open)["open"] is True
    assert mh.venue_status("RATES", us_open)["open"] is True
    assert mh.venue_status("CRYPTO", _utc(2026, 12, 19, 15, 0))["open"] is True
    assert mh.venue_status("ASX", _utc(2026, 12, 17, 1, 0))["open"] is True    # 12:00 Sydney
    assert mh.venue_status("TWSE", _utc(2026, 12, 17, 2, 0))["open"] is True   # 10:00 Taipei
    assert mh.venue_status("TWSE", _utc(2026, 12, 17, 6, 0))["open"] is False  # 14:00 Taipei


def test_live_global_from_redis_with_open_flags(tmp_path):
    rm._LIVE_GLOBAL_CACHE.clear()
    redis = FakeRedis()
    payload = {
        "ts": "2026-12-17T22:59:00+05:30", "source": "yfinance",
        "quotes": [
            {"symbol": "SPX", "price": 7160.36, "chg_pct": 2.67},
            {"symbol": "FTSE", "price": 10596.25, "chg_pct": 0.95},
            {"symbol": "NIKKEI", "price": 58033.11, "chg_pct": 0.2},
            {"symbol": "US10Y", "price": 4.98, "chg_pct": 0.6, "kind": "yield", "chg_bp": 3.0},
            {"symbol": "DXY", "price": 106.18, "chg_pct": 0.15},
            {"symbol": "GOLD", "price": 3706.6, "chg_pct": 1.86},
            {"symbol": "USDINR", "price": 92.28, "chg_pct": 0.3},
            {"symbol": "BTC", "price": 46248.7, "chg_pct": 1.2},
        ],
    }
    redis.kv["data:live_quotes"] = json.dumps(payload)
    now = datetime(2026, 12, 17, 23, 0, tzinfo=IST)   # 12:30 ET -> US open
    data = rm.get_live_global(redis, Settings(data_dir=tmp_path), now=now)
    groups = data["groups"]
    assert set(groups) == {"USA", "Europe", "Asia", "Rates & Dollar", "Commodities", "FX", "Crypto"}
    assert groups["USA"]["open"] is True and groups["USA"]["rows"][0]["symbol"] == "SPX"
    assert groups["USA"]["rows"][0]["open"] is True
    assert groups["Europe"]["open"] is False
    assert groups["Asia"]["open"] is False
    assert groups["Rates & Dollar"]["open"] is True
    assert groups["Rates & Dollar"]["rows"][0]["kind"] == "yield"
    assert groups["Rates & Dollar"]["rows"][0]["chg_bp"] == 3.0
    assert groups["Commodities"]["open"] is True
    assert groups["FX"]["open"] is True
    assert groups["Crypto"]["open"] is True
    assert data["stale"] is False and data["source"] == "yfinance"
    assert data["age_s"] == 60.0
    # second call served from 15 s cache
    cached = rm.get_live_global(redis, Settings(data_dir=tmp_path), now=now)
    assert cached is data


def test_us_futures_open_does_not_mark_usa_cash_session_open(tmp_path):
    rm._LIVE_GLOBAL_CACHE.clear()
    redis = FakeRedis()
    payload = {
        "ts": "2026-12-18T14:59:00+05:30", "source": "yfinance",
        "quotes": [
            {"symbol": "SPX", "price": 7160.36, "chg_pct": 2.67},
            {"symbol": "USVIX", "price": 20.5, "chg_pct": -2.0},
            {"symbol": "ES_FUT", "price": 7180.0, "chg_pct": 0.5},
            {"symbol": "NQ_FUT", "price": 25500.0, "chg_pct": 0.6},
        ],
    }
    redis.kv["data:live_quotes"] = json.dumps(payload)
    now = datetime(2026, 12, 18, 15, 0, tzinfo=IST)   # 04:30 ET: cash closed, CME futures open
    data = rm.get_live_global(redis, Settings(data_dir=tmp_path), now=now)
    usa = data["groups"]["USA"]
    rows = {r["symbol"]: r for r in usa["rows"]}
    assert rows["SPX"]["open"] is False and rows["USVIX"]["open"] is False
    assert rows["ES_FUT"]["open"] is True and rows["NQ_FUT"]["open"] is True
    assert usa["open"] is False


def test_live_global_falls_back_to_stale_pulse(tmp_path, monkeypatch):
    rm._LIVE_GLOBAL_CACHE.clear()
    redis = FakeRedis()
    monkeypatch.setattr(rm, "_yf_live_quotes", lambda settings: None)
    save_snapshot({"ts": "2026-12-17T15:30:00+05:30", "date": "2026-12-17", "cycle": 0,
                   "indices": [], "gainers": [], "losers": [],
                   "commodities": [{"symbol": "GOLD", "price": 3706.6, "chg_pct": 1.86}],
                   "global": {"USA": [{"symbol": "SPX", "price": 7160.36, "chg_pct": 2.67}],
                              "Europe": [], "Asia": []}},
                  data_dir=tmp_path)
    data = rm.get_live_global(redis, Settings(data_dir=tmp_path),
                              now=datetime(2026, 12, 17, 23, 0, tzinfo=IST))
    assert data["stale"] is True and data["source"] == "pulse_snapshot"
    assert data["groups"]["USA"]["rows"][0]["price"] == 7160.36


def test_live_global_endpoint(tmp_path, monkeypatch):
    settings = Settings(data_dir=tmp_path / "data", static_dir=tmp_path / "static",
                        password_hash=hash_password("pw"),
                        session_secret="unit-test-session-secret-0123456789abcdef",
                        cookie_secure=False)
    redis = FakeRedis()
    redis.kv["data:live_quotes"] = json.dumps({
        "ts": datetime.now(IST).isoformat(timespec="seconds"), "source": "yfinance",
        "quotes": [{"symbol": "GOLD", "price": 3706.6, "chg_pct": 1.86}],
    })
    rm._LIVE_GLOBAL_CACHE.clear()
    client = TestClient(create_app(settings=settings, redis=redis))
    assert client.get("/api/v1/market/live-global").status_code == 401
    assert client.post("/api/v1/auth/login", json={"password": "pw"}).status_code == 200
    resp = client.get("/api/v1/market/live-global")
    assert resp.status_code == 200
    assert resp.json()["groups"]["Commodities"]["rows"][0]["symbol"] == "GOLD"
