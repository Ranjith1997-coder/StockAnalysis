"""Smoke: live chain expiry must not be stale and the keyed hash must exist."""
from __future__ import annotations

import importlib.util
import sys
from datetime import datetime, timezone
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "smoke_check.py"
SPEC = importlib.util.spec_from_file_location("smoke_check_chain", SCRIPT)
smoke = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = smoke
SPEC.loader.exec_module(smoke)

NOW = datetime(2026, 12, 16, 10, 0, tzinfo=timezone.utc)  # 15:30 IST, in session


def _install(monkeypatch, expiries, hlen=700, market=True):
    monkeypatch.setattr(smoke, "_now_ist", lambda: NOW)
    monkeypatch.setattr(smoke, "in_market_hours", lambda _now: market)

    def fake_redis(*args):
        if args[0] == "HGET" and args[-1] == "expiry":
            symbol = args[1].rsplit(":", 1)[-1]
            return str(expiries.get(symbol, ""))
        if args[0] == "HLEN":
            return str(hlen)
        return ""

    monkeypatch.setattr(smoke, "redis_cli", fake_redis)


def test_live_expiries_and_keyed_hashes_pass(monkeypatch):
    _install(monkeypatch, {"NIFTY": "2026-12-22", "BANKNIFTY": "2026-12-29",
                           "SENSEX": "2026-12-22"})
    checks = {c.name: c for c in smoke.check_chain_expiry()}
    assert checks["chain_expiry:NIFTY"].ok
    assert checks["options_keyed:NIFTY"].ok
    assert checks["options_keyed:SENSEX"].ok
    assert all(c.ok for c in checks.values())


def test_expired_chain_fails(monkeypatch):
    _install(monkeypatch, {"NIFTY": "2026-12-16", "BANKNIFTY": "2026-12-29",
                           "SENSEX": "2026-12-22"})
    checks = {c.name: c for c in smoke.check_chain_expiry()}
    assert checks["chain_expiry:NIFTY"].ok  # expiry today is still live
    _install(monkeypatch, {"NIFTY": "2026-12-15", "BANKNIFTY": "2026-12-15",
                           "SENSEX": "2026-12-15"})
    checks = {c.name: c for c in smoke.check_chain_expiry()}
    assert not checks["chain_expiry:NIFTY"].ok
    assert "STALE" in checks["chain_expiry:NIFTY"].detail
    assert "options_keyed:NIFTY" not in checks


def test_missing_expiry_fails(monkeypatch):
    _install(monkeypatch, {"NIFTY": "", "BANKNIFTY": "2026-12-29",
                           "SENSEX": "2026-12-22"})
    checks = {c.name: c for c in smoke.check_chain_expiry()}
    assert not checks["chain_expiry:NIFTY"].ok


def test_empty_keyed_hash_fails(monkeypatch):
    _install(monkeypatch, {"NIFTY": "2026-12-22", "BANKNIFTY": "2026-12-29",
                           "SENSEX": "2026-12-22"}, hlen=0)
    checks = {c.name: c for c in smoke.check_chain_expiry()}
    assert not checks["options_keyed:NIFTY"].ok


def test_outside_hours_is_skipped(monkeypatch):
    _install(monkeypatch, {}, market=False)
    checks = smoke.check_chain_expiry()
    assert len(checks) == 1 and checks[0].ok and "skipped" in checks[0].detail
