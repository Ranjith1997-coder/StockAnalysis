from __future__ import annotations

import importlib.util
import sys
from datetime import datetime, timezone
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "smoke_check.py"
SPEC = importlib.util.spec_from_file_location("smoke_check_ws", SCRIPT)
smoke = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = smoke
SPEC.loader.exec_module(smoke)


def _install(monkeypatch, values, now=None):
    monkeypatch.setattr(
        smoke,
        "_now_ist",
        lambda: now or datetime(2026, 12, 15, 10, 0, tzinfo=timezone.utc),
    )
    monkeypatch.setattr(smoke, "in_market_hours", lambda _now: True)

    def fake_redis(*args):
        return str(values.get(args[-1], ""))

    monkeypatch.setattr(smoke, "redis_cli", fake_redis)


def test_fresh_sockets_pass(monkeypatch):
    now = 1_792_000_000.0
    _install(
        monkeypatch,
        {
            "ws1_last_tick": now - 5,
            "ws2_last_tick": now - 6,
            "ws2_subs": 380,
            "ws_watchdog_state": "normal",
            "tick_processor_alive": "True",
        },
        now=datetime.fromtimestamp(now, timezone.utc),
    )
    checks = {check.name: check for check in smoke.check_ws_ticks()}
    assert checks["ws_ticks:ws1"].ok
    assert checks["ws_ticks:ws2"].ok
    assert checks["ws_watchdog:state"].ok
    assert checks["ws_watchdog:processor"].ok


def test_stale_ws1_fails(monkeypatch):
    now = 1_792_000_000.0
    _install(
        monkeypatch,
        {
            "ws1_last_tick": now - 200,
            "ws2_last_tick": now - 3,
            "ws2_subs": 380,
            "ws_watchdog_state": "reconnecting",
            "tick_processor_alive": "True",
        },
        now=datetime.fromtimestamp(now, timezone.utc),
    )
    checks = {check.name: check for check in smoke.check_ws_ticks()}
    assert not checks["ws_ticks:ws1"].ok
    assert checks["ws_ticks:ws2"].ok


def test_degraded_state_fails(monkeypatch):
    now = 1_792_000_000.0
    _install(
        monkeypatch,
        {
            "ws1_last_tick": now - 5,
            "ws2_last_tick": now - 5,
            "ws2_subs": 380,
            "ws_watchdog_state": "degraded",
            "tick_processor_alive": "True",
        },
        now=datetime.fromtimestamp(now, timezone.utc),
    )
    checks = {check.name: check for check in smoke.check_ws_ticks()}
    assert not checks["ws_watchdog:state"].ok


def test_outside_hours_is_skipped(monkeypatch):
    _install(monkeypatch, {"ws1_last_tick": 0})
    monkeypatch.setattr(smoke, "in_market_hours", lambda _now: False)
    checks = smoke.check_ws_ticks()
    assert len(checks) == 1 and checks[0].ok and "skipped" in checks[0].detail
