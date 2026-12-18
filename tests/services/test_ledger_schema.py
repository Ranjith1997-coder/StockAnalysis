"""Ledger schema migration and Phase 0 persistence."""
from __future__ import annotations

import json
import sqlite3

from services.paper_trading import ledger
from services.paper_trading.models import OptionLeg, PaperPosition


def _position() -> PaperPosition:
    legs = [
        OptionLeg(24000.0, "PE", "SELL", 1, 15.0, 5.0, current_source="mid", last_mark_ts=123.0),
        OptionLeg(23900.0, "PE", "BUY", 1, 10.0, 3.0),
    ]
    return PaperPosition(
        position_id="pid1", symbol="NIFTY", strategy="IRON_CONDOR", mode="intraday",
        direction="NEUTRAL", legs=legs, expiry="2026-12-22", scrip="NIFTY",
        lot_size=75, entry_timestamp=10.0, entry_credit=100.0, margin_blocked=1000.0,
        status="CLOSED", exit_timestamp=20.0, exit_premium=50.0, pnl=-25.0,
        exit_reason="STOP_LOSS", signal_source="RANGE_BOUND_SETUP", signal_score=1.0,
        signal_context={}, risk_unit=10000.0, max_loss_per_lot=5000.0, r_multiple=0.25,
        risk_flag="over_risk_unit", depth_capped=True, mark_policy="mid", trigger_reason="STOP_LOSS",
        trigger_streak=2, settlement_source="OFFICIAL_CLOSE", settlement_value=23800.0,
        settlement_charges=9.375, entry_spot=24500.0,
    )


def _cols(db):
    return {r[1] for r in sqlite3.connect(db).execute("PRAGMA table_info(trades)")}


def test_init_db_migrates_legacy_schema(tmp_path, monkeypatch):
    db = tmp_path / "old.db"
    conn = sqlite3.connect(db)
    conn.executescript(
        "CREATE TABLE trades (position_id TEXT PRIMARY KEY, symbol TEXT NOT NULL, "
        "strategy TEXT NOT NULL, direction TEXT, mode TEXT, entry_credit REAL, "
        "margin_blocked REAL, exit_premium REAL, pnl REAL, exit_reason TEXT, "
        "signal_source TEXT, signal_score REAL, entry_ts REAL, exit_ts REAL, "
        "legs_json TEXT, created_at TEXT DEFAULT (datetime('now')));"
    )
    conn.commit()
    conn.close()
    monkeypatch.setattr(ledger, "DB_PATH", str(db))

    ledger.init_db()
    assert {
        "risk_unit", "max_loss_per_lot", "r_multiple", "risk_flag", "mark_policy",
        "trigger_reason", "trigger_streak", "settlement_source", "settlement_value",
        "settlement_charges", "entry_spot",
    } <= _cols(db)

    ledger.insert_trade(_position())
    conn = sqlite3.connect(db)
    conn.row_factory = sqlite3.Row
    row = dict(conn.execute("SELECT * FROM trades WHERE position_id='pid1'").fetchone())
    assert row["r_multiple"] == 0.25
    assert row["risk_flag"] == "over_risk_unit"
    assert row["mark_policy"] == "mid"
    assert row["settlement_source"] == "OFFICIAL_CLOSE"
    assert row["settlement_charges"] == 9.375
    assert row["entry_spot"] == 24500.0
    assert row["trigger_streak"] == 2
    assert row["depth_capped"] == 1
    legs = json.loads(row["legs_json"])
    assert legs[0]["current_source"] == "mid"
    assert legs[0]["last_mark_ts"] == 123.0


def test_fresh_db_has_all_columns(tmp_path, monkeypatch):
    monkeypatch.setattr(ledger, "DB_PATH", str(tmp_path / "new.db"))
    ledger.init_db()
    assert {"r_multiple", "settlement_charges", "entry_spot"} <= _cols(tmp_path / "new.db")
