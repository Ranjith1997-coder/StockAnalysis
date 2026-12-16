"""INT-5: official closing value, source flags and exercise STT."""

from __future__ import annotations

import json
from datetime import datetime
from unittest.mock import MagicMock

import pytest

from lib.market.closes import ClosingIndexProvider
from services.paper_trading import engine
from services.paper_trading.models import OptionLeg, PaperPosition

OFFICIAL = datetime(2026, 12, 16, 15, 50)
AFTER_FALLBACK = datetime(2026, 12, 16, 16, 45)


class _Provider:
    def __init__(self, value):
        self.value = value

    def get(self, symbol, date_str):
        return self.value


def _position(expiry="2026-12-16"):
    legs = [
        OptionLeg(24000.0, "PE", "SELL", 1, 15.0, 15.0),
        OptionLeg(23900.0, "PE", "BUY", 1, 10.0, 10.0),
        OptionLeg(25000.0, "CE", "SELL", 1, 20.0, 20.0),
        OptionLeg(25100.0, "CE", "BUY", 1, 5.0, 5.0),
    ]
    return PaperPosition(
        position_id="p1",
        symbol="NIFTY",
        strategy="IRON_CONDOR",
        mode="intraday",
        direction="NEUTRAL",
        legs=legs,
        expiry=expiry,
        scrip="NIFTY16DEC",
        lot_size=75,
        entry_timestamp=0.0,
        entry_credit=1500.0,
        margin_blocked=40000.0,
    )


def _redis(last_price="23950"):
    redis = MagicMock()
    redis.hgetall.side_effect = lambda key: (
        {"last_price": last_price} if key.startswith("data:tick:") else {}
    )
    return redis


def test_provider_caches_and_persists(tmp_path):
    calls = []

    def fetch(symbol):
        calls.append(symbol)
        return 24100.0, {"row": {"last": 24100.0}}

    provider = ClosingIndexProvider(root=tmp_path, fetch=fetch, ttl_s=999)
    assert provider.get("NIFTY", "2026-12-15") == 24100.0
    assert provider.get("NIFTY", "2026-12-15") == 24100.0
    assert calls == ["NIFTY"]
    saved = json.loads((tmp_path / "2026-12-15" / "NIFTY.json").read_text())
    assert saved["value"] == 24100.0 and saved["source"] == "OFFICIAL_CLOSE"


def test_settles_at_official_close_with_exercise_stt(monkeypatch):
    monkeypatch.setenv("PAPER_SETTLEMENT_MODE", "official")
    monkeypatch.setattr(engine, "_CLOSE_PROVIDER", _Provider(23800.0))
    position = _position()
    closed = engine.evaluate_position(position, _redis(), now=OFFICIAL)
    assert closed is not None and closed.status == "CLOSED"
    assert closed.exit_reason == "EXPIRY_SETTLEMENT"
    assert closed.settlement_source == "OFFICIAL_CLOSE"
    assert closed.settlement_value == 23800.0
    # only the ITM long (23900 PE, intrinsic 100) pays 0.125% exercise STT
    assert closed.settlement_charges == pytest.approx(100.0 * 75 * 0.00125)
    # debit to close = (200 - 100) * 75; entry credit 1500; minus STT
    assert closed.pnl == pytest.approx(1500.0 - 100.0 * 75 - 100.0 * 75 * 0.00125)


def test_waits_for_close_before_fallback_then_uses_last_tick(monkeypatch):
    monkeypatch.setenv("PAPER_SETTLEMENT_MODE", "official")
    monkeypatch.setattr(engine, "_CLOSE_PROVIDER", _Provider(None))
    assert engine.evaluate_position(_position(), _redis(), now=OFFICIAL) is None

    closed = engine.evaluate_position(_position(), _redis(), now=AFTER_FALLBACK)
    assert closed is not None and closed.settlement_source == "LAST_TICK"
    assert closed.settlement_value == 23950.0
