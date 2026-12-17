"""Smoke: websocket subscriptions must stay under Kite's 500-instrument cap."""
from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "smoke_check.py"
SPEC = importlib.util.spec_from_file_location("smoke_check_ws_subs", SCRIPT)
smoke = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = smoke
SPEC.loader.exec_module(smoke)


def _install(monkeypatch, values):
    monkeypatch.setattr(smoke, "redis_cli", lambda *args: str(values.get(args[-1], "")))


def test_both_sockets_under_limit_pass(monkeypatch):
    _install(monkeypatch, {"ws1_subs": 426, "ws2_subs": 428})
    checks = {c.name: c for c in smoke.check_ws2_subs()}
    assert checks["ws1_subs"].ok and checks["ws2_subs"].ok


def test_ws1_overflow_fails(monkeypatch):
    _install(monkeypatch, {"ws1_subs": 630, "ws2_subs": 428})
    checks = {c.name: c for c in smoke.check_ws2_subs()}
    assert not checks["ws1_subs"].ok
    assert "630" in checks["ws1_subs"].detail
    assert checks["ws2_subs"].ok


def test_missing_ws1_field_is_ignored(monkeypatch):
    _install(monkeypatch, {"ws2_subs": 100})
    checks = {c.name: c for c in smoke.check_ws2_subs()}
    assert "ws1_subs" not in checks and checks["ws2_subs"].ok
