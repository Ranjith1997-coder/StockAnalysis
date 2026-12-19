"""UI read models: overview, positions, decisions, trades, ops, logs."""
from __future__ import annotations

import json
import sqlite3
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from services.paper_trading.models import PaperAccount, PaperPosition, OptionLeg
from services.ui import read_models as rm
from services.ui.settings import Settings
from tests.services.ui_fakes import FakeRedis

IST = ZoneInfo("Asia/Kolkata")
NOW = datetime(2026, 12, 16, 10, 0, tzinfo=IST)
TODAY = "2026-12-16"


def _settings(tmp_path: Path) -> Settings:
    return Settings(data_dir=tmp_path / "data", static_dir=tmp_path / "static",
                    password_hash="x", session_secret="y")


@pytest.fixture(autouse=True)
def _trading(monkeypatch):
    monkeypatch.setattr(rm, "_trading_day_cached", lambda iso: True)


def _position_dict(expiry="2026-12-22"):
    legs = [
        OptionLeg(24000.0, "PE", "SELL", 1, 80.0, 78.0),
        OptionLeg(23900.0, "PE", "BUY", 1, 60.0, 58.0),
    ]
    pos = PaperPosition(
        position_id="p1", symbol="NIFTY", strategy="IRON_CONDOR", mode="intraday",
        direction="NEUTRAL", legs=legs, expiry=expiry, scrip="NIFTY", lot_size=75,
        entry_timestamp=1.0, entry_credit=1500.0, margin_blocked=40000.0,
        mark_policy="mid", risk_unit=10000.0, max_loss_per_lot=4500.0,
        r_multiple=0.45,
    )
    return json.loads(pos.to_json())


def _seed_redis():
    redis = FakeRedis()
    now_ts = NOW.timestamp()
    redis.hset("data:options_agg:NIFTY", mapping={
        "expiry": "2026-12-22", "last_updated": str(now_ts - 2),
        "dte_business": "4", "dte_calendar": "6", "atm_strike": "25750.0",
        "atm_straddle_premium": "120.0", "atm_iv": "13.5", "live_pcr": "0.9",
        "atm_iv_ce": "0.134", "atm_iv_pe": "0.136", "iv_skew": "0.2",
        "atm_iv_percentile": "0.21", "max_pain_strike": "25700.0",
        "max_oi_ce_strike": "25800.0", "max_oi_pe_strike": "25700.0",
    })
    redis.hset("data:tick:NIFTY", mapping={"last_price": "25793.95", "close": "25600.0"})
    redis.hset("data:futures_live:NIFTY", mapping={"current_ltp": "25850.0"})
    redis.hset("data:gex_state:NIFTY", mapping={
        "gex_total": "8200.5", "gex_regime": "POSITIVE", "gex_flip_level": "25750.0",
    })
    redis.hset("data:tick:INDIA_VIX", mapping={
        "last_price": "13.39", "close": "14.16", "change": "-5.44", "timestamp": str(now_ts - 2),
    })
    redis.hset("data:options_live:NIFTY:2026-12-22", mapping={
        "24000.0_PE": json.dumps({"ltp": 78.0, "bid": 77.5, "ask": 78.5,
                                  "bid_qty1": 100, "ask_qty1": 120,
                                  "recv_ts": now_ts - 3}),
        "23900.0_PE": json.dumps({"ltp": 58.0, "bid": 57.5, "ask": 58.5,
                                  "recv_ts": now_ts - 4}),
    })
    # stale expiry for BANKNIFTY, SENSEX absent
    redis.hset("data:options_agg:BANKNIFTY", mapping={
        "expiry": "2026-12-15", "last_updated": str(now_ts - 500),
    })
    redis.hset("service:registry:market-data", mapping={
        "status": "healthy", "last_heartbeat": str(now_ts - 5),
        "commit": "abc123", "version": "1.0",
    })
    redis.hset("service:registry:paper-trading", mapping={
        "status": "healthy", "last_heartbeat": str(now_ts - 4),
    })
    redis.hset("service:registry:analysis-engine:w1", mapping={
        "status": "healthy", "last_heartbeat": str(now_ts - 6),
    })
    redis.hset("service:registry:data-gateway", mapping={
        "status": "idle", "last_heartbeat": str(now_ts - 11),
    })
    redis.hset("paper:account", mapping=PaperAccount(
        capital=1_000_000.0, realized_pnl=-3221.86, unrealized_pnl=-205.0,
        margin_used=40000.0, available_margin=960000.0, open_positions=1,
        trading_day=TODAY, daily_trades=1,
    ).to_redis_mapping())
    redis.hset("paper:positions:open", mapping={"p1": json.dumps(_position_dict())})
    redis.hset("paper:rejections:" + TODAY, mapping={
        "NIFTY:IRON_CONDOR:stale_quote": "3",
        "BANKNIFTY:CREDIT_SPREAD:pinn_shadow": "1",
    })
    return redis


def test_overview_shape_dq_and_services(tmp_path):
    redis = _seed_redis()
    data = rm.get_overview(redis, _settings(tmp_path), now=NOW)
    assert data["schema_version"] == 1
    assert data["session"]["phase"] == "open"
    idx = {i["symbol"]: i for i in data["indices"]}
    assert idx["NIFTY"]["dq"] == "OK"
    assert idx["NIFTY"]["expiry"] == "2026-12-22"
    assert idx["NIFTY"]["keyed_fields"] == 2
    assert idx["NIFTY"]["change_pct"] == pytest.approx(0.7576, abs=0.001)
    nifty = idx["NIFTY"]
    assert nifty["atm_iv"] == 13.5 and nifty["atm_iv_ce"] == 13.4 and nifty["atm_iv_pe"] == 13.6
    assert nifty["ivp"] == 21.0 and nifty["ivp_label"] == "NORMAL" and nifty["iv_skew"] == 0.2
    assert nifty["pcr"] == 0.9 and nifty["max_pain"] == 25700.0
    assert nifty["max_oi_ce_strike"] == 25800.0 and nifty["max_oi_pe_strike"] == 25700.0
    assert nifty["exp_move_1d"] == 60.0 and nifty["exp_move_sigma"] == 150.0
    assert nifty["exp_move_low"] == 25643.95 and nifty["exp_move_high"] == 25943.95
    assert nifty["future_ltp"] == 25850.0 and nifty["basis"] == pytest.approx(56.05, abs=0.01)
    assert nifty["gex_total"] == 8200.5 and nifty["gex_regime"] == "POSITIVE"
    assert nifty["gex_flip_level"] == 25750.0
    vix = data["india_vix"]
    assert vix["symbol"] == "INDIA_VIX" and vix["spot"] == 13.39
    assert vix["regime"] == "NORMAL" and vix["change_pct"] == pytest.approx(-5.44, abs=0.01)
    assert idx["BANKNIFTY"]["chain_ok"] is False and idx["BANKNIFTY"]["dq"] == "STALE"
    assert idx["BANKNIFTY"]["pcr"] is None
    assert idx["SENSEX"]["dq"] == "STALE"
    services = {s["name"]: s for s in data["services"]}
    assert services["market-data"]["ok"] is True
    assert services["analysis-engine:w1"]["ok"] is True
    assert services["data-gateway"]["status"] == "idle"
    assert services["data-gateway"]["ok"] is True
    assert services["auth-service"]["status"] == "missing" and services["auth-service"]["ok"] is False
    assert data["account"]["capital"] == pytest.approx(1_000_000.0)
    assert data["account"]["open_r_used"] == pytest.approx(0.45)
    assert data["session"]["deployed_sha"] == _settings(tmp_path).commit
    assert data["entry_gate"] in ("OPEN", "UNKNOWN")


def test_positions_are_enriched_and_chain_checked(tmp_path):
    redis = _seed_redis()
    data = rm.get_positions(redis, _settings(tmp_path), now=NOW)
    assert data["count"] == 1
    pos = data["positions"][0]
    assert pos["chain_matches"] is True
    assert pos["chain_expiry"] == "2026-12-22"
    leg = pos["legs"][0]
    assert leg["live_found"] is True
    assert leg["bid"] == 77.5 and leg["ask"] == 78.5
    assert leg["quote_age_s"] == pytest.approx(3.0, abs=0.2)
    assert pos["unrealized_est"] == pytest.approx(
        1500.0 - ((78.0 - 58.0) * 75), abs=0.01)

    # mismatch case: chain is another expiry
    redis2 = _seed_redis()
    redis2.hset("data:options_agg:NIFTY", mapping={"expiry": "2026-12-29",
                                                   "last_updated": str(NOW.timestamp())})
    pos2 = rm.get_positions(redis2, _settings(tmp_path), now=NOW)["positions"][0]
    assert pos2["chain_matches"] is False
    assert pos2["legs"][0]["live_found"] is True   # own-expiry hash still present
    # missing keyed hash for the position's own expiry -> leg not live
    redis3 = _seed_redis()
    redis3.hashes.pop("data:options_live:NIFTY:2026-12-22")
    pos3 = rm.get_positions(redis3, _settings(tmp_path), now=NOW)["positions"][0]
    assert pos3["legs"][0]["live_found"] is False


def test_decisions_read_filter_and_order(tmp_path):
    settings = _settings(tmp_path)
    folder = settings.data_dir / "paper_decisions" / TODAY
    folder.mkdir(parents=True)
    frame = pd.DataFrame([
        {"ts": "2026-12-16T09:20:00", "symbol": "NIFTY", "strategy": "CREDIT_SPREAD",
         "action": "rejected", "reason": "stale_quote", "lots": None,
         "max_loss_per_lot": None, "r_multiple": None, "risk_flag": None,
         "mark_policy": "mid"},
        {"ts": "2026-12-16T09:25:00", "symbol": "SENSEX", "strategy": "IRON_CONDOR",
         "action": "entry", "reason": "", "lots": 1,
         "max_loss_per_lot": 4500.0, "r_multiple": 0.45, "risk_flag": None,
         "mark_policy": "mid"},
    ])
    frame.to_parquet(folder / "decisions.parquet", index=False)
    data = rm.get_decisions(settings, date_str=TODAY, limit=10)
    assert data["count"] == 2
    assert data["items"][0]["symbol"] == "SENSEX"        # newest first
    filtered = rm.get_decisions(settings, date_str=TODAY, action="rejected")
    assert filtered["count"] == 1 and filtered["items"][0]["reason"] == "stale_quote"
    missing = rm.get_decisions(settings, date_str="2026-12-15")
    assert missing["missing"] is True and missing["items"] == []


def test_rejections_are_parsed():
    redis = _seed_redis()
    data = rm.get_rejections(redis, date_str=TODAY, now=NOW)
    assert data["total"] == 4
    top = data["items"][0]
    assert (top["symbol"], top["strategy"], top["reason"], top["count"]) == (
        "NIFTY", "IRON_CONDOR", "stale_quote", 3)


def test_trades_read_only_filters_and_legs(tmp_path):
    settings = _settings(tmp_path)
    settings.data_dir.mkdir(parents=True)
    db = settings.data_dir / "paper_trades.db"
    conn = sqlite3.connect(db)
    conn.executescript("""
        CREATE TABLE trades (position_id TEXT PRIMARY KEY, symbol TEXT, strategy TEXT,
            direction TEXT, mode TEXT, entry_credit REAL, margin_blocked REAL,
            exit_premium REAL, pnl REAL, exit_reason TEXT, signal_source TEXT,
            signal_score REAL, entry_ts REAL, exit_ts REAL, legs_json TEXT,
            created_at TEXT);
    """)
    conn.execute(
        "INSERT INTO trades VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        ("p1", "NIFTY", "IRON_CONDOR", "NEUTRAL", "intraday", 1500.0, 40000.0,
         700.0, 800.0, "TARGET", "RANGE_BOUND_SETUP", 0.9, 1000.0, 2000.0,
         json.dumps([{"strike": 24000.0, "side": "SELL"}]), "2026-12-16"))
    conn.commit()
    conn.close()

    data = rm.get_trades(settings, limit=10, symbol="NIFTY")
    assert data["count"] == 1
    row = data["items"][0]
    assert row["legs"][0]["strike"] == 24000.0
    assert row["exit_iso"].startswith("1970-01-01")
    assert rm.get_trades(settings, symbol="SENSEX")["count"] == 0
    assert rm.get_trades(_settings(tmp_path / "empty"))["missing"] is True


def test_ops_state_reads_manifests_and_shadow(tmp_path, monkeypatch):
    settings = _settings(tmp_path)
    eod = settings.data_dir / "options_history" / "eod" / TODAY
    eod.mkdir(parents=True)
    (eod / "manifest.json").write_text(json.dumps({
        "files": 400, "rows": {"chain:NIFTY": 100, "context:NIFTY": 2},
        "snapshots_taken": 600, "expected_snapshots": 748,
    }))
    arch = settings.data_dir / "archive" / "options_history" / "2026-07"
    arch.mkdir(parents=True)
    (arch / "2026-07-01.manifest.json").write_text(json.dumps(
        {"day": "2026-07-01", "files": [{"path": "a"}]}))
    shadow = settings.data_dir / "shadow"
    shadow.mkdir(parents=True)
    pq.write_table(pa.table({"date": ["2026-12-16"]}), shadow / "s_a.parquet")
    monkeypatch.setenv("BACKUP_TARGET", "")

    ops = rm.get_ops_state(settings, now=NOW)
    assert ops["capture"]["present"] is True and ops["capture"]["files"] == 400
    assert ops["capture"]["chain_keys"] == 1
    assert ops["archive"]["count"] == 1
    assert ops["archive"]["latest"]["day"] == "2026-07-01"
    assert ops["shadow"]["present"] is True and ops["shadow"]["rows"] == 1
    assert ops["backup_target_configured"] is False


def test_logs_allowlist_and_token_scrubbing(monkeypatch):
    def fake_run(cmd, capture_output, text, timeout):
        if cmd[cmd.index("-u") + 1] == "stockanalysis-ui":
            return SimpleNamespace(returncode=0,
                                   stdout="line 1\nSend bot123456:ABC_def-XYZ now\nBearer abc.def\n",
                                   stderr="")
        return SimpleNamespace(returncode=1, stdout="", stderr="unit not found")

    monkeypatch.setattr(rm.subprocess, "run", fake_run)
    out = rm.get_logs("stockanalysis-ui", lines=50)
    assert "bot123456" not in out["text"]
    assert "Bearer" not in out["text"]
    assert "[redacted]" in out["text"]
    with pytest.raises(ValueError):
        rm.get_logs("ssh.service")
    with pytest.raises(RuntimeError):
        rm.get_logs("stockanalysis", lines=50)


def test_decision_detail_and_legacy_rows(tmp_path):
    settings = _settings(tmp_path)
    folder = settings.data_dir / "paper_decisions" / TODAY
    folder.mkdir(parents=True)
    detail = {"trace_version": 1, "decision_id": "d1", "outcome": "rejected",
              "reason": "stale_quote", "stages": []}
    frame = pd.DataFrame([
        {"ts": "2026-12-16T09:20:00", "symbol": "NIFTY", "strategy": "IRON_CONDOR",
         "action": "rejected", "reason": "stale_quote", "decision_id": "d1",
         "detail_json": json.dumps(detail), "config_versions": None},
        {"ts": "2026-12-16T09:25:00", "symbol": "SENSEX", "strategy": "IRON_CONDOR",
         "action": "rejected", "reason": "duplicate_position", "decision_id": None,
         "detail_json": None, "config_versions": None},
    ])
    frame.to_parquet(folder / "decisions.parquet", index=False)
    listed = rm.get_decisions(settings, date_str=TODAY)
    by_symbol = {i["symbol"]: i for i in listed["items"]}
    assert by_symbol["NIFTY"]["has_detail"] is True
    assert by_symbol["NIFTY"]["decision_id"] == "d1"
    assert "detail_json" not in by_symbol["NIFTY"]
    assert by_symbol["SENSEX"]["has_detail"] is False
    out = rm.get_decision_detail(settings, TODAY, "d1")
    assert out is not None and out["detail"]["reason"] == "stale_quote"
    assert out["item"]["symbol"] == "NIFTY"
    assert rm.get_decision_detail(settings, TODAY, "nope") is None


def test_decision_detail_missing_or_legacy_file(tmp_path):
    settings = _settings(tmp_path)
    assert rm.get_decision_detail(settings, TODAY, "x") is None
    folder = settings.data_dir / "paper_decisions" / TODAY
    folder.mkdir(parents=True)
    pd.DataFrame([{"ts": "2026-12-16T09:20:00", "symbol": "NIFTY", "strategy": "X",
                   "action": "entry", "reason": ""}]).to_parquet(
        folder / "decisions.parquet", index=False)
    assert rm.get_decision_detail(settings, TODAY, "x") is None
    listed = rm.get_decisions(settings, date_str=TODAY)
    assert listed["items"][0]["has_detail"] is False
