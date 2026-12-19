from __future__ import annotations

from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

from lib.fno import conventions
from tools.options_backtest import data_quality
from services.ui import read_models as rm
from services.ui.settings import Settings
from tests.services.ui_fakes import FakeRedis

IST = ZoneInfo("Asia/Kolkata")


@pytest.fixture(autouse=True)
def _trading(monkeypatch):
    monkeypatch.setattr(rm, "_trading_day_cached", lambda iso: True)


def _dt(hh, mm, day=21):
    return datetime(2026, 12, day, hh, mm, tzinfo=IST)


def test_legacy_phase_strings_preserved(monkeypatch):
    monkeypatch.delenv("CAS_SESSION_ENABLED", raising=False)
    assert rm.session_state(_dt(9, 0))["phase"] == "pre_open"
    assert rm.session_state(_dt(10, 0))["phase"] == "open"
    assert rm.session_state(_dt(15, 30))["phase"] == "open"
    post = rm.session_state(_dt(15, 31))
    assert post["phase"] == "post_close"
    assert post["session_phase"] == "POST_CLOSE"
    assert post["cas_window"] is False
    hol = rm.session_state(_dt(10, 0), trading_day=False)
    assert hol["phase"] == "closed" and hol["session_phase"] == "CLOSED"


def test_cas_session_state_additive_fields(monkeypatch):
    monkeypatch.setenv("CAS_SESSION_ENABLED", "true")
    cases = {
        (15, 29): ("open", "OPEN", False),
        (15, 30): ("open", "CAS_REFERENCE", True),
        (15, 35): ("open", "CAS_ENTRY", True),
        (15, 40): ("open", "FNO_EXTENDED", True),
        (15, 44): ("open", "FNO_EXTENDED", True),
        (15, 45): ("post_close", "POST_CLOSE", False),
    }
    for (hh, mm), (legacy, sp, cw) in cases.items():
        st = rm.session_state(_dt(hh, mm))
        assert st["phase"] == legacy, (hh, mm)
        assert st["session_phase"] == sp, (hh, mm)
        assert st["cas_window"] is cw, (hh, mm)


def test_sa_live_idle_during_cas(monkeypatch):
    monkeypatch.setenv("CAS_SESSION_ENABLED", "true")
    r = FakeRedis()
    r.hset("data:tick:BANKNIFTY", mapping={"last_price": "58200", "open": "58000"})
    r.hset("data:options_agg:BANKNIFTY", mapping={"expiry": "2026-12-24", "atm_strike": "58200"})
    st = rm.get_sa_live(r, Settings(data_dir=Path("/tmp/x"), static_dir=Path("/tmp/y"),
                                    password_hash="x", session_secret="y"), now=_dt(15, 35))
    assert st["status"] == "IDLE"


def test_cockpit_exposes_session_phase(monkeypatch):
    monkeypatch.setenv("CAS_SESSION_ENABLED", "true")
    monkeypatch.setattr(rm, "_yf_live_quotes", lambda settings: None)
    settings = Settings(data_dir=Path("/tmp/cas-ui-none"), static_dir=Path("/tmp/y"),
                        password_hash="x", session_secret="y")
    out = rm.get_cockpit(FakeRedis(), settings, now=_dt(15, 40))
    assert out["phase"] == "open"
    assert out["session_phase"] == "FNO_EXTENDED"
    assert out["cas_window"] is True


def test_historical_baseline_contracts_unchanged(monkeypatch):
    assert data_quality.EXPECTED_SNAPSHOTS_PER_SYMBOL == 748
    assert conventions.MARKET_CLOSE.hour == 15 and conventions.MARKET_CLOSE.minute == 30
    # pre-CAS date stays legacy even when CAS flag is on
    monkeypatch.setenv("CAS_SESSION_ENABLED", "true")
    s = rm.session_state(_dt(15, 35, day=4))
    assert s["phase"] == "post_close" and s["session_phase"] == "POST_CLOSE"


def test_ops_completeness_uses_cas_and_expected_chain_snapshots(tmp_path, monkeypatch):
    monkeypatch.delenv("BACKUP_TARGET", raising=False)
    settings = Settings(data_dir=tmp_path / "data", static_dir=tmp_path / "static",
                        password_hash="x", session_secret="y")
    today = datetime.now(IST).date().isoformat()
    folder = settings.data_dir / "options_history" / "eod" / today
    folder.mkdir(parents=True)
    (folder / "manifest.json").write_text(__import__("json").dumps({
        "files": 10, "rows": {}, "snapshots_taken": 748, "expected_snapshots_base": 748,
        "expected_snapshots_ext": 30, "expected_chain_snapshots": 778,
        "cas_snapshots_taken": 30, "cas_ticks_observed": 90,
    }))
    monkeypatch.setattr(rm, "get_ops_state", lambda s, now=None: {
        "capture": {"present": True, "snapshots_taken": 748, "cas_snapshots_taken": 30,
                    "expected_chain_snapshots": 778, "expected_snapshots": 778},
        "archive": {}, "shadow": {}, "timers": {"items": [], "error": None},
    })
    monkeypatch.setattr(rm, "_host_health", lambda s: {})
    monkeypatch.setattr(rm, "_services", lambda r, n: [])
    out = rm.get_ops_health(FakeRedis(), settings, now=datetime.now(IST))
    assert out["capture_today"]["completeness_pct"] == 100.0
    assert out["capture_today"]["snapshots_taken"] == 748.0
    assert out["capture_today"]["cas_snapshots_taken"] == 30.0
