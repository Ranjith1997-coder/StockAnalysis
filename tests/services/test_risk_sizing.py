"""PR7: size by worst-case loss (R) and PINN shadow mode."""

from __future__ import annotations

import json
from datetime import datetime
from unittest.mock import MagicMock, patch

import pytest

from services.paper_trading import main as pt_main
from services.paper_trading.models import PaperAccount
from services.paper_trading.signal_router import EntrySignal
from services.paper_trading.span_calculator import SpanCalculator
from services.paper_trading.strategy_builder import (
    FilledLeg,
    build_position,
    compute_lots_by_risk,
    compute_max_loss_per_lot,
)
from tests.services.test_strategy_builder import _live_hash, _nifty_instruments


def _ic_legs():
    return [
        FilledLeg(24000.0, "PE", "SELL", 84.0),
        FilledLeg(23900.0, "PE", "BUY", 62.0),
        FilledLeg(25000.0, "CE", "SELL", 77.0),
        FilledLeg(25100.0, "CE", "BUY", 55.0),
    ]


def test_max_loss_per_lot_from_fills():
    # credit 44/unit, width 100, lot 65 -> (100 - 44) * 65
    assert compute_max_loss_per_lot(_ic_legs(), 65) == pytest.approx(3640.0)


def test_max_loss_is_none_when_a_short_side_is_unhedged():
    legs = [FilledLeg(25000.0, "CE", "SELL", 80.0)]
    assert compute_max_loss_per_lot(legs, 65) is None


def test_credit_above_width_is_not_a_positive_loss_budget():
    legs = [
        FilledLeg(24000.0, "PE", "SELL", 120.0),
        FilledLeg(23900.0, "PE", "BUY", 10.0),
    ]
    assert compute_max_loss_per_lot(legs, 65) < 0


def test_lots_by_risk_floor_and_over_risk_exception():
    lots, r_unit, flag = compute_lots_by_risk(1_000_000.0, 3_601.0, 0.01)
    assert (lots, r_unit, flag) == (2, pytest.approx(10_000.0), "")

    lots, r_unit, flag = compute_lots_by_risk(1_000_000.0, 12_000.0, 0.01)
    assert (lots, flag) == (1, "over_risk_unit")  # <= 1.25R

    lots, r_unit, flag = compute_lots_by_risk(1_000_000.0, 20_000.0, 0.01)
    assert (lots, flag) == (0, "risk_unit_exceeded")


def _sizing_redis(ticks, expiry="2026-07-21"):
    redis = MagicMock()

    def hget(key, field=None):
        if key.startswith("data:sensibull:"):
            return json.dumps({"per_expiry_map": {expiry: {}}})
        if key.startswith("data:options_agg:"):
            if field == "expiry":
                return expiry
            return "24500.0" if field == "atm_strike" else None
        return None

    redis.hget.side_effect = hget
    chain = [f"{s}.0_CE" for s in range(23800, 25300, 50)]
    redis.hgetall.side_effect = lambda key: (
        _live_hash(ticks, chain) if key.startswith("data:options_live:") else {}
    )
    return redis


def test_build_sizes_by_max_loss_in_r_mode(monkeypatch):
    monkeypatch.setenv("PAPER_RISK_MODE", "r")
    ticks = {
        "24000.0_PE": {"ltp": 84.6, "iv": 18.4},
        "23900.0_PE": {"ltp": 62.1, "iv": 18.0},
        "25000.0_CE": {"ltp": 77.4, "iv": 17.5},
        "25100.0_CE": {"ltp": 55.3, "iv": 17.0},
    }
    span = SpanCalculator(_nifty_instruments())
    signal = EntrySignal(
        strategy="IRON_CONDOR",
        symbol="NIFTY",
        put_wall_strike=24000.0,
        call_wall_strike=25000.0,
    )
    with patch.object(span, "calculate_margin", return_value=68578.86):
        position = build_position(
            signal,
            _sizing_redis(ticks),
            span,
            PaperAccount(capital=1_000_000.0),
            now=datetime(2026, 7, 19, 10, 0),
        )
    assert position is not None
    assert position.legs[0].lots == 2  # 1R = 10k / ~3.7k per lot
    assert position.risk_unit == pytest.approx(10_000.0)
    assert position.max_loss_per_lot > 3_000.0
    assert position.r_multiple == pytest.approx(
        position.max_loss_per_lot * position.legs[0].lots / position.risk_unit
    )
    assert position.risk_flag == ""


def test_pinn_mode_defaults_to_shadow(monkeypatch):
    monkeypatch.delenv("PAPER_PINN_MODE", raising=False)
    assert pt_main._pinn_mode() == "shadow"
    monkeypatch.setenv("PAPER_PINN_MODE", "enforce")
    assert pt_main._pinn_mode() == "enforce"
