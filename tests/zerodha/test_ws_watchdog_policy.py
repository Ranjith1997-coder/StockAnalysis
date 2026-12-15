from __future__ import annotations

from datetime import datetime

from lib.zerodha.ws_watchdog import (
    IST,
    SessionState,
    SocketHealth,
    WatchdogConfig,
    WatchdogHealth,
    WatchdogPolicy,
    session_state,
)

NOW = datetime(2026, 12, 15, 10, 0, tzinfo=IST)


def health(
    *,
    age1: float | None = 5.0,
    age2: float | None = 5.0,
    connected1: bool = True,
    connected2: bool = True,
    expected2: bool = True,
    subs2: int = 120,
    processor_alive: bool = True,
    processor_dead_s: float | None = None,
    now_mono: float = 1000.0,
    now_ist: datetime = NOW,
    trading: bool = True,
    refresh: bool = False,
    refresh_finished: float | None = None,
) -> WatchdogHealth:
    return WatchdogHealth(
        now_mono=now_mono,
        now_ist=now_ist,
        is_trading_day=trading,
        ws1=SocketHealth("ws1", True, connected1, age1),
        ws2=SocketHealth("ws2", expected2, connected2, age2, subs2),
        processor_alive=processor_alive,
        processor_dead_s=processor_dead_s,
        refresh_in_progress=refresh,
        refresh_finished_mono=refresh_finished,
    )


def policy(mode: str = "enforce") -> WatchdogPolicy:
    return WatchdogPolicy(WatchdogConfig(mode=mode))


def test_disabled_does_nothing():
    p = WatchdogPolicy(WatchdogConfig(enabled=False, mode="enforce"))
    decision = p.evaluate(health(age1=500))
    assert decision.kind == "none"
    assert decision.state == "disabled"


def test_session_windows():
    config = WatchdogConfig()
    assert session_state(NOW.replace(hour=8), True, config).reason == "pre_open"
    assert (
        session_state(NOW.replace(hour=15, minute=30), True, config).reason
        == "after_close"
    )
    assert session_state(NOW, False, config).reason == "holiday"
    opening = session_state(
        NOW.replace(hour=9, minute=16, second=30),
        True,
        config,
    )
    assert opening == SessionState(False, "opening_grace")
    assert session_state(NOW, True, config).is_open


def test_closed_market_is_noop():
    p = policy()
    decision = p.evaluate(health(age1=500, now_ist=NOW.replace(hour=8)))
    assert decision.kind == "none"
    assert decision.state == "closed"


def test_fresh_ticks_are_normal():
    decision = policy().evaluate(health())
    assert decision.kind == "none"
    assert decision.state == "normal"


def test_ws1_stall_reconnects_only_ws1():
    p = policy()
    decision = p.evaluate(health(age1=120))
    assert decision.kind == "reconnect_ws1"
    assert decision.sockets == ("ws1",)
    assert decision.state == "reconnecting"


def test_ws2_stall_reconnects_only_ws2():
    decision = policy().evaluate(health(age2=200))
    assert decision.kind == "reconnect_ws2"
    assert decision.sockets == ("ws2",)


def test_ws2_without_subscriptions_is_not_expected():
    decision = policy().evaluate(health(age2=999, subs2=0))
    assert decision.kind == "none"


def test_both_stale_reconnects_both_once():
    decision = policy().evaluate(health(age1=120, age2=200))
    assert decision.kind == "reconnect_both"
    assert set(decision.sockets) == {"ws1", "ws2"}


def test_warn_emitted_once_before_stall():
    p = policy()
    first = p.evaluate(health(age1=70))
    assert first.kind == "warn"
    assert first.state == "suspect"
    second = p.evaluate(health(age1=75))
    assert second.kind == "none"
    stalled = p.evaluate(health(age1=95))
    assert stalled.kind == "reconnect_ws1"


def test_backoff_then_degraded_then_cooldown():
    p = policy()
    assert p.evaluate(health(age1=120, now_mono=1000)).kind == "reconnect_ws1"
    assert p.evaluate(health(age1=120, now_mono=1029)).kind == "none"
    assert p.evaluate(health(age1=120, now_mono=1030)).kind == "reconnect_ws1"
    assert p.evaluate(health(age1=120, now_mono=1089)).kind == "none"
    assert p.evaluate(health(age1=120, now_mono=1090)).kind == "reconnect_ws1"
    degraded = p.evaluate(health(age1=120, now_mono=1150))
    assert degraded.kind == "degraded"
    assert p.evaluate(health(age1=120, now_mono=1200)).kind == "none"
    again = p.evaluate(health(age1=120, now_mono=1800))
    assert again.kind == "reconnect_ws1"


def test_observe_mode_does_not_record_attempts():
    p = policy(mode="observe")
    first = p.evaluate(health(age2=200))
    assert first.kind == "observe"
    assert first.state == "would_reconnect"
    second = p.evaluate(health(age2=210))
    assert second.kind == "none"
    recovered = p.evaluate(health())
    assert recovered.kind == "recovered"


def test_refresh_grace_blocks_reconnect():
    p = policy()
    assert p.evaluate(health(age1=200, refresh=True)).kind == "none"
    assert (
        p.evaluate(health(age1=200, refresh_finished=950, now_mono=1000)).kind == "none"
    )
    action = p.evaluate(health(age1=200, refresh_finished=800, now_mono=1000))
    assert action.kind == "reconnect_ws1"


def test_processor_dead_restarts_once_per_window():
    p = policy()
    first = p.evaluate(health(processor_alive=False, processor_dead_s=40))
    assert first.kind == "restart_processor"
    second = p.evaluate(
        health(
            processor_alive=False,
            processor_dead_s=50,
            now_mono=1100,
        )
    )
    assert second.kind == "none"


def test_recovery_is_reported_once():
    p = policy()
    p.evaluate(health(age1=120))
    recovered = p.evaluate(health())
    assert recovered.kind == "recovered"
    assert p.evaluate(health()).kind == "none"


def test_closed_session_resets_state():
    p = policy()
    p.evaluate(health(age1=120))
    p.evaluate(health(age1=120, now_ist=NOW.replace(hour=16)))
    p.evaluate(health())
    assert p.state == "normal"


def test_connected_flag_false_is_left_to_native_reconnect():
    decision = policy().evaluate(health(age1=999, connected1=False))
    assert decision.kind == "none"


def test_missing_tick_age_does_not_trigger():
    decision = policy().evaluate(health(age1=None, age2=None))
    assert decision.kind == "none"
