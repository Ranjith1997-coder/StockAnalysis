from __future__ import annotations

from datetime import datetime
from zoneinfo import ZoneInfo


from lib.zerodha import ws_watchdog as wd
import services.data_gateway.main as dg
import services.volatility_engine.main as ve
import services.orchestrator.main as orch
from lib.market.session import SessionPhase, SessionSchedule

IST = ZoneInfo("Asia/Kolkata")


def _dt(hh, mm, day=21):
    return datetime(2026, 12, 21, hh, mm, tzinfo=IST)


def test_watchdog_legacy_vs_cas_session_windows(monkeypatch):
    cfg = wd.WatchdogConfig()
    monkeypatch.delenv("CAS_SESSION_ENABLED", raising=False)
    assert wd.session_state(_dt(15, 29), True, cfg).is_open is True
    assert wd.session_state(_dt(15, 30), True, cfg).reason == "after_close"

    monkeypatch.setenv("CAS_SESSION_ENABLED", "true")
    st = wd.session_state(_dt(15, 35), True, cfg)
    assert st.is_open is True and st.reason == "cas_window" and st.cas_window is True
    assert wd.session_state(_dt(15, 46), True, cfg).reason == "after_close"


def test_watchdog_cas_window_enforce_is_observe_only(monkeypatch):
    monkeypatch.setenv("CAS_SESSION_ENABLED", "true")
    policy = wd.WatchdogPolicy(wd.WatchdogConfig(mode="enforce"))

    def health(age1=200.0, now=_dt(15, 35)):
        return wd.WatchdogHealth(
            now_mono=1000.0, now_ist=now, is_trading_day=True,
            ws1=wd.SocketHealth("ws1", True, True, age1),
            ws2=wd.SocketHealth("ws2", True, True, 5.0, 120),
            processor_alive=True,
        )
    d = policy.evaluate(health())
    assert d.kind == "observe"
    assert d.sockets == ("ws1",)
    assert policy.state == "would_reconnect"
    # after actual close -> closed, and no reconnect was ever issued in CAS
    d2 = policy.evaluate(health(now=_dt(15, 46)))
    assert d2.state == "closed"


def test_watchdog_unknown_schedule_fails_closed(monkeypatch):
    monkeypatch.setattr(wd, "get_schedule", lambda *a, **k: SessionSchedule(
        trade_date="2026-12-21", phase=SessionPhase.UNKNOWN, is_trading_day=False,
        is_expiry_day=False, regime="UNKNOWN", cash_cas_end=None, fno_close=None,
        contract_close=None, index_close_publish_after=None,
        expected_chain_snapshots=748, source="test_unknown",
    ))
    cfg = wd.WatchdogConfig()
    st = wd.session_state(_dt(10, 0), True, cfg)
    assert st.is_open is False and st.reason == "unknown"


def test_volatility_engine_market_hours_legacy_cas(monkeypatch):
    monkeypatch.delenv("CAS_SESSION_ENABLED", raising=False)
    assert ve.is_market_hours(_dt(15, 29)) is True
    assert ve.is_market_hours(_dt(15, 31)) is False
    monkeypatch.setenv("CAS_SESSION_ENABLED", "true")
    assert ve.is_market_hours(_dt(15, 35)) is True
    assert ve.is_market_hours(_dt(15, 44)) is True
    assert ve.is_market_hours(_dt(15, 45)) is False


def test_data_gateway_fetch_action_legacy_cas(monkeypatch):
    monkeypatch.setattr(dg, "is_trading_day", lambda: True)
    monkeypatch.delenv("CAS_SESSION_ENABLED", raising=False)
    assert dg._determine_fetch_action_at(True, _dt(15, 29)) == ("fetch", "intraday")
    assert dg._determine_fetch_action_at(True, _dt(15, 31)) == ("idle", "")
    monkeypatch.setenv("CAS_SESSION_ENABLED", "true")
    assert dg._determine_fetch_action_at(True, _dt(15, 35)) == ("fetch", "intraday")
    assert dg._determine_fetch_action_at(True, _dt(15, 46)) == ("idle", "")
    assert dg._determine_fetch_action_at(True, datetime(2026, 12, 21, 19, 10, tzinfo=IST)) == ("fetch", "positional")


def test_orchestrator_session_helpers_legacy_cas_unknown(monkeypatch):
    monkeypatch.delenv("CAS_SESSION_ENABLED", raising=False)
    assert orch._intraday_session_active(_dt(15, 29)) is True
    assert orch._intraday_session_active(_dt(15, 31)) is False
    monkeypatch.setenv("CAS_SESSION_ENABLED", "true")
    assert orch._intraday_session_active(_dt(15, 35)) is True
    assert orch._intraday_session_active(_dt(15, 46)) is False
    monkeypatch.setattr(orch, "get_schedule", lambda *a, **k: SessionSchedule(
        trade_date="2026-12-21", phase=SessionPhase.UNKNOWN, is_trading_day=False,
        is_expiry_day=False, regime="UNKNOWN", cash_cas_end=None, fno_close=None,
        contract_close=None, index_close_publish_after=None,
        expected_chain_snapshots=748, source="test_unknown",
    ))
    assert orch._intraday_session_active(_dt(10, 0)) is False
    assert orch._pre_or_intraday_window(_dt(10, 0)) is False


def test_notification_session_phase_and_hours(monkeypatch):
    from lib.notification.commands import system as syscmd
    now = _dt(15, 40)
    monkeypatch.setattr(syscmd, "_now_ist", lambda: now)
    monkeypatch.setenv("CAS_SESSION_ENABLED", "true")
    assert syscmd._is_market_hours() is True
    assert syscmd._session_phase_label() == "FNO_EXTENDED"
    monkeypatch.setattr(syscmd, "_now_ist", lambda: _dt(15, 35))
    assert syscmd._session_phase_label() == "CAS_ENTRY"
    monkeypatch.delenv("CAS_SESSION_ENABLED", raising=False)
    monkeypatch.setattr(syscmd, "_now_ist", lambda: _dt(15, 31))
    assert syscmd._is_market_hours() is False
