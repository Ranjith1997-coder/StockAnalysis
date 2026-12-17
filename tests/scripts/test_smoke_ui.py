"""Smoke: UI /healthz check."""
from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "smoke_check.py"
SPEC = importlib.util.spec_from_file_location("smoke_check_ui", SCRIPT)
smoke = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = smoke
SPEC.loader.exec_module(smoke)


def test_healthy_ui_passes(monkeypatch):
    seen = {}

    def fake_ssh(cmd, timeout=15):
        seen["cmd"] = cmd
        return (0, '{"status": "ok", "service": "ui"}')

    monkeypatch.setattr(smoke, "ssh", fake_ssh)
    checks = smoke.check_ui()
    assert len(checks) == 1 and checks[0].ok and checks[0].name == "ui:healthz"
    assert "127.0.0.1:8787/healthz" in seen["cmd"] and ":8787/healthz" in seen["cmd"]


def test_unreachable_ui_fails(monkeypatch):
    monkeypatch.setattr(smoke, "ssh", lambda cmd, timeout=15: (7, "curl: (7) Failed to connect"))
    checks = smoke.check_ui()
    assert checks[0].ok is False


def test_unexpected_body_fails(monkeypatch):
    monkeypatch.setattr(smoke, "ssh", lambda cmd, timeout=15: (0, "<html>login</html>"))
    assert smoke.check_ui()[0].ok is False
