from __future__ import annotations

import json
import threading
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import pandas as pd
import pytest

import services.market_data.chain_recorder as cr
from services.analysis_engine.analyser.LiveOptionsHistory import LiveOptionsHistory, effective_max_snapshots
from tools.options_backtest import data_quality
from tools.options_backtest.loader import DayData, load_day
from tools.strategy_lab.book import DayBook

IST = ZoneInfo("Asia/Kolkata")


class FakeTickStore:
    def __init__(self, expiry="2026-12-24"):
        self._lock = threading.Lock()
        self._zerodha_data = {"last_price": 20_000.0}
        self.options_aggregate = {
            "expiry": expiry, "atm_strike": 20_000.0,
            "atm_straddle_premium": 180.0, "live_pcr": 0.9,
        }
        self.futures_live = {
            "current": {"ltp": 20_050.0, "oi": 1000, "volume": 500, "change": 0.2,
                        "depth": {"buy": [{"price": 20049.5, "quantity": 75, "orders": 3}],
                                  "sell": [{"price": 20050.5, "quantity": 60, "orders": 2}]}},
            "next": {"ltp": 20100.0, "oi": 500, "volume": 100},
        }
        self.option_tick_count = 4
        self.options_live = {
            20000.0: {
                "CE": {"ltp": 120.0, "bid": 119.5, "ask": 120.5, "oi": 1000,
                       "open_oi": 900, "prev_oi": 950, "has_oi": True, "volume": 1000},
                "PE": {"ltp": 110.0, "bid": 109.5, "ask": 110.5, "oi": 800,
                       "open_oi": 700, "prev_oi": 750, "has_oi": True, "volume": 900},
            },
        }


class FakeObj:
    stock_symbol = "NIFTY"

    def __init__(self, expiry="2026-12-24"):
        self._tick_store = FakeTickStore(expiry)


def _rec(tmp_path, expiry="2026-12-24"):
    return cr.ChainRecorder([FakeObj(expiry)], root=tmp_path)


@pytest.fixture(autouse=True)
def _trading(monkeypatch):
    monkeypatch.setattr(cr, "is_trading_day", lambda d=None: True)


def test_flag_off_invariance_15_30_stop_and_expected_counts(tmp_path, monkeypatch):
    monkeypatch.delenv("CAS_SESSION_ENABLED", raising=False)
    monkeypatch.delenv("CAS_CAPTURE_EXTENDED", raising=False)
    rec = _rec(tmp_path)
    assert rec._capture_window(datetime(2026, 12, 21, 10, 0)) == "cts"
    assert rec._capture_window(datetime(2026, 12, 21, 15, 31)) is None
    base_total, ext_total = rec._expected_counts(datetime(2026, 12, 21, 10, 0))
    assert base_total == 748
    assert ext_total == 0
    rec._capture_chain(datetime(2026, 12, 21, 10, 0))
    row = rec._chain["NIFTY"][0]
    assert row["capture_window"] == "cts"
    assert row["segment"] == "index_opt"
    assert row["session_phase"] == "OPEN"


def test_flag_on_non_expiry_phases_tags_and_manifest(tmp_path, monkeypatch):
    monkeypatch.setenv("CAS_SESSION_ENABLED", "true")
    monkeypatch.setenv("CAS_CAPTURE_EXTENDED", "true")
    rec = _rec(tmp_path, expiry="2026-12-24")
    assert rec._capture_window(datetime(2026, 12, 21, 15, 29)) == "cts"
    assert rec._capture_window(datetime(2026, 12, 21, 15, 35)) == "cas"
    assert rec._capture_window(datetime(2026, 12, 21, 15, 42)) == "fno_ext"
    assert rec._capture_window(datetime(2026, 12, 21, 15, 45)) is None

    rec._capture_chain(datetime(2026, 12, 21, 10, 0), "cts")
    rec._capture_chain(datetime(2026, 12, 21, 15, 35), "cas")
    cas_rows = rec._chain["NIFTY"][len(rec._chain["NIFTY"]) - 2:]
    assert all(r["capture_window"] == "cas" for r in cas_rows)
    assert all(r["session_phase"] == "CAS_ENTRY" for r in cas_rows)
    assert all(r["segment"] == "index_opt" for r in cas_rows)
    assert rec._cas_snapshots_taken == 1
    assert rec._cas_ticks_observed == 2
    rec._capture_chain(datetime(2026, 12, 21, 15, 42), "fno_ext")
    assert rec._chain["NIFTY"][-1]["capture_window"] == "fno_ext"
    assert rec._chain["NIFTY"][-1]["session_phase"] == "FNO_EXTENDED"

    rec._capture_futures(datetime(2026, 12, 21, 15, 35), "cas")
    fut = rec._fut["NIFTY"][-1]
    assert fut["segment"] == "index_fut" and fut["capture_window"] == "cas"
    rec._capture_index(datetime(2026, 12, 21, 15, 35), "cas")
    idx = rec._idx[-1]
    assert idx["segment"] == "spot" and idx["capture_window"] == "cas"
    rec._flush_all()
    manifest = json.loads(next(Path(tmp_path).rglob("manifest.json")).read_text())
    assert manifest["expected_snapshots_base"] == 748
    assert manifest["expected_snapshots_ext"] == 30
    assert manifest["expected_chain_snapshots"] == 778
    assert manifest["snapshots_taken"] == 1
    assert manifest["cas_snapshots_taken"] == 2
    assert manifest["cas_ticks_observed"] == 4


def test_expiry_day_stops_expiring_chain_and_current_futures(tmp_path, monkeypatch):
    monkeypatch.setenv("CAS_SESSION_ENABLED", "true")
    monkeypatch.setenv("CAS_CAPTURE_EXTENDED", "true")
    rec = _rec(tmp_path, expiry="2026-12-22")
    rec._capture_chain(datetime(2026, 12, 22, 15, 35), "cas")
    # context row still written, but no option chain rows for expiring contract
    assert rec._chain.get("NIFTY") is None
    assert rec._ctx["NIFTY"][-1]["capture_window"] == "cas"
    assert rec._cas_ticks_observed == 0
    rec._capture_futures(datetime(2026, 12, 22, 15, 35), "cas")
    keys = [r["expiry_key"] for r in rec._fut["NIFTY"]]
    assert keys == ["next"]

    rec2 = _rec(tmp_path / "next", expiry="2026-12-29")
    rec2._capture_chain(datetime(2026, 12, 22, 15, 35), "cas")
    assert rec2._chain["NIFTY"]
    assert rec2._chain["NIFTY"][0]["capture_window"] == "cas"
    assert rec2._cas_ticks_observed == 2


def test_legacy_parquet_loader_defaults_cts_and_backtest_filter(tmp_path, monkeypatch):
    monkeypatch.delenv("CAS_SESSION_ENABLED", raising=False)
    root = tmp_path
    d = "2026-12-21"
    chain_cols = [c for c in cr.CHAIN_COLUMNS if c not in ("session_phase", "segment", "capture_window")]
    ctx_cols = [c for c in cr.CONTEXT_COLUMNS if c not in ("session_phase", "segment", "capture_window")]
    chain_rows = []
    ctx_rows = []
    for i, (sid, ts) in enumerate([("s1", "2026-12-21T10:00:00"), ("s2", "2026-12-21T15:35:00")]):
        row = {c: None for c in chain_cols}
        row.update({"snapshot_id": sid, "ts": ts, "symbol": "NIFTY", "expiry": d,
                    "strike": 20000.0, "side": "CE", "ltp": 100.0, "bid": 99.0,
                    "ask": 101.0, "spot": 20000.0})
        chain_rows.append(row)
        crow = {c: None for c in ctx_cols}
        crow.update({"snapshot_id": sid, "ts": ts, "symbol": "NIFTY", "spot": 20000.0,
                     "atm_strike": 20000.0, "atm_straddle": 200.0, "expiry": d})
        ctx_rows.append(crow)
    # mixed file: add capture_window column only by second row? legacy missing columns entirely
    cdir = root / "chain" / "NIFTY" / d; cdir.mkdir(parents=True)
    pd.DataFrame(chain_rows).to_parquet(cdir / "1000.parquet", index=False)
    xdir = root / "context" / "NIFTY" / d; xdir.mkdir(parents=True)
    pd.DataFrame(ctx_rows).to_parquet(xdir / "1000.parquet", index=False)
    day = load_day(root, d, "NIFTY")
    assert set(day.context["capture_window"]) == {"cts"}
    assert set(day.chain["capture_window"]) == {"cts"}
    assert len(day.snapshots()) == 2
    assert "capture_window" in day.snapshots()[0].ctx
    # now create a DayData with mixed cts/cas manually
    chain_mix = day.chain.copy(); ctx_mix = day.context.copy()
    ctx_mix.loc[ctx_mix["snapshot_id"] == "s2", "capture_window"] = "cas"
    chain_mix.loc[chain_mix["snapshot_id"] == "s2", "capture_window"] = "cas"
    mixed = DayData(root=root, date=d, symbol="NIFTY", chain=chain_mix, context=ctx_mix, futures=day.futures)
    assert len(mixed.snapshots()) == 1
    assert len(mixed.snapshots(include_cas=True)) == 2
    assert len(DayBook.from_day(mixed).times) == 1
    assert len(DayBook.from_day(mixed, include_cas=True).times) == 2


def test_live_options_history_sizing(monkeypatch):
    monkeypatch.delenv("CAS_SESSION_ENABLED", raising=False)
    monkeypatch.delenv("CAS_CAPTURE_EXTENDED", raising=False)
    assert effective_max_snapshots() == 375
    monkeypatch.setenv("CAS_SESSION_ENABLED", "true")
    monkeypatch.setenv("CAS_CAPTURE_EXTENDED", "true")
    now = datetime(2026, 12, 21, 10, 0, tzinfo=IST)
    assert effective_max_snapshots(expiry="2026-12-24", now=now) == 390
    exp_day = datetime(2026, 12, 22, 10, 0, tzinfo=IST)
    assert effective_max_snapshots(expiry="2026-12-22", now=exp_day) == 375
    assert LiveOptionsHistory("NIFTY", expiry="2026-12-24", now=now)._buf.maxlen == 390


def test_data_quality_expected_counts(monkeypatch):
    monkeypatch.delenv("CAS_SESSION_ENABLED", raising=False)
    monkeypatch.delenv("CAS_CAPTURE_EXTENDED", raising=False)
    assert data_quality.expected_snapshots_per_symbol("2026-12-21") == 748
    monkeypatch.setenv("CAS_SESSION_ENABLED", "true")
    monkeypatch.setenv("CAS_CAPTURE_EXTENDED", "true")
    assert data_quality.expected_snapshots_per_symbol("2026-12-04") == 748
    assert data_quality.expected_snapshots_per_symbol("2026-12-21", expiry="2026-12-24") == 778
    assert data_quality.expected_snapshots_per_symbol("2026-12-22", expiry="2026-12-22") == 748
    cov = data_quality.coverage({"NIFTY": 778}, trade_date="2026-12-21", expiry="2026-12-24")
    assert cov["worst"] == 1.0 and cov["expected_per_symbol"] == 778
