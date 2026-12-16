"""INT-4b: mid marks, liquidation stops, two-cycle confirmation, entry quote gates."""

from __future__ import annotations

import json
import time
from datetime import datetime
from unittest.mock import MagicMock, patch

from services.paper_trading import engine
from services.paper_trading.models import OptionLeg, PaperAccount, PaperPosition
from services.paper_trading.signal_router import EntrySignal
from services.paper_trading.span_calculator import SpanCalculator
from services.paper_trading.strategy_builder import build_position
from tests.services.test_strategy_builder import _live_hash, _nifty_instruments

NOW = datetime(2026, 12, 16, 10, 0)


def _position():
    legs = [
        OptionLeg(24000.0, "PE", "SELL", 1, 80.0, 80.0),
        OptionLeg(23900.0, "PE", "BUY", 1, 60.0, 60.0),
        OptionLeg(25000.0, "CE", "SELL", 1, 75.0, 75.0),
        OptionLeg(25100.0, "CE", "BUY", 1, 55.0, 55.0),
    ]
    return PaperPosition(
        position_id="p1",
        symbol="NIFTY",
        strategy="IRON_CONDOR",
        mode="intraday",
        direction="NEUTRAL",
        legs=legs,
        expiry="2026-12-22",
        scrip="NIFTY22DEC",
        lot_size=75,
        entry_timestamp=0.0,
        entry_credit=3000.0,
        margin_blocked=40000.0,
    )


def _tick(ltp, bid, ask, recv_ts, qty=100):
    return json.dumps(
        {
            "ltp": ltp,
            "bid": bid,
            "ask": ask,
            "bid_qty1": qty,
            "ask_qty1": qty,
            "recv_ts": recv_ts,
        }
    )


def _redis(live):
    redis = MagicMock()
    agg = {"last_updated": str(NOW.timestamp()), "expiry": "2026-12-22"}

    def hgetall(key):
        if "options_agg" in key:
            return agg
        return live

    redis.hgetall.side_effect = hgetall
    return redis


def _live(
    ts,
    pe_short=(84.0, 85.0),
    pe_long=(62.0, 63.0),
    call=(77.0, 78.0),
    wing=(55.0, 56.0),
):
    return {
        "24000.0_PE": _tick(sum(pe_short) / 2, *pe_short, ts),
        "23900.0_PE": _tick(sum(pe_long) / 2, *pe_long, ts),
        "25000.0_CE": _tick(sum(call) / 2, *call, ts),
        "25100.0_CE": _tick(sum(wing) / 2, *wing, ts),
    }


def test_mid_policy_marks_at_the_mid(monkeypatch):
    monkeypatch.setenv("PAPER_MARK_POLICY", "mid")
    position = _position()
    ts = NOW.timestamp() - 2
    result = engine.evaluate_position(position, _redis(_live(ts)), now=NOW)
    assert result is not None and result.status == "OPEN"
    assert position.legs[0].current_premium == 84.5
    assert position.legs[0].current_source == "mid"


def test_stale_quotes_skip_the_cycle(monkeypatch):
    monkeypatch.setenv("PAPER_MARK_POLICY", "mid")
    position = _position()
    old_ts = NOW.timestamp() - 300
    assert engine.evaluate_position(position, _redis(_live(old_ts)), now=NOW) is None


def test_stop_uses_liquidation_debit_and_needs_two_cycles(monkeypatch):
    monkeypatch.setenv("PAPER_MARK_POLICY", "mid")
    position = _position()
    ts = NOW.timestamp() - 2
    live = _live(ts, pe_short=(400.0, 420.0), pe_long=(300.0, 320.0))

    first = engine.evaluate_position(position, _redis(live), now=NOW)
    assert first is not None and first.status == "OPEN"
    assert position.trigger_reason == "STOP_LOSS" and position.trigger_streak == 1

    second = engine.evaluate_position(position, _redis(live), now=NOW)
    assert second is not None and second.status == "CLOSED"
    assert second.exit_reason == "STOP_LOSS"


def _strict_redis(ticks, strike_gap_keys):
    redis = MagicMock()

    def hget(key, field=None):
        if key.startswith("data:sensibull:"):
            return json.dumps({"per_expiry_map": {"2026-07-21": {}}})
        if key.startswith("data:options_agg:"):
            if field == "expiry":
                return "2026-07-21"
            return "24500.0" if field == "atm_strike" else None
        return None

    redis.hget.side_effect = hget
    redis.hgetall.side_effect = lambda key: (
        _live_hash(ticks, strike_gap_keys)
        if key.startswith("data:options_live:")
        else {}
    )
    return redis


def _strict_ticks(now_ts, bid_ask=None, qty=100):
    bid_ask = bid_ask or {}
    base = {
        "24000.0_PE": (84.0, 85.0, 84.6, 18.4),
        "23900.0_PE": (62.0, 63.0, 62.1, 18.0),
        "25000.0_CE": (77.0, 78.0, 77.4, 17.5),
        "25100.0_CE": (55.0, 56.0, 55.3, 17.0),
    }
    ticks = {}
    for key, (bid, ask, ltp, iv) in base.items():
        bid, ask = bid_ask.get(key, (bid, ask))
        ticks[key] = {
            "ltp": ltp,
            "bid": bid,
            "ask": ask,
            "iv": iv,
            "bid_qty1": qty,
            "ask_qty1": qty,
            "recv_ts": now_ts,
        }
    return ticks


def _strict_signal():
    return EntrySignal(
        strategy="IRON_CONDOR",
        symbol="NIFTY",
        put_wall_strike=24000.0,
        call_wall_strike=25000.0,
    )


def test_strict_entry_gate_accepts_fresh_two_sided_depth(monkeypatch):
    monkeypatch.setenv("PAPER_ENTRY_QUOTE_GATE", "strict")
    ticks = _strict_ticks(time.time())
    chain = [f"{s}.0_CE" for s in range(23800, 25300, 50)]
    span = SpanCalculator(_nifty_instruments())
    with patch.object(span, "calculate_margin", return_value=68578.86):
        position = build_position(
            _strict_signal(),
            _strict_redis(ticks, chain),
            span,
            PaperAccount(capital=1_000_000.0),
            now=datetime(2026, 7, 19, 10, 0),
        )
    assert position is not None


def test_strict_entry_gate_rejection_reasons(monkeypatch):
    monkeypatch.setenv("PAPER_ENTRY_QUOTE_GATE", "strict")
    chain = [f"{s}.0_CE" for s in range(23800, 25300, 50)]
    span = SpanCalculator(_nifty_instruments())

    def run(ticks):
        reasons: list[str] = []
        with patch.object(span, "calculate_margin", return_value=68578.86):
            pos = build_position(
                _strict_signal(),
                _strict_redis(ticks, chain),
                span,
                PaperAccount(capital=1_000_000.0),
                now=datetime(2026, 7, 19, 10, 0),
                rejection_reason=reasons,
            )
        return pos, reasons

    stale = _strict_ticks(time.time() - 60)
    assert run(stale) == (None, ["stale_quote"])

    no_quote = _strict_ticks(time.time(), bid_ask={"24000.0_PE": (84.0, 0.0)})
    assert run(no_quote) == (None, ["no_quote"])

    wide = _strict_ticks(time.time(), bid_ask={"24000.0_PE": (70.0, 100.0)})
    assert run(wide) == (None, ["wide_spread"])

    thin = _strict_ticks(time.time(), qty=10)
    assert run(thin) == (None, ["insufficient_depth"])
