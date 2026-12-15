"""Watchdog thread for the Zerodha market-data WebSockets.

Pure policy lives in lib/zerodha/ws_watchdog.py. This module supplies the live
health snapshot, executes decisions against ZerodhaTickerManager, and mirrors
state to Redis. No login or token minting happens here.
"""

from __future__ import annotations

import threading
import time
from datetime import datetime

from common.market_calendar import is_trading_day
from lib.logging_util import get_logger
from lib.notification.Notification import TELEGRAM_NOTIFICATIONS
from lib.zerodha.ws_watchdog import (
    IST,
    Decision,
    SocketHealth,
    WatchdogConfig,
    WatchdogHealth,
    WatchdogPolicy,
)

logger = get_logger("market-data.watchdog")


class SocketWatchdog(threading.Thread):
    def __init__(
        self,
        manager,
        redis,
        *,
        config: WatchdogConfig | None = None,
        notifier=None,
        now_fn=None,
        mono_fn=None,
        is_trading_day_fn=None,
    ):
        super().__init__(name="ws-watchdog", daemon=True)
        self.manager = manager
        self.redis = redis
        self.config = config or WatchdogConfig.from_env()
        self.policy = WatchdogPolicy(self.config)
        self._notifier = notifier or TELEGRAM_NOTIFICATIONS.send_notification
        self._now_fn = now_fn or (lambda: datetime.now(IST))
        self._mono_fn = mono_fn or time.monotonic
        self._is_trading_day_fn = is_trading_day_fn or is_trading_day
        self._stop_event = threading.Event()
        self._processor_dead_since: float | None = None
        self._day_cache: tuple[object, bool] | None = None
        self._last_state = "normal"

    def stop(self, timeout: float = 5.0) -> None:
        self._stop_event.set()
        if self.is_alive() and threading.current_thread() is not self:
            self.join(timeout=timeout)

    def run(self) -> None:
        logger.info(
            "[ws-watchdog] started mode=%s enabled=%s interval=%.0fs",
            self.config.mode,
            self.config.enabled,
            self.config.check_interval_s,
        )
        while not self._stop_event.wait(self.config.check_interval_s):
            try:
                self.tick_once()
            except Exception:
                logger.exception("[ws-watchdog] check failed")

    def tick_once(self) -> Decision | None:
        health = self._snapshot()
        decision = self.policy.evaluate(health)
        self._dispatch(decision, health)
        return decision

    def _trading_day(self, day) -> bool:
        if self._day_cache and self._day_cache[0] == day:
            return self._day_cache[1]
        try:
            result = bool(self._is_trading_day_fn(day))
        except Exception as exc:
            logger.warning("[ws-watchdog] trading-day lookup failed: %s", exc)
            result = True
        self._day_cache = (day, result)
        return result

    def _snapshot(self) -> WatchdogHealth:
        raw = self.manager.socket_health()
        now_mono = self._mono_fn()
        if raw.get("processor_alive"):
            self._processor_dead_since = None
            processor_dead_s = None
        else:
            if self._processor_dead_since is None:
                self._processor_dead_since = now_mono
            processor_dead_s = now_mono - self._processor_dead_since

        def socket(name: str) -> SocketHealth:
            data = raw.get(name, {})
            return SocketHealth(
                name=name,
                expected=bool(data.get("expected", name == "ws1")),
                connected=bool(data.get("connected", False)),
                age_s=data.get("age_s"),
                subs=int(data.get("subs", 0) or 0),
                reconnecting=bool(data.get("reconnecting", False)),
            )

        now_ist = self._now_fn()
        return WatchdogHealth(
            now_mono=now_mono,
            now_ist=now_ist,
            is_trading_day=self._trading_day(now_ist.date()),
            ws1=socket("ws1"),
            ws2=socket("ws2"),
            processor_alive=bool(raw.get("processor_alive", False)),
            processor_dead_s=processor_dead_s,
            queue_depth=int(raw.get("queue_depth", 0) or 0),
            refresh_in_progress=bool(raw.get("refresh_in_progress", False)),
            refresh_finished_mono=raw.get("refresh_finished_mono"),
        )

    def _dispatch(self, decision: Decision, health: WatchdogHealth) -> None:
        if decision.state != self._last_state:
            self._mirror(decision.state, decision.reason)
            self._last_state = decision.state

        if decision.kind == "none":
            return

        if decision.kind == "warn":
            logger.warning(
                "[ws-watchdog] slow socket state=%s reason=%s sockets=%s",
                decision.state,
                decision.reason,
                decision.sockets,
            )
            return

        if decision.kind == "observe":
            logger.warning(
                "[ws-watchdog] would reconnect reason=%s sockets=%s state=observe",
                decision.reason,
                decision.sockets,
            )
            return

        if decision.kind == "restart_processor":
            logger.warning("[ws-watchdog] tick processor dead — restarting")
            ok = False
            try:
                ok = bool(self.manager.restart_tick_processor())
            except Exception as exc:
                logger.error("[ws-watchdog] processor restart failed: %s", exc)
            self._mirror(
                "reconnecting" if ok else "degraded",
                f"processor_restart:{'ok' if ok else 'failed'}",
            )
            return

        if decision.kind in ("reconnect_ws1", "reconnect_ws2", "reconnect_both"):
            age = self._socket_age(decision.sockets, health)
            self._notify(
                f"WS stall: {', '.join(decision.sockets)} no ticks for {age:.0f}s. "
                f"Reconnecting ({decision.reason})."
            )
            logger.warning(
                "[ws-watchdog] action=%s sockets=%s reason=%s age_s=%.0f",
                decision.kind,
                decision.sockets,
                decision.reason,
                age,
            )
            ok = False
            try:
                if decision.kind == "reconnect_ws1":
                    ok = bool(self.manager.force_reconnect_ws1(decision.reason))
                elif decision.kind == "reconnect_ws2":
                    ok = bool(self.manager.force_reconnect_ws2(decision.reason))
                else:
                    ok = bool(self.manager.force_reconnect_both(decision.reason))
            except Exception as exc:
                logger.exception("[ws-watchdog] reconnect raised: %s", exc)
            if not ok:
                self.policy.record_failed_attempt(decision.sockets, health.now_mono)
                self._mirror("reconnecting", f"{decision.reason}:failed")
            else:
                self._mirror("reconnecting", decision.reason)
            return

        if decision.kind == "degraded":
            logger.error(
                "[ws-watchdog] degraded reason=%s sockets=%s",
                decision.reason,
                decision.sockets,
            )
            self._notify(
                f"WS watchdog degraded: {decision.reason} ({', '.join(decision.sockets) or 'feed'}). "
                "Market data may be stale; manual intervention required."
            )
            return

        if decision.kind == "recovered":
            logger.info("[ws-watchdog] recovered — ticks resumed")
            if self.config.mode == "enforce":
                self._notify("WS recovered: ticks resumed; watchdog back to normal.")
            return

    def _socket_age(self, sockets: tuple[str, ...], health: WatchdogHealth) -> float:
        ages = []
        for name in sockets:
            socket = health.ws1 if name == "ws1" else health.ws2
            if socket.age_s is not None:
                ages.append(socket.age_s)
        return max(ages) if ages else 0.0

    def _mirror(self, state: str, reason: str) -> None:
        try:
            self.redis.hset(
                "service:registry:market-data",
                mapping={
                    "ws_watchdog_state": state,
                    "ws_watchdog_last_reason": reason,
                    "ws_watchdog_last_action_at": str(time.time()),
                    "ws_watchdog_mode": self.config.mode,
                },
            )
        except Exception as exc:
            logger.debug("[ws-watchdog] registry mirror failed: %s", exc)

    def _notify(self, text: str) -> None:
        try:
            self._notifier(text)
        except Exception as exc:
            logger.debug("[ws-watchdog] notify failed: %s", exc)
