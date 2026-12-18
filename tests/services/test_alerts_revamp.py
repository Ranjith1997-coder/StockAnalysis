"""Alerts revamp: session kind, meta fields, grouped/stock/activity/session, daily info."""
from __future__ import annotations

import json
import threading
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import pandas as pd
from fastapi.testclient import TestClient

from lib.alerts import (
    AlertStore,
    alerts_activity,
    alerts_grouped,
    alerts_session,
    alerts_stock,
    classify_alert,
    decide_telegram_forward,
    process_job,
)
from lib.daily_info import list_daily_dates, load_daily_info, save_daily_info
from services.ui.auth import hash_password
from services.ui.main import create_app
from services.ui.read_models import get_alert_stock, get_alerts_grouped, get_daily, get_daily_dates
from services.ui.settings import Settings
from tests.services.ui_fakes import FakeRedis

IST = ZoneInfo("Asia/Kolkata")
NOW = datetime(2026, 12, 17, 10, 0, tzinfo=IST)
DAY = "2026-12-17"


def _fields(symbol="NIFTY", ts="2026-12-17T09:30:00", score=118.0,
            setup="RANGE_BOUND_SETUP", direction="BULLISH", kind="intraday",
            priority="HIGH", message="<b>[HIGH] NIFTY</b> setup"):
    meta = {"score": score, "setup": setup, "direction": direction}
    return {"chat_type": "intraday", "message": message, "parse_mode": "HTML",
            "message_type": "general", "symbol": symbol, "alert_kind": kind,
            "priority": priority, "meta_json": json.dumps(meta), "timestamp": ts}


def test_session_classification_and_never_forwarded():
    a = classify_alert({"chat_type": "intraday", "parse_mode": "HTML",
                        "message": "📈 <b>Intraday Analysis Started</b>"}, now=NOW)
    assert a["kind"] == "session" and a["priority"] == "INFO"
    assert decide_telegram_forward("session", "INFO", False, "all") is False
    assert decide_telegram_forward("session", "CRITICAL", True, "critical") is False


def test_meta_fields_stored_and_score_regex_fallback():
    a = classify_alert(_fields(score=118.5, setup="RANGE_BOUND_SETUP"), now=NOW)
    assert a["score"] == 118.5 and a["setup"] == "RANGE_BOUND_SETUP"
    assert a["direction"] == "BULLISH"
    assert json.loads(a["payload_json"])["meta"]["score"] == 118.5
    fallback = classify_alert({"chat_type": "intraday", "message": "Score: <b>97.5</b>",
                               "parse_mode": "HTML"}, now=NOW)
    assert fallback["score"] == 97.5


def test_grouped_stock_activity_session_queries(tmp_path):
    store = AlertStore(tmp_path / "alerts.db")
    process_job(store, _fields("NIFTY", ts="2026-12-17T09:30:00", score=100), mode="critical", now=NOW)
    process_job(store, _fields("NIFTY", ts="2026-12-17T10:15:00", score=125, priority="HIGH",
                               message="<b>[HIGH] NIFTY</b> second"), mode="critical", now=NOW)
    process_job(store, _fields("BANKNIFTY", ts="2026-12-17T10:05:00", score=90), mode="critical", now=NOW)
    process_job(store, {"chat_type": "intraday", "message": "<b>Intraday Analysis Started</b>",
                        "parse_mode": "HTML", "alert_kind": "session", "priority": "INFO",
                        "timestamp": "2026-12-17T09:15:00"}, mode="critical", now=NOW)

    grouped = alerts_grouped(store.path, DAY, kind="intraday")
    assert grouped["count"] == 2
    by = {g["symbol"]: g for g in grouped["groups"]}
    assert by["NIFTY"]["count"] == 2 and by["NIFTY"]["latest_score"] == 125.0
    assert by["NIFTY"]["first_score"] == 100.0 and by["NIFTY"]["setups"] == ["RANGE_BOUND_SETUP"]
    assert by["BANKNIFTY"]["latest_title"] == "🇮🇳 [HIGH] NIFTY setup" or by["BANKNIFTY"]["count"] == 1
    stock = alerts_stock(store.path, "NIFTY", DAY, kind="intraday")
    assert stock["count"] == 2
    assert [i["score"] for i in stock["items"]] == [100.0, 125.0]
    sess = alerts_session(store.path, DAY)
    assert sess["count"] == 1 and sess["items"][0]["title"] == "Intraday Analysis Started"
    act = alerts_activity(store.path, DAY, kind="intraday", bucket_minutes=15)
    assert act["totals"][sum(act["totals"]) > 0 and act["totals"].index(max(act["totals"]))] >= 1
    assert {s["symbol"] for s in act["series"]} == {"NIFTY", "BANKNIFTY"}
    assert sum(act["totals"]) == 3


def test_daily_info_save_load_and_options(tmp_path):
    ctx = tmp_path / "options_history" / "context" / "NIFTY" / DAY
    ctx.mkdir(parents=True)
    pd.DataFrame([{"ts": "2026-12-17T15:30:00", "spot": 25660.0, "future_price": 25700.0,
                   "expiry": "2026-12-22", "dte": 5, "atm_strike": 25650.0,
                   "atm_straddle": 290.0, "atm_iv_near": 0.13, "live_pcr": 0.89,
                   "max_pain_strike": 25700.0}]).to_parquet(ctx / "1530.parquet", index=False)
    outputs = [
        {"source": "fii_dii_activity", "rows": 15,
         "analysis": {"date": DAY, "fii_cash_net": -1200.0, "dii_cash_net": 900.0, "last5": []}},
        {"source": "sector_performance", "rows": 20,
         "analysis": {"top_gainers": [{"name": "IT", "chg": 1.2}], "top_losers": []}},
    ]
    doc = save_daily_info(outputs, DAY, data_dir=tmp_path,
                          extra_sections={"week52": {"highs": [{"symbol": "TCS", "price": 4100.0, "chg": 1.5}], "lows": []}})
    assert doc["date"] == DAY
    assert doc["sections"]["week52"]["highs"][0]["symbol"] == "TCS"
    assert doc["sections"]["fii_dii_activity"]["fii_cash_net"] == -1200.0
    assert doc["options_internals"]["NIFTY"]["atm_iv"] == 13.0
    assert doc["market"]["indices"][0]["symbol"] == "NIFTY"
    assert doc["sources"][1]["ok"] is True
    loaded = load_daily_info(tmp_path, DAY)
    assert loaded["sections"]["sector_performance"]["top_gainers"][0]["name"] == "IT"
    assert list_daily_dates(tmp_path) == [DAY]
    assert load_daily_info(tmp_path, "2026-12-16") is None


def _client(tmp_path: Path):
    settings = Settings(data_dir=tmp_path / "data", static_dir=tmp_path / "static",
                        password_hash=hash_password("pw"),
                        session_secret="unit-test-session-secret-0123456789abcdef",
                        cookie_secure=False)
    client = TestClient(create_app(settings=settings, redis=FakeRedis()))
    assert client.post("/api/v1/auth/login", json={"password": "pw"}).status_code == 200
    return client, settings


def test_revamp_endpoints(tmp_path):
    client, settings = _client(tmp_path)
    store = AlertStore(Path(settings.data_dir) / "alerts.db")
    process_job(store, _fields("NIFTY", ts="2026-12-17T09:30:00", score=100), mode="critical", now=NOW)
    process_job(store, _fields("NIFTY", ts="2026-12-17T10:15:00", score=125), mode="critical", now=NOW)
    # score series from analysis_history
    hist = settings.data_dir / "analysis_history" / "NIFTY" / DAY
    hist.mkdir(parents=True)
    pd.DataFrame([
        {"ts": "2026-12-17T09:20:00", "symbol": "NIFTY", "result": "SUCCESS",
         "score_result_json": json.dumps({"total_score": 95.0, "priority": "MEDIUM"}),
         "analysis_json": "{}"},
        {"ts": "2026-12-17T10:10:00", "symbol": "NIFTY", "result": "SUCCESS",
         "score_result_json": json.dumps({"total_score": 122.0, "priority": "HIGH"}),
         "analysis_json": "{}"},
    ]).to_parquet(hist / "0920.parquet", index=False)

    grouped = client.get(f"/api/v1/alerts/grouped?date={DAY}&kind=intraday")
    assert grouped.status_code == 200
    g = grouped.json()["groups"][0]
    assert g["symbol"] == "NIFTY" and g["count"] == 2
    assert g["latest_score"] == 122.0 and g["score_delta"] == 27.0
    assert client.get(f"/api/v1/alerts/stock/NIFTY?date={DAY}&kind=intraday").json()["score_series"][0]["score"] == 95.0
    assert client.get(f"/api/v1/alerts/activity?date={DAY}&kind=intraday").json()["series"][0]["symbol"] == "NIFTY"
    assert client.get(f"/api/v1/alerts/session?date={DAY}").status_code == 200

    save_daily_info([{"source": "fii_dii_activity", "rows": 1,
                      "analysis": {"fii_cash_net": 10.0}}], DAY, data_dir=settings.data_dir)
    assert client.get("/api/v1/daily").json()["dates"] == [DAY]
    day_doc = client.get(f"/api/v1/daily/{DAY}")
    assert day_doc.status_code == 200 and day_doc.json()["sections"]["fii_dii_activity"]["fii_cash_net"] == 10.0
    assert client.get("/api/v1/daily/2026-12-01").status_code == 404
    assert client.get("/api/v1/daily/not-a-date").status_code == 422
    grouped_slow = get_alerts_grouped(settings, DAY, kind="intraday")["groups"][0]
    assert grouped_slow["spark"] == [95.0, 122.0]
    assert "score_series" not in grouped_slow
    assert get_alert_stock(settings, "NIFTY", DAY)["alerts"]
    assert get_daily(settings, DAY)["date"] == DAY
    assert get_daily_dates(settings)["count"] == 1


def test_grouped_single_flight_coalesces_concurrent_requests(tmp_path, monkeypatch):
    from services.ui import read_models as rm

    settings = Settings(data_dir=tmp_path / "data", static_dir=tmp_path / "static",
                        password_hash="x", session_secret="s" * 32, cookie_secure=False)
    settings.data_dir.mkdir(parents=True, exist_ok=True)
    store = AlertStore(Path(settings.data_dir) / "alerts.db")
    process_job(store, _fields("NIFTY", ts="2026-12-17T09:30:00", score=100),
                mode="ops_only", now=NOW)
    started = threading.Event()
    release = threading.Event()
    calls = {"n": 0}
    original = rm._build_alerts_grouped

    def slow_build(*args, **kwargs):
        calls["n"] += 1
        started.set()
        release.wait(timeout=5)
        return original(*args, **kwargs)

    monkeypatch.setattr(rm, "_build_alerts_grouped", slow_build)
    results = []

    def worker():
        results.append(rm.get_alerts_grouped(settings, DAY, kind="intraday"))

    t1 = threading.Thread(target=worker)
    t2 = threading.Thread(target=worker)
    t1.start()
    assert started.wait(timeout=2)
    t2.start()
    release.set()
    t1.join(timeout=5)
    t2.join(timeout=5)
    assert calls["n"] == 1
    assert len(results) == 2 and results[0]["count"] == results[1]["count"] == 1


def test_grouped_cache_invalidation_and_gzip(tmp_path):
    from lib.alerts import mark_read

    client, settings = _client(tmp_path)
    db = Path(settings.data_dir) / "alerts.db"
    store = AlertStore(db)
    first = process_job(store, _fields("NIFTY", ts="2026-12-17T09:30:00", score=100),
                        mode="ops_only", now=NOW)
    resp = client.get(f"/api/v1/alerts/grouped?date={DAY}&kind=intraday")
    assert resp.status_code == 200
    g = resp.json()["groups"][0]
    assert g["count"] == 1 and g["unread"] == 1
    # new alert invalidates cached grouped view immediately
    process_job(store, _fields("NIFTY", ts="2026-12-17T10:15:00", score=125,
                               message="<b>[HIGH] NIFTY</b> setup second"),
                mode="ops_only", now=NOW)
    g2 = client.get(f"/api/v1/alerts/grouped?date={DAY}&kind=intraday").json()["groups"][0]
    assert g2["count"] == 2 and g2["unread"] == 2
    # mark-read mutation invalidates cache (unread count changes)
    mark_read(db, int(first["id"]))
    g3 = client.get(f"/api/v1/alerts/grouped?date={DAY}&kind=intraday").json()["groups"][0]
    assert g3["count"] == 2 and g3["unread"] == 1
    # unread=true is cached separately but reflects the read state
    g4 = client.get(f"/api/v1/alerts/grouped?date={DAY}&kind=intraday&unread=1").json()["groups"][0]
    assert g4["count"] == 1
    # larger list response is gzipped when the client accepts gzip
    for i in range(6):
        process_job(store, _fields("SENSEX" if i % 2 else "BANKNIFTY",
                                   ts=f"2026-12-17T10:{20 + i}:00", score=90 + i,
                                   message=f"<b>[MEDIUM] IDX</b> alert body {i} " + "x" * 300),
                    mode="ops_only", now=NOW)
    big = client.get(f"/api/v1/alerts?date={DAY}&kind=intraday&limit=50",
                     headers={"Accept-Encoding": "gzip"})
    assert big.status_code == 200
    assert big.headers.get("content-encoding") == "gzip"
