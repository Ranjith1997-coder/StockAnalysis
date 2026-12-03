"""Recorder + recorded-signal replay tests (M2 Step 2)."""
from __future__ import annotations

import json
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import patch

import pandas as pd
import pytest

from services.analysis_engine.result_recorder import ResultRecorder
from tests.tools.test_options_backtest import (
    DATE, SIGNAL, SYMBOL, ladder, write_day,
)
from tools.options_backtest.analysis import analysis_available, load_results, result_time
from tools.options_backtest.loader import MissingCaptureError
from tools.options_backtest.simulate import BacktestConfig, Backtester

FRAME_COLUMNS = [
    "ts", "symbol", "is_index", "mode", "result", "trend_found", "error",
    "analysis_json", "score_result_json", "cycle_id", "job_id",
]


def _result(stamp: str, strategy: str = "IRON_CONDOR") -> dict:
    analysis = {
        "NEUTRAL": {
            "RANGE_BOUND_SETUP": {
                "strategy": strategy, "put_wall_strike": 24_900.0,
                "call_wall_strike": 25_100.0, "direction": "NEUTRAL",
            }
        }
    }
    return {
        "timestamp": str(datetime.fromisoformat(stamp).timestamp()),
        "symbol": SYMBOL,
        "is_index": "true",
        "mode": "intraday",
        "result": "SUCCESS",
        "trend_found": "false",
        "analysis_json": json.dumps(analysis),
        "cycle_id": "1",
        "job_id": "j1",
    }


class TestRecorder:
    def test_records_flushes_and_loads(self, tmp_path):
        recorder = ResultRecorder(root=str(tmp_path), flush_interval=3600)
        recorder.record(_result("2026-11-24T09:25:00"))
        recorder.record(_result("2026-11-24T09:29:00"))
        written = recorder.flush()
        recorder.stop()

        assert written == 2
        files = list((tmp_path / SYMBOL / DATE).glob("*.parquet"))
        assert len(files) == 1
        rows = load_results(tmp_path, DATE, SYMBOL)
        assert [r["ts"] for r in rows] == [
            "2026-11-24T09:25:00", "2026-11-24T09:29:00",
        ]
        manifest = json.loads(
            (tmp_path / "eod" / DATE / "manifest.json").read_text()
        )
        assert manifest["rows"][f"{SYMBOL}:{DATE}"] == 2

    def test_same_bucket_rewrites_one_file(self, tmp_path):
        recorder = ResultRecorder(root=str(tmp_path), flush_interval=3600)
        recorder.record(_result("2026-11-24T09:25:00"))
        recorder.flush()
        recorder.record(_result("2026-11-24T09:29:00"))
        recorder.flush()
        recorder.stop()

        files = list((tmp_path / SYMBOL / DATE).glob("*.parquet"))
        assert len(files) == 1
        assert [r["ts"] for r in load_results(tmp_path, DATE, SYMBOL)] == [
            "2026-11-24T09:25:00", "2026-11-24T09:29:00",
        ]

    def test_new_bucket_creates_a_second_file(self, tmp_path):
        recorder = ResultRecorder(root=str(tmp_path), flush_interval=3600)
        recorder.record(_result("2026-11-24T09:29:00"))
        recorder.record(_result("2026-11-24T09:31:00"))
        recorder.flush()
        recorder.stop()

        files = sorted((tmp_path / SYMBOL / DATE).glob("*.parquet"))
        assert [p.stem for p in files] == ["0900", "0930"]

    def test_disabled_recorder_is_a_noop(self, tmp_path):
        recorder = ResultRecorder(root="", flush_interval=3600)
        recorder.record(_result("2026-11-24T09:25:00"))
        assert recorder.flush() == 0
        recorder.stop()
        assert not list(tmp_path.iterdir())

    def test_loader_rejects_schema_drift(self, tmp_path):
        folder = tmp_path / SYMBOL / DATE
        folder.mkdir(parents=True)
        pd.DataFrame([{"ts": "2026-11-24T09:25:00"}]).to_parquet(
            folder / "092500.parquet", index=False
        )
        with pytest.raises(MissingCaptureError, match="missing columns"):
            load_results(tmp_path, DATE, SYMBOL)

    def test_availability(self, tmp_path):
        assert analysis_available(tmp_path, DATE) is False
        folder = tmp_path / SYMBOL / DATE
        folder.mkdir(parents=True)
        (folder / "092500.parquet").write_bytes(b"x")
        assert analysis_available(tmp_path, DATE) is True
        assert analysis_available(tmp_path, DATE, SYMBOL) is True


class TestRecordedReplay:
    def _day(self, tmp_path):
        base = datetime(2026, 11, 24, 9, 25)
        write_day(tmp_path, [
            (base, 25_000.0, ladder()),
            (base + timedelta(minutes=5), 25_000.0, ladder(put_shift=-70, call_shift=-70)),
        ])

    def _history(self, tmp_path) -> Path:
        history = tmp_path / "analysis"
        folder = history / SYMBOL / DATE
        folder.mkdir(parents=True)
        pd.DataFrame([{
            "ts": "2026-11-24T09:25:00", "symbol": SYMBOL, "is_index": "true",
            "mode": "intraday", "result": "SUCCESS", "trend_found": "false",
            "error": "", "analysis_json": "{}", "score_result_json": "{}",
            "cycle_id": "1", "job_id": "j1",
        }])[FRAME_COLUMNS].to_parquet(folder / "092500.parquet", index=False)
        return history

    def test_recorded_signals_drive_entries(self, tmp_path):
        self._day(tmp_path)
        history = self._history(tmp_path)
        entry = type(SIGNAL)
        from services.paper_trading.signal_router import EntrySignal

        signal = EntrySignal(strategy="IRON_CONDOR", symbol=SYMBOL,
                             put_wall_strike=24_900.0, call_wall_strike=25_100.0)

        config = BacktestConfig(
            root=tmp_path, date=DATE, symbols=(SYMBOL,),
            signal_source="recorded", analysis_root=history,
        )
        with patch("tools.options_backtest.simulate.parse_analysis_result",
                   return_value=([signal], [])):
            result = Backtester(config).run()

        assert result.signal_source == "recorded"
        assert len([o for o in result.outcomes if o.status == "entered"]) == 1
        del entry

    def test_recorded_without_history_raises(self, tmp_path):
        self._day(tmp_path)
        config = BacktestConfig(
            root=tmp_path, date=DATE, symbols=(SYMBOL,),
            signal_source="recorded", analysis_root=tmp_path / "missing",
        )
        with pytest.raises(MissingCaptureError, match="no recorded analysis"):
            Backtester(config).run()

    def test_auto_falls_back_to_recompute_without_history(self, tmp_path):
        self._day(tmp_path)
        config = BacktestConfig(
            root=tmp_path, date=DATE, symbols=(SYMBOL,),
            signal_source="auto", analysis_root=tmp_path / "missing",
            signals=(SIGNAL,),
        )
        result = Backtester(config).run()
        assert result.signal_source == "recompute"

    def test_result_time_parses(self):
        assert result_time({"ts": "2026-11-24T09:25:00"}) == datetime(2026, 11, 24, 9, 25)


class TestHarnessRecordsAnalysis:
    def test_harness_produces_replayable_history(self, tmp_path):
        import fakeredis

        from services.common.redis_proxy import RedisProxy
        from tests.e2e.sim.config import load_scenarios
        from tests.e2e.sim.harness import Harness

        scenario = {s.name: s for s in load_scenarios()}["range_day"]
        capture = tmp_path / "capture"
        history = tmp_path / "analysis"
        proxy = RedisProxy.__new__(RedisProxy)
        proxy._client = fakeredis.FakeRedis(decode_responses=True)

        Harness(scenario, proxy, capture_root=capture,
                analysis_root=history).run()

        assert analysis_available(history, scenario.date.isoformat())
        rows = load_results(history, scenario.date.isoformat(), "NIFTY")
        assert rows and all(r["result"] for r in rows)

        result = Backtester(BacktestConfig(
            root=capture, date=scenario.date.isoformat(),
            symbols=("NIFTY", "BANKNIFTY"), signals=(),
            signal_source="recorded", analysis_root=history,
        )).run()

        assert result.signal_source == "recorded"
        bank_rows = load_results(history, scenario.date.isoformat(), "BANKNIFTY")
        assert result.analysis_cycles == len(rows) + len(bank_rows)
