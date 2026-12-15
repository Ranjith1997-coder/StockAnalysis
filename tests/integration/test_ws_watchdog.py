from __future__ import annotations

from datetime import datetime

from lib.zerodha.ws_watchdog import IST, WatchdogConfig
from services.market_data.ws_watchdog import SocketWatchdog

NOW = datetime(2026, 12, 15, 10, 0, tzinfo=IST)


class FakeManager:
    def __init__(self):
        self.health = {
            "ws1": {
                "connected": True,
                "expected": True,
                "age_s": 5.0,
                "subs": 0,
                "reconnecting": False,
                "last_tick": 1.0,
            },
            "ws2": {
                "connected": True,
                "expected": True,
                "age_s": 5.0,
                "subs": 120,
                "reconnecting": False,
                "last_tick": 1.0,
            },
            "processor_alive": True,
            "queue_depth": 0,
            "refresh_finished_mono": None,
        }
        self.calls: list[tuple[str, str]] = []
        self.result = True

    def socket_health(self):
        return self.health

    def force_reconnect_ws1(self, reason):
        self.calls.append(("ws1", reason))
        return self.result

    def force_reconnect_ws2(self, reason):
        self.calls.append(("ws2", reason))
        return self.result

    def force_reconnect_both(self, reason):
        self.calls.append(("both", reason))
        return self.result

    def restart_tick_processor(self):
        self.calls.append(("processor", ""))
        return self.result


class FakeRedis:
    def __init__(self):
        self.fields: dict[str, str] = {}
        self.keys: list[str] = []

    def hset(self, key, mapping=None, **kwargs):
        self.keys.append(key)
        self.fields.update(mapping or {})


def make_watchdog(manager, redis, clock, *, mode="enforce", notifier=None):
    return SocketWatchdog(
        manager,
        redis,
        config=WatchdogConfig(mode=mode, check_interval_s=0.01),
        notifier=notifier or (lambda text: None),
        now_fn=lambda: NOW,
        mono_fn=lambda: clock[0],
        is_trading_day_fn=lambda day: True,
    )


def test_stale_ws1_reconnects_and_mirrors_state():
    manager, redis, clock = FakeManager(), FakeRedis(), [1000.0]
    notices: list[str] = []
    watchdog = make_watchdog(manager, redis, clock, notifier=notices.append)
    manager.health["ws1"]["age_s"] = 120.0

    decision = watchdog.tick_once()

    assert decision.kind == "reconnect_ws1"
    assert manager.calls == [("ws1", "ws1_stall")]
    assert redis.fields["ws_watchdog_state"] == "reconnecting"
    assert len(notices) == 1


def test_backoff_prevents_immediate_second_reconnect():
    manager, redis, clock = FakeManager(), FakeRedis(), [1000.0]
    watchdog = make_watchdog(manager, redis, clock)
    manager.health["ws2"]["age_s"] = 200.0

    assert watchdog.tick_once().kind == "reconnect_ws2"
    clock[0] += 1
    assert watchdog.tick_once().kind == "none"
    assert len(manager.calls) == 1


def test_recovery_emits_one_notice_and_returns_to_normal():
    manager, redis, clock = FakeManager(), FakeRedis(), [1000.0]
    notices: list[str] = []
    watchdog = make_watchdog(manager, redis, clock, notifier=notices.append)
    manager.health["ws1"]["age_s"] = 120.0
    watchdog.tick_once()

    manager.health["ws1"]["age_s"] = 2.0
    clock[0] += 200
    recovered = watchdog.tick_once()
    assert recovered.kind == "recovered"
    assert redis.fields["ws_watchdog_state"] == "normal"
    assert any("recovered" in text.lower() for text in notices)

    assert watchdog.tick_once().kind == "none"


def test_observe_mode_does_not_reconnect():
    manager, redis, clock = FakeManager(), FakeRedis(), [1000.0]
    notices: list[str] = []
    watchdog = make_watchdog(
        manager, redis, clock, mode="observe", notifier=notices.append
    )
    manager.health["ws1"]["age_s"] = 120.0

    decision = watchdog.tick_once()
    assert decision.kind == "observe"
    assert manager.calls == []
    assert notices == []
    assert redis.fields["ws_watchdog_state"] == "would_reconnect"


def test_refresh_in_progress_blocks_action():
    manager, redis, clock = FakeManager(), FakeRedis(), [1000.0]
    watchdog = make_watchdog(manager, redis, clock)
    manager.health["ws1"]["age_s"] = 120.0
    manager.health["refresh_in_progress"] = True

    assert watchdog.tick_once().kind == "none"
    assert manager.calls == []


def test_dead_processor_is_restarted():
    manager, redis, clock = FakeManager(), FakeRedis(), [1000.0]
    watchdog = make_watchdog(manager, redis, clock)
    manager.health["processor_alive"] = False
    clock[0] += 31
    watchdog._processor_dead_since = 1000.0

    decision = watchdog.tick_once()
    assert decision.kind == "restart_processor"
    assert manager.calls == [("processor", "")]
