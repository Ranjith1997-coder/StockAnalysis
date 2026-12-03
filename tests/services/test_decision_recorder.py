"""Decision recorder + trade context fields (attribution inputs)."""
from __future__ import annotations

from datetime import datetime, time as dtime

import pandas as pd
import pytest

from services.paper_trading import decision_recorder as dr
from services.paper_trading import main as pt_main
from services.paper_trading.signal_router import EntrySignal

COLUMNS = dr.COLUMNS


def _signal() -> EntrySignal:
    return EntrySignal(strategy="IRON_CONDOR", symbol="NIFTY",
                       put_wall_strike=25_350.0, call_wall_strike=25_650.0,
                       level="MODERATE", score=55.0, signal_source="TEST")


def _read(tmp_path):
    path = tmp_path / datetime.now().date().isoformat() / "decisions.parquet"
    assert path.is_file(), "no decision file written"
    return pd.read_parquet(path)


class TestDecisionRecorderUnit:
    def test_round_trip(self, tmp_path):
        recorder = dr.reset_decisions_for_tests(str(tmp_path))
        recorder.record({"symbol": "NIFTY", "strategy": "IRON_CONDOR",
                         "source": "TEST", "action": "entry", "reason": "",
                         "margin_per_lot": 68_813.0, "lots": 1, "pinn_z": 1.2})
        recorder.flush()
        recorder.stop()

        frame = _read(tmp_path)
        assert list(frame.columns) == COLUMNS
        assert frame.iloc[0]["action"] == "entry"
        assert frame.iloc[0]["margin_per_lot"] == 68_813.0

    def test_two_flushes_accumulate(self, tmp_path):
        recorder = dr.reset_decisions_for_tests(str(tmp_path))
        recorder.record({"symbol": "NIFTY", "strategy": "IC", "action": "rejected",
                         "reason": "stale_sensibull"})
        recorder.flush()
        recorder.record({"symbol": "SENSEX", "strategy": "IC", "action": "entry"})
        recorder.flush()
        recorder.stop()

        frame = _read(tmp_path)
        assert len(frame) == 2
        assert set(frame["symbol"]) == {"NIFTY", "SENSEX"}


class TestRejectionIsRecorded:
    def test_gate_rejection_writes_decision(self, fake_redis, tmp_path, monkeypatch):
        recorder = dr.reset_decisions_for_tests(str(tmp_path))
        monkeypatch.setattr(pt_main, "is_trading_day", lambda _d: True)
        monkeypatch.setattr(pt_main, "ENTRY_WINDOW_START", dtime(0, 0))
        monkeypatch.setattr(pt_main, "ENTRY_WINDOW_END", dtime(23, 59))

        pt_main._handle_entry_signal(fake_redis, None, _signal())
        recorder.stop()

        frame = _read(tmp_path)
        assert len(frame) == 1
        row = frame.iloc[0]
        assert row["action"] == "rejected"
        assert row["reason"] == "stale_options_agg"
        assert row["put_wall"] == 25_350.0


class TestTradeContextFields:
    def test_closed_trade_records_margin_and_timestamps(self, fake_redis, monkeypatch, tmp_path):
        from services.paper_trading import ledger
        from tests.integration.test_paper_trading_state import _position

        monkeypatch.setattr(ledger, "DB_PATH", str(tmp_path / "paper.db"))
        ledger.init_db()
        monkeypatch.setattr(pt_main, "TELEGRAM_NOTIFICATIONS", type(
            "T", (), {"send_live_options_notification": lambda *a, **k: None})())

        pt_main.persist_new_position(fake_redis, _position())
        pt_main.persist_closed_position(fake_redis, _position(closed=True))

        trade = fake_redis.xrange(pt_main.TRADES_STREAM)[0][1]
        assert float(trade["entry_timestamp"]) > 0
        assert float(trade["exit_timestamp"]) > 0
        assert int(trade["lots"]) == 1
        assert float(trade["margin_per_lot"]) == pytest.approx(120_000.0)
