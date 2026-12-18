"""UI: intraday series, latest signals and ops timers."""
from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pandas as pd
import pytest
from fastapi.testclient import TestClient

from services.ui import read_models as rm
from services.ui.auth import hash_password
from services.ui.main import create_app
from services.ui.settings import Settings
from tests.services.ui_fakes import FakeRedis

IST = ZoneInfo("Asia/Kolkata")
NOW = datetime(2026, 12, 17, 15, 35, tzinfo=IST)
PASSWORD = "test-password"


def _client(tmp_path: Path, redis: FakeRedis | None = None):
    settings = Settings(data_dir=tmp_path / "data", static_dir=tmp_path / "static",
                        password_hash=hash_password(PASSWORD),
                        session_secret="unit-test-session-secret-0123456789abcdef",
                        cookie_secure=False)
    redis = redis or FakeRedis()
    client = TestClient(create_app(settings=settings, redis=redis))
    assert client.post("/api/v1/auth/login", json={"password": PASSWORD}).status_code == 200
    return client, redis, settings


def test_market_intraday_series(tmp_path):
    settings = Settings(data_dir=tmp_path / "data")
    folder = settings.data_dir / "options_history" / "context" / "NIFTY" / "2026-12-17"
    folder.mkdir(parents=True)
    pd.DataFrame([
        {"ts": "2026-12-17T09:20:00", "spot": 25600.0, "future_price": 25640.0,
         "atm_straddle": 280.0, "live_pcr": 0.9, "atm_iv_near": 0.125},
        {"ts": "2026-12-17T10:20:00", "spot": 25650.0, "future_price": 25690.0,
         "atm_straddle": 290.0, "live_pcr": 0.95, "atm_iv_near": 0.13},
    ]).to_parquet(folder / "0920.parquet", index=False)
    data = rm.get_market_intraday(settings, "NIFTY")
    assert data["missing"] is False and data["date"] == "2026-12-17"
    assert len(data["points"]) == 2
    first = data["points"][0]
    assert first["ts"] == "2026-12-17T09:20:00+05:30"
    assert first["spot"] == 25600.0 and first["future"] == 25640.0
    assert first["atm_iv"] == 12.5
    assert data["points"][1]["straddle"] == 290.0
    with pytest.raises(ValueError):
        rm.get_market_intraday(settings, "INFY")



def test_market_intraday_missing_data(tmp_path):
    settings = Settings(data_dir=tmp_path / "data")
    data = rm.get_market_intraday(settings, "SENSEX")
    assert data["missing"] is True and data["points"] == []


def _analysis_fields(symbol, mode, score, ts, message="<b>[HIGH] NIFTY</b> signal",
                     analysis=None):
    return {
        "symbol": symbol, "mode": mode, "result": "SUCCESS", "trend_found": "true",
        "timestamp": str(ts), "cycle_id": "2026-12-17-0",
        "score_result_json": json.dumps(score),
        "analysis_json": json.dumps(analysis or {
            "BULLISH": {"OI_WALL": {}, "GEX_WALL": {}},
            "BEARISH": {"GEX_WALL": {}},
            "NEUTRAL": {"RANGE_BOUND_SETUP": {"setup_type": "IRON_CONDOR",
                                              "conditions_met": 6},
                        "IV_CONTEXT": {}},
        }),
        "message": message,
    }


def test_latest_signals_parsing(tmp_path):
    redis = FakeRedis()
    ts = NOW.timestamp()
    redis.xranges["analysis:results"] = [
        ("100-0", _analysis_fields("NIFTY", "intraday", {
            "total_score": 120.5, "priority": "HIGH", "priority_value": 2,
            "base_score": 100.0, "alignment_bonus": 20.5,
            "dominant_sentiment": "BEARISH", "confidence_pct": 75.0,
            "signal_alignment": "MIXED",
        }, ts)),
        ("99-0", _analysis_fields("NIFTY", "intraday", {"total_score": 50.0, "priority": "LOW"}, ts - 60)),
        ("98-0", {"symbol": "NIFTY", "mode": "intraday", "score_result_json": "{}", "analysis_json": "{}"}),
        ("97-0", {"symbol": "INDIA_VIX", "mode": "intraday", "score_result_json": json.dumps({"total_score": 1})}),
        ("96-0", _analysis_fields("BANKNIFTY", "positional", {"total_score": 77.0, "priority": "MEDIUM"}, ts - 30)),
    ]
    data = rm.get_latest_signals(redis, Settings(data_dir=tmp_path))
    assert data["count"] == 2
    by = {(i["symbol"], i["mode"]): i for i in data["items"]}
    nifty = by[("NIFTY", "intraday")]
    assert nifty["total_score"] == 120.5 and nifty["priority"] == "HIGH"
    assert nifty["dominant_sentiment"] == "BEARISH" and nifty["confidence_pct"] == 75.0
    assert nifty["base_score"] == 100.0 and nifty["alignment_bonus"] == 20.5
    assert nifty["signal_alignment"] == "MIXED"
    assert nifty["ts"].startswith("2026-12-17T15:35:00")
    assert "[HIGH] NIFTY signal" in nifty["message_text"]
    assert nifty["categories"]["BULLISH"] == ["GEX_WALL", "OI_WALL"]
    assert nifty["setups"]["RANGE_BOUND_SETUP"]["conditions_met"] == 6
    assert by[("BANKNIFTY", "positional")]["total_score"] == 77.0


def test_ops_state_includes_timers(tmp_path, monkeypatch):
    settings = Settings(data_dir=tmp_path / "data")
    payload = json.dumps([
        {"unit": "research-archive.timer", "activates": "research-archive.service",
         "next": 1797593400000000, "last": 1797507003422539},
    ])
    monkeypatch.setattr(rm.subprocess, "run",
                        lambda *a, **k: SimpleNamespace(returncode=0, stdout=payload, stderr=""))
    state = rm.get_ops_state(settings, now=NOW)
    timers = state["timers"]
    assert timers["error"] is None and len(timers["items"]) == 1
    item = timers["items"][0]
    assert item["unit"] == "research-archive.timer"
    assert item["next"].startswith("2026-12-18T17:00:00")
    assert item["last"].startswith("2026-12-17T17:00:0")


def test_ops_timers_failure_is_reported(tmp_path, monkeypatch):
    settings = Settings(data_dir=tmp_path / "data")
    monkeypatch.setattr(rm.subprocess, "run",
                        lambda *a, **k: SimpleNamespace(returncode=1, stdout="", stderr="no systemd"))
    state = rm.get_ops_state(settings, now=NOW)
    assert state["timers"]["items"] == [] and "no systemd" in state["timers"]["error"]


def test_new_endpoints_http(tmp_path):
    redis = FakeRedis()
    redis.xranges["analysis:results"] = [
        ("1-0", _analysis_fields("SENSEX", "intraday", {"total_score": 88.0, "priority": "MEDIUM"}, NOW.timestamp())),
    ]
    client, redis, settings = _client(tmp_path, redis)
    sig = client.get("/api/v1/signals/latest")
    assert sig.status_code == 200 and sig.json()["count"] == 1
    folder = settings.data_dir / "options_history" / "context" / "NIFTY" / "2026-12-17"
    folder.mkdir(parents=True)
    pd.DataFrame([{"ts": "2026-12-17T09:20:00", "spot": 25600.0}]).to_parquet(
        folder / "0920.parquet", index=False)
    intr = client.get("/api/v1/market/NIFTY/intraday")
    assert intr.status_code == 200 and intr.json()["points"][0]["spot"] == 25600.0
    assert client.get("/api/v1/market/INFY/intraday").status_code == 422
    assert client.get("/api/v1/ops/state").status_code == 200
