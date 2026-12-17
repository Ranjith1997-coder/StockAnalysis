"""UI actions (entry gate, close, flatten), market snapshot, shadow/lab read models."""
from __future__ import annotations

import json
import sqlite3  # noqa: F401  (imported by other UI tests pattern)
from datetime import datetime
from pathlib import Path
from unittest.mock import MagicMock
from zoneinfo import ZoneInfo

import pandas as pd
import pytest
from fastapi.testclient import TestClient

from services.paper_trading import main as pt_main
from services.paper_trading.trace import Trace
from services.ui.auth import hash_password
from services.ui.main import create_app
from services.ui.read_models import get_lab_runs, get_market_snapshot, get_shadow_state
from services.ui.settings import Settings
from tests.services.ui_fakes import FakeRedis

IST = ZoneInfo("Asia/Kolkata")
NOW = datetime(2026, 12, 17, 11, 0, tzinfo=IST)
PASSWORD = "test-password"


def _make(tmp_path: Path):
    settings = Settings(data_dir=tmp_path / "data", static_dir=tmp_path / "static",
                        password_hash=hash_password(PASSWORD),
                        session_secret="unit-test-session-secret-0123456789abcdef",
                        cookie_secure=False)
    redis = FakeRedis()
    redis.hset("paper:positions:open", mapping={"p1": "{}"})
    client = TestClient(create_app(settings=settings, redis=redis))
    resp = client.post("/api/v1/auth/login", json={"password": PASSWORD})
    assert resp.status_code == 200
    return client, redis, settings, resp.json()["csrf"]


def test_entry_gate_pause_requires_typed_confirmation(tmp_path):
    client, redis, settings, csrf = _make(tmp_path)
    headers = {"X-CSRF-Token": csrf}
    bad = client.post("/api/v1/actions/entry-gate", headers=headers,
                      json={"mode": "PAUSED", "confirm": "yes"})
    assert bad.status_code == 422
    ok = client.post("/api/v1/actions/entry-gate", headers=headers,
                     json={"mode": "PAUSED", "confirm": "PAUSE", "reason": "news"})
    assert ok.status_code == 200 and ok.json()["entry_gate"] == "PAUSED"
    assert redis.get("paper:entry_gate") == "PAUSED"
    assert any(s == "paper:commands" and f.get("command") == "pause" for s, f in redis.streams)
    overview = client.get("/api/v1/overview").json()
    assert overview["entry_gate"] == "PAUSED"
    resume = client.post("/api/v1/actions/entry-gate", headers=headers,
                         json={"mode": "OPEN", "confirm": "RESUME"})
    assert resume.status_code == 200 and redis.get("paper:entry_gate") == "OPEN"
    audit = client.get("/api/v1/audit").json()["items"]
    assert [a["action"] for a in audit[:2]] == ["entry_gate", "entry_gate"]
    assert client.post("/api/v1/actions/entry-gate", json={"mode": "PAUSED", "confirm": "PAUSE"}).status_code == 403


def test_close_and_flatten_queue_commands(tmp_path):
    client, redis, settings, csrf = _make(tmp_path)
    headers = {"X-CSRF-Token": csrf}
    assert client.post("/api/v1/actions/close", headers=headers,
                       json={"position_id": "p1", "confirm": "no"}).status_code == 422
    assert client.post("/api/v1/actions/close", headers=headers,
                       json={"position_id": "gone", "confirm": "CLOSE"}).status_code == 422
    ok = client.post("/api/v1/actions/close", headers=headers,
                     json={"position_id": "p1", "confirm": "CLOSE"})
    assert ok.status_code == 200 and ok.json()["queued"] is True
    assert any(f.get("command") == "close" and f.get("position_id") == "p1"
               for s, f in redis.streams)
    flat = client.post("/api/v1/actions/flatten", headers=headers,
                       json={"confirm": "FLATTEN"})
    assert flat.status_code == 200 and flat.json()["position_id"] == "all"
    assert any(f.get("command") == "close" and f.get("position_id") == "all"
               for s, f in redis.streams)


def test_paper_entry_gate_respects_pause():
    redis = MagicMock()
    redis.get.return_value = "PAUSED"
    trace = Trace("test")
    reason = pt_main.check_entry_gate(redis, "NIFTY", now=datetime(2026, 12, 17, 10, 0), trace=trace)
    assert reason == "entries_paused"
    doc = trace.to_dict()
    assert doc["reason"] == "entries_paused"
    gate = next(s for s in doc["stages"] if s["id"] == "gate")
    assert gate["status"] == "fail"

    mock = MagicMock()
    pt_main._handle_command(mock, {"command": "pause"})
    mock.set.assert_called_with("paper:entry_gate", "PAUSED")
    pt_main._handle_command(mock, {"command": "resume"})
    mock.set.assert_called_with("paper:entry_gate", "OPEN")


def test_market_snapshot_ladder(tmp_path):
    redis = FakeRedis()
    now_ts = NOW.timestamp()
    redis.hset("data:options_agg:NIFTY", mapping={
        "expiry": "2026-12-22", "last_updated": str(now_ts - 1),
        "dte_business": "3", "atm_strike": "25750", "atm_straddle_premium": "120",
        "atm_iv": "13.5", "live_pcr": "0.9", "max_pain_strike": "25600",
        "max_oi_ce_strike": "26000", "max_oi_pe_strike": "25500",
    })
    redis.hset("data:tick:NIFTY", mapping={"last_price": "25793.95", "close": "25600"})
    redis.hset("data:futures_live:NIFTY", mapping={"current_ltp": "25810.5"})
    redis.hset("data:gex_state:NIFTY", mapping={"gex_total": "123.4", "gex_regime": "POSITIVE",
                                                "gex_flip_level": "25600"})
    redis.hset("data:options_live:NIFTY:2026-12-22", mapping={
        "25750.0_CE": json.dumps({"ltp": 60.0, "bid": 59.5, "ask": 60.5, "oi": 120000,
                                  "open_oi": 100000, "prev_oi": 110000, "has_oi": True,
                                  "volume": 5000, "iv": 13.2, "delta": 0.51, "gamma": 0.001,
                                  "recv_ts": now_ts - 2}),
        "25750.0_PE": json.dumps({"ltp": 58.0, "bid": 57.5, "ask": 58.5, "oi": 90000,
                                  "open_oi": 95000, "recv_ts": now_ts - 2}),
        "25700.0_PE": json.dumps({"ltp": 40.0, "bid": 39.5, "ask": 40.5, "oi": 80000,
                                  "open_oi": 80000, "recv_ts": now_ts - 2}),
    })
    data = get_market_snapshot(redis, Settings(data_dir=tmp_path), "NIFTY", now=NOW)
    snap = data["snapshot"]
    assert snap["spot"] == 25793.95 and snap["future_ltp"] == 25810.5
    assert snap["basis"] == pytest.approx(16.55, abs=0.01)
    assert snap["expiry"] == "2026-12-22" and snap["dte_business"] == 3
    assert snap["chain_ok"] is True and snap["chain_fields"] == 3
    strikes = data["strikes"]
    assert [s["strike"] for s in strikes] == [25700.0, 25750.0]
    atm = strikes[1]
    assert atm["is_atm"] is True
    assert atm["ce"]["mid"] == 60.0 and atm["ce"]["spread_ticks"] == 20.0
    assert atm["ce"]["oi_change"] == 20000.0
    assert atm["ce"]["quote_age_s"] == pytest.approx(2.0, abs=0.2)
    assert strikes[0]["ce"] is None and strikes[0]["pe"]["ltp"] == 40.0
    with pytest.raises(ValueError):
        get_market_snapshot(redis, Settings(data_dir=tmp_path), "INFY", now=NOW)


def test_market_and_research_endpoints(tmp_path):
    client, redis, settings, _csrf = _make(tmp_path)
    # seed a chain so the snapshot endpoint returns data
    now_ts = NOW.timestamp()
    redis.hset("data:options_agg:NIFTY", mapping={"expiry": "2026-12-22",
                                                  "last_updated": str(now_ts)})
    redis.hset("data:options_live:NIFTY:2026-12-22", mapping={
        "25000.0_CE": json.dumps({"ltp": 10.0, "bid": 9.5, "ask": 10.5})})
    resp = client.get("/api/v1/market/NIFTY/snapshot")
    assert resp.status_code == 200 and resp.json()["snapshot"]["expiry"] == "2026-12-22"
    assert client.get("/api/v1/market/INFY/snapshot").status_code == 422

    shadow_dir = settings.data_dir / "shadow"
    shadow_dir.mkdir(parents=True)
    pd.DataFrame([
        {"date": "2026-12-10", "symbol": "BANKNIFTY", "net_pnl": 100.0},
        {"date": "2026-12-16", "symbol": "BANKNIFTY", "net_pnl": 50.0},
        {"date": "2026-12-17", "symbol": "BANKNIFTY", "net_pnl": -20.0},
    ]).to_parquet(shadow_dir / "s_a.parquet", index=False)
    sh = client.get("/api/v1/research/shadow").json()
    assert sh["present"] is True
    assert sh["summary"]["forward_rows"] == 2 and sh["summary"]["in_sample_rows"] == 1
    assert sh["summary"]["forward_pnl"] == 30.0 and sh["summary"]["in_sample_pnl"] == 100.0

    run = settings.data_dir / "backtest_results" / "strategy_lab" / "run_test"
    run.mkdir(parents=True)
    (run / "report.md").write_text("# Report\nbest config\n")
    lab = client.get("/api/v1/research/lab").json()
    assert lab["runs"][0]["name"] == "run_test"
    assert "best config" in lab["runs"][0]["preview"][1]


def test_shadow_and_lab_missing_data(tmp_path):
    settings = Settings(data_dir=tmp_path / "data")
    assert get_shadow_state(settings)["present"] is False
    assert get_lab_runs(settings)["runs"] == []
