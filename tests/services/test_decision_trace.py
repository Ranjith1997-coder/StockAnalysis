"""DD-1: decision trace capture (trace model, builder, gate/filters, recorder)."""
from __future__ import annotations

import json
import time
from datetime import datetime
from unittest.mock import MagicMock, patch

import pytest

from services.paper_trading import main as pt_main
from services.paper_trading.models import PaperAccount, PaperPosition
from services.paper_trading.signal_router import EntrySignal, check_entry_filters
from services.paper_trading.span_calculator import SpanCalculator
from services.paper_trading.strategy_builder import build_position
from services.paper_trading.trace import Trace
from tests.services.test_paper_quote_policy import (
    _strict_redis,
    _strict_signal,
    _strict_ticks,
)
from tests.services.test_strategy_builder import _nifty_instruments

NOW = datetime(2026, 7, 19, 10, 0)


def _stage(doc, stage_id):
    return next(s for s in doc["stages"] if s["id"] == stage_id)


def test_trace_fail_marks_stage_and_skips_later_stages():
    t = Trace("test.pipeline", decision_id="d1")
    t.check("gate", "options_agg_age", "pass", observed=1.2, threshold=10, unit="s")
    t.fail("quotes", "stale_quote", "stale_quote", label="24000PE",
           observed={"age_s": 14.2}, threshold={"age_s": 10},
           summary="24000PE quote 14.2s old (limit 10s)")
    doc = t.to_dict()
    assert doc["trace_version"] == 1 and doc["decision_id"] == "d1"
    assert doc["outcome"] == "rejected" and doc["reason"] == "stale_quote"
    assert doc["summary"].startswith("24000PE quote")
    gate = _stage(doc, "gate")
    assert gate["status"] == "pass" and gate["checks"][0]["observed"] == 1.2
    quotes = _stage(doc, "quotes")
    assert quotes["status"] == "fail"
    check = quotes["checks"][0]
    assert check["status"] == "fail" and check["reason"] == "stale_quote"
    assert check["observed"] == {"age_s": 14.2}
    assert check["threshold"] == {"age_s": 10}
    sizing = _stage(doc, "sizing")
    assert sizing["status"] == "skipped"
    assert "stopped at Quote quality & greeks: stale_quote" in sizing["note"]
    signal_stage = _stage(doc, "signal")
    assert signal_stage["status"] == "skip"


def test_trace_entry_outcome_and_summary():
    t = Trace("test.pipeline")
    t.check("gate", "entry_window", "pass", observed="10:00")
    t.fail("structure", "no_strikes", "no_strikes")
    t.reason = ""  # rejected cannot be flipped silently; we just verify entry path here
    t2 = Trace("test.pipeline")
    t2.check("structure", "expiry", "pass", observed="2026-07-21")
    t2.outcome = "entry"
    t2.summary = "Entered IRON_CONDOR"
    doc = t2.to_dict()
    assert doc["outcome"] == "entry" and doc["summary"] == "Entered IRON_CONDOR"
    assert _stage(doc, "structure")["status"] == "pass"
    assert _stage(doc, "quotes")["status"] == "skip"


def test_builder_rejection_records_failing_quote_check(monkeypatch):
    monkeypatch.setenv("PAPER_ENTRY_QUOTE_GATE", "strict")
    ticks = _strict_ticks(time.time() - 300)
    span = SpanCalculator(_nifty_instruments())
    trace = Trace("paper_trading.handle_entry_signal")
    reasons: list[str] = []
    chain = [f"{s}.0_CE" for s in range(23800, 25300, 50)]
    with patch.object(span, "calculate_margin", return_value=68578.86):
        pos = build_position(
            _strict_signal(), _strict_redis(ticks, chain), span,
            PaperAccount(capital=1_000_000.0), now=NOW,
            rejection_reason=reasons, trace=trace,
        )
    assert pos is None and reasons == ["stale_quote"]
    doc = trace.to_dict()
    assert doc["outcome"] == "rejected" and doc["reason"] == "stale_quote"
    quotes = _stage(doc, "quotes")
    assert quotes["status"] == "fail"
    check = quotes["checks"][0]["id"]
    assert check == "stale_quote"
    fail = quotes["checks"][0]
    assert fail["observed"]["age_s"] >= 299 and fail["threshold"] == {"age_s": 120}
    assert "old (limit 120s)" in doc["summary"]
    structure = _stage(doc, "structure")
    assert structure["status"] == "pass" and any(c["id"] == "expiry" for c in structure["checks"])
    assert _stage(doc, "sizing")["status"] == "skipped"


def test_builder_entry_trace_has_all_stages_and_context(monkeypatch):
    monkeypatch.setenv("PAPER_ENTRY_QUOTE_GATE", "strict")
    monkeypatch.setenv("PAPER_RISK_MODE", "r")
    ticks = _strict_ticks(time.time())
    for tick in ticks.values():
        tick["bid_qty1"] = 500
        tick["ask_qty1"] = 500
    span = SpanCalculator(_nifty_instruments())
    trace = Trace("paper_trading.handle_entry_signal")
    chain = [f"{s}.0_CE" for s in range(23800, 25300, 50)]
    with patch.object(span, "calculate_margin", return_value=68578.86):
        pos = build_position(
            _strict_signal(), _strict_redis(ticks, chain), span,
            PaperAccount(capital=1_000_000.0), now=NOW, trace=trace,
        )
    assert pos is not None
    doc = trace.to_dict()
    assert all(_stage(doc, sid)["status"] == "pass"
               for sid in ("structure", "quotes", "sizing", "execution"))
    assert len(doc["context"]["quotes"]) == 4
    assert doc["context"]["quotes"][0]["strike"] == 24000.0
    assert doc["context"]["sizing"]["lots"] == pos.legs[0].lots
    assert doc["context"]["execution"]["position_id"] == pos.position_id
    assert doc["context"]["execution"]["entry_credit"] == pytest.approx(pos.entry_credit, abs=0.02)
    sizing_check = _stage(doc, "sizing")["checks"][0]
    assert sizing_check["id"] == "r_math" and "lots = floor(" in sizing_check["note"]


def test_gate_and_filters_record_checks():
    trace = Trace("test")
    redis = MagicMock()
    redis.hgetall.return_value = {"expiry": "2026-12-22", "last_updated": "1"}
    now = datetime(2026, 12, 17, 10, 0)
    with patch.object(pt_main, "is_trading_day", return_value=True), \
            patch.object(pt_main, "_max_sensibull_age_seconds", return_value=0):
        reason = pt_main.check_entry_gate(redis, "NIFTY", now=now, trace=trace)
    assert reason == "stale_options_agg"
    doc = trace.to_dict()
    gate = _stage(doc, "gate")
    assert gate["status"] == "fail"
    failed = [c for c in gate["checks"] if c["status"] == "fail"][0]
    assert failed["id"] == "options_agg_age" and failed["observed"] > 10

    t2 = Trace("test")
    account = PaperAccount(capital=1_000_000.0, margin_used=0.0, daily_realized_pnl=0.0)
    dup = PaperPosition(position_id="p1", symbol="NIFTY", strategy="IRON_CONDOR",
                        mode="intraday", direction="NEUTRAL", legs=[], expiry="2026-12-22",
                        scrip="NIFTY", lot_size=75, entry_timestamp=0.0,
                        entry_credit=0.0, margin_blocked=0.0)
    redis2 = MagicMock()
    redis2.get.return_value = None
    redis2.hlen.return_value = 1
    ok, why = check_entry_filters(
        EntrySignal(strategy="IRON_CONDOR", symbol="NIFTY"), redis2, account,
        [dup], max_positions=6, trace=t2,
    )
    assert ok is False and why == "duplicate_position"
    filters = _stage(t2.to_dict(), "filters")
    assert filters["status"] == "fail"
    ids = [c["id"] for c in filters["checks"]]
    assert ids == ["cooldown", "max_positions", "duplicate"]
    assert filters["checks"][-1]["status"] == "fail"
    assert filters["checks"][-1]["observed"] == "p1"


def test_record_decision_persists_trace_payload():
    captured = {}

    class _Rec:
        def record(self, payload):
            captured.update(payload)

    signal = EntrySignal(strategy="IRON_CONDOR", symbol="NIFTY",
                         signal_source="RANGE_BOUND_SETUP", mode="intraday")
    trace = Trace("test", decision_id="d-123")
    trace.fail("filters", "duplicate", "duplicate_position", summary="dup")
    with patch.object(pt_main, "get_decision_recorder", return_value=_Rec()):
        pt_main._record_decision(signal, "rejected", reason="duplicate_position",
                                 detail=trace.to_dict())
    assert captured["decision_id"] == "d-123"
    assert json.loads(captured["detail_json"])["reason"] == "duplicate_position"
    assert json.loads(captured["config_versions"]) == {"weights": None, "paper": None}


def test_decision_recorder_columns_include_trace_fields():
    from services.paper_trading.decision_recorder import COLUMNS
    assert {"decision_id", "detail_json", "config_versions"} <= set(COLUMNS)
