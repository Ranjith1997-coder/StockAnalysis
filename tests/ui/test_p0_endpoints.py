"""P0 dashboard endpoints: cockpit, research governance, ops health, SSE keys."""
from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path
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
PASSWORD = "test-password"
NOW = datetime(2026, 12, 21, 9, 35, tzinfo=IST)


def _make(tmp_path: Path, redis: FakeRedis | None = None):
    settings = Settings(
        data_dir=tmp_path / "data", static_dir=tmp_path / "static",
        password_hash=hash_password(PASSWORD),
        session_secret="unit-test-session-secret-0123456789abcdef",
        cookie_secure=False, sse_interval_s=0.5,
    )
    redis = redis or FakeRedis()
    rm.clear_read_cache()
    app = create_app(settings=settings, redis=redis)
    return TestClient(app), redis, settings


def _login(client: TestClient):
    resp = client.post("/api/v1/auth/login", json={"password": PASSWORD})
    assert resp.status_code == 200, resp.text
    return resp.json()


def _seed(redis: FakeRedis):
    ts = NOW.timestamp()
    redis.hset("service:registry:auth-service", mapping={
        "status": "healthy", "last_heartbeat": str(ts - 5), "commit": "abc", "version": "1",
    })
    redis.hset("data:options_agg:NIFTY", mapping={
        "expiry": "2026-12-24", "last_updated": str(ts - 4), "atm_strike": "25600",
    })
    redis.hset("data:options_agg:BANKNIFTY", mapping={
        "expiry": "2026-12-24", "last_updated": str(ts - 5), "atm_strike": "58000",
    })
    redis.hset("data:options_agg:SENSEX", mapping={
        "expiry": "2026-12-24", "last_updated": str(ts - 6), "atm_strike": "81000",
    })
    redis.hset("data:tick:BANKNIFTY", mapping={"last_price": "58100", "open": "58000"})
    redis.hset("data:options_live:BANKNIFTY:2026-12-24", mapping={
        "58000.0_CE": json.dumps({"ltp": 500, "bid": 499, "ask": 501, "oi": 1200}),
        "58000.0_PE": json.dumps({"ltp": 480, "bid": 479, "ask": 481, "oi": 1000}),
    })
    redis.set("data:live_quotes", json.dumps({
        "ts": NOW.isoformat(timespec="seconds"), "source": "test",
        "quotes": [
            {"symbol": "ES_FUT", "price": 6042.5, "chg_pct": -0.35},
            {"symbol": "BRENT", "price": 89.8, "chg_pct": 1.8},
            {"symbol": "USDINR", "price": 85.12, "chg_pct": 0.15},
            {"symbol": "US10Y", "price": 4.42, "chg_pct": 0.02, "chg_bp": 4.0, "kind": "yield"},
            {"symbol": "USVIX", "price": 16.4, "chg_pct": 3.1},
        ],
    }))
    redis.hset("data:preopen_gap", mapping={
        "NIFTY": "0.42", "BANKNIFTY": "0.31", "SENSEX": "0.25",
        "captured_at": "09:08:05",
    })
    analysis = {
        "BULLISH": {
            "PCR_FLOW": [0.9, 1.2, 0.8, "BULLISH"],
            "OB_PRESSURE": [0.1, 0.42, 0.3, "BUY"],
            "FUTURE_COST_OF_CARRY": ["CONTANGO", 0.123, 0.1, 0.05, 8.0, 10, 10.0],
        }
    }
    redis.xranges["analysis:results"] = [(
        "100-0", {
            "symbol": "NIFTY", "mode": "intraday", "timestamp": str(ts - 3),
            "analysis_json": json.dumps(analysis), "score_result_json": "{}",
    })]
    redis.hset("data:options_live:NIFTY:2026-12-24", mapping={
        "25600.0_CE": json.dumps({"ltp": 120, "bid": 119, "ask": 121, "oi": 900}),
        "25600.0_PE": json.dumps({"ltp": 110, "bid": 109, "ask": 111, "oi": 800}),
    })


def _seed_files(settings: Settings):
    data = settings.data_dir
    shadow = data / "shadow"
    shadow.mkdir(parents=True)
    pd.DataFrame([
        {"date": "2026-12-10", "symbol": "BANKNIFTY", "net_pnl": 1000.0,
         "entry_leg_short_spread_pct": 1.2, "entry_leg_wing_spread_pct": 1.8},
        {"date": "2026-12-17", "symbol": "BANKNIFTY", "net_pnl": 500.0,
         "entry_leg_short_spread_pct": 1.5, "entry_leg_wing_spread_pct": 2.1},
    ]).to_parquet(shadow / "s_a.parquet", index=False)
    pd.DataFrame([
        {"date": "2026-12-16", "symbol": "BANKNIFTY", "status": "OK"},
        {"date": "2026-12-17", "symbol": "BANKNIFTY", "status": "SKIPPED"},
        {"date": "2026-12-18", "symbol": "BANKNIFTY", "status": "OK"},
    ]).to_parquet(shadow / "s_a_session_health.parquet", index=False)
    pd.DataFrame([{"net_pnl": 123.0}]).to_parquet(shadow / "h004_sh2.parquet", index=False)
    poi = data / "eod_warehouse" / "participant_oi"
    poi.mkdir(parents=True)
    for i in range(25):
        day = f"2027-01-{i+1:02d}" if i < 31 else "2027-02-01"
        pd.DataFrame([{
            "date": day, "participant": "FII",
            "future_index_long": 1000 + i * 10,
            "future_index_short": 3000 - i * 10,
        }]).to_parquet(poi / f"{day}.parquet", index=False)
    today = datetime.now(IST).date().isoformat()
    cap = data / "options_history" / "eod" / today
    cap.mkdir(parents=True)
    (cap / "manifest.json").write_text(json.dumps({
        "snapshots_taken": 98, "expected_chain_snapshots": 100,
    }))
    ops = data / "ops"
    ops.mkdir(parents=True)
    (ops / "backup_status.json").write_text(json.dumps({
        "last_push_ts": "2026-12-20T19:02:11+05:30", "last_push_ok": True,
        "last_restore_drill_ts": "2026-12-20T19:15:00+05:30",
        "last_restore_drill_ok": True, "history_7d": [],
    }))


def test_p0_endpoints_require_auth(tmp_path):
    client, _, _ = _make(tmp_path)
    for path in ("/api/v1/research/governance", "/api/v1/ops/health",
                 "/api/v1/cockpit", "/api/v1/stream", "/api/v1/events/upcoming"):
        assert client.get(path).status_code == 401


def test_p0_endpoints_fallback_when_files_missing(tmp_path, monkeypatch):
    monkeypatch.delenv("BACKUP_TARGET", raising=False)
    monkeypatch.setattr(rm, "_yf_live_quotes", lambda settings: None)
    client, _, _ = _make(tmp_path)
    _login(client)
    gov = client.get("/api/v1/research/governance").json()
    assert gov["clean_sessions"] == {"clean": 0, "total": 0, "rate_pct": None, "target_sessions": 60}
    assert gov["s_a"]["kill_gate_n"] == 20 and gov["s_a"]["promote_gate_n"] == 30
    assert gov["h_004_sh2"]["status"] == "PASSIVE_BENCHMARK"
    assert gov["registry_summary"]["eod_vrp_track"] == "CLOSED"
    ops = client.get("/api/v1/ops/health").json()
    assert ops["capture_today"]["status"] == "UNKNOWN"
    assert ops["backups"]["target_configured"] is False
    assert set(ops["host"]) >= {"cpu_pct", "mem_pct", "disk_pct", "ac_online", "battery_pct"}
    cock = client.get("/api/v1/cockpit").json()
    assert len(cock["macro4"]) == 5
    assert cock["preopen_gap"]["NIFTY"] is None
    assert cock["participant_oi_extreme"]["flag"] == "UNAVAILABLE"
    assert set(cock["block3_live"]) == {"NIFTY", "BANKNIFTY", "SENSEX"}
    assert cock["event_today"]["tier"] in ("NONE", "1", "2")


def test_p0_endpoints_happy_path(tmp_path, monkeypatch):
    monkeypatch.setenv("BACKUP_TARGET", str(tmp_path / "backup"))
    monkeypatch.setattr(rm, "_yf_live_quotes", lambda settings: None)
    client, redis, settings = _make(tmp_path)
    _seed(redis)
    _seed_files(settings)
    _login(client)

    gov = client.get("/api/v1/research/governance").json()
    assert gov["clean_sessions"]["clean"] == 2
    assert gov["clean_sessions"]["total"] == 3
    assert gov["s_a"]["forward_trades"] == 1 and gov["s_a"]["in_sample_trades"] == 1
    assert gov["s_a"]["avg_l1_slippage_pct_credit"] == pytest.approx(1.8)
    assert gov["h_004_sh2"]["forward_trades"] == 1 and gov["h_004_sh2"]["pnl_inr"] == 123.0
    assert "hypotheses" in gov["registry_summary"]

    ops = client.get("/api/v1/ops/health").json()
    assert ops["capture_today"]["status"] == "CLEAN"
    assert ops["capture_today"]["completeness_pct"] == 98.0
    assert ops["backups"]["target_configured"] is True
    assert ops["backups"]["last_push_ok"] is True
    assert ops["services"]

    cock = client.get("/api/v1/cockpit").json()
    macro = {m["sym"]: m for m in cock["macro4"]}
    assert macro["ES=F"]["price"] == 6042.5 and macro["ES=F"]["status"] == "OK"
    assert macro["^TNX"]["chg_bp"] == 4.0
    assert cock["preopen_gap"]["NIFTY"] == 0.42
    assert cock["participant_oi_extreme"]["flag"] in ("EXTREME_LOW", "NORMAL", "EXTREME_HIGH")
    assert cock["participant_oi_extreme"]["fii_fut_long_pct"] is not None
    assert cock["block3_live"]["NIFTY"]["pcr_flow_div"] == pytest.approx(0.3)
    assert cock["block3_live"]["NIFTY"]["ob_pressure_30s"] == 0.42
    assert cock["block3_live"]["NIFTY"]["basis_pct"] == 0.123
    assert cock["block3_live"]["NIFTY"]["i15_pass"] is True


def test_sse_snapshot_keys_and_risk_limits(tmp_path, monkeypatch):
    monkeypatch.setenv("BACKUP_TARGET", str(tmp_path / "backup"))
    redis = FakeRedis()
    _seed(redis)
    redis.hset("paper:config", mapping={"max_positions": "4"})
    settings = Settings(
        data_dir=tmp_path / "data", static_dir=tmp_path / "static",
        password_hash=hash_password(PASSWORD),
        session_secret="unit-test-session-secret-0123456789abcdef",
        cookie_secure=False,
    )
    rm.clear_read_cache()
    snap = rm.build_snapshot(redis, settings, now=NOW)
    assert snap["global_health"]["data_health"] == "CLEAN"
    assert snap["global_health"]["auth_ok"] is True
    assert snap["global_health"]["backup_ok"] is False
    assert snap["global_health"]["backup_reason"] == "NO_STATUS_FILE"
    assert "event_today" in snap["global_health"]
    assert "next_event" in snap["global_health"]["event_today"]
    sa = snap["sa_live"]
    assert sa["status"] == "TRIGGERED"
    assert sa["bnf_pct_from_open"] == pytest.approx(0.1724, abs=0.005)
    assert sa["trigger_pct"] == 0.15
    assert sa["i15_pass"] is True
    assert snap["overview"]["risk_limits"]["max_positions"] == 4
    assert snap["overview"]["risk_limits"]["max_open_r"] == 5.0


def test_upcoming_events_endpoint(tmp_path, monkeypatch):
    monkeypatch.setattr(rm, "_yf_live_quotes", lambda settings: None)
    client, _, _ = _make(tmp_path)
    _login(client)
    resp = client.get("/api/v1/events/upcoming?days=14")
    assert resp.status_code == 200
    body = resp.json()
    assert body["days"] == 14 and body["from_date"]
    assert isinstance(body["events"], list)
    assert client.get("/api/v1/events/upcoming?days=999").status_code == 422
