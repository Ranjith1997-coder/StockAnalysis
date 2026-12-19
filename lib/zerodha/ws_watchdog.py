"""Pure liveness policy for the Zerodha WebSockets.

No threads, Redis or Kite imports here: the policy takes a health snapshot and
returns a decision. The market-data watchdog thread supplies the snapshot and
executes the decision; tests drive this module with a fake clock.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from datetime import datetime, time as dtime
from zoneinfo import ZoneInfo

from lib.logging_util import get_logger
from lib.market.session import SessionPhase, get_schedule

logger = get_logger("zerodha.watchdog")

IST = ZoneInfo("Asia/Kolkata")
MARKET_OPEN = dtime(9, 15)
MARKET_CLOSE = dtime(15, 30)


@dataclass(frozen=True)
class WatchdogConfig:
    enabled: bool = True
    mode: str = "observe"
    check_interval_s: float = 15.0
    ws1_stall_s: float = 90.0
    ws2_stall_s: float = 180.0
    opening_grace_s: float = 120.0
    refresh_grace_s: float = 120.0
    processor_dead_grace_s: float = 30.0
    backoff_s: tuple[float, ...] = (30.0, 60.0, 120.0)
    max_reconnects: int = 3
    reconnect_window_s: float = 600.0
    degraded_cooldown_s: float = 600.0
    warn_fraction: float = 0.66

    def __post_init__(self):
        if self.mode not in ("observe", "enforce"):
            object.__setattr__(self, "mode", "observe")
        if self.max_reconnects < 1:
            object.__setattr__(self, "max_reconnects", 1)
        if not self.backoff_s:
            object.__setattr__(self, "backoff_s", (30.0,))

    @classmethod
    def from_env(cls, env: dict | None = None) -> "WatchdogConfig":
        env = os.environ if env is None else env

        def flag(name: str, default: bool) -> bool:
            raw = str(env.get(name, "1" if default else "0")).strip().lower()
            return raw not in ("0", "false", "no", "off", "")

        def number(name: str, default: float) -> float:
            try:
                return float(env.get(name, default))
            except (TypeError, ValueError):
                logger.warning("invalid %s=%r — using %s", name, env.get(name), default)
                return default

        backoff = []
        for part in str(env.get("WS_RECONNECT_BACKOFF", "30,60,120")).split(","):
            try:
                backoff.append(float(part.strip()))
            except (TypeError, ValueError):
                logger.warning("invalid WS_RECONNECT_BACKOFF entry %r — ignored", part)
        return cls(
            enabled=flag("WS_WATCHDOG_ENABLED", True),
            mode=str(env.get("WS_WATCHDOG_MODE", "observe")).strip().lower(),
            check_interval_s=number("WS_CHECK_INTERVAL", 15.0),
            ws1_stall_s=number("WS1_STALL_SECONDS", 90.0),
            ws2_stall_s=number("WS2_STALL_SECONDS", 180.0),
            opening_grace_s=number("WS_OPENING_GRACE", 120.0),
            refresh_grace_s=number("WS_REFRESH_GRACE", 120.0),
            processor_dead_grace_s=number("WS_PROCESSOR_DEAD_GRACE", 30.0),
            backoff_s=tuple(backoff) if backoff else (30.0,),
            max_reconnects=int(number("WS_MAX_RECONNECTS", 3)),
            reconnect_window_s=number("WS_RECONNECT_WINDOW", 600.0),
            degraded_cooldown_s=number("WS_DEGRADED_COOLDOWN", 600.0),
            warn_fraction=number("WS_WARN_FRACTION", 0.66),
        )


@dataclass(frozen=True)
class SessionState:
    is_open: bool
    reason: str
    cas_window: bool = False


def session_state(
    now_ist: datetime, is_trading_day: bool, config: WatchdogConfig
) -> SessionState:
    if not is_trading_day:
        return SessionState(False, "holiday")
    local = now_ist if now_ist.tzinfo else now_ist.replace(tzinfo=IST)
    local = local.astimezone(IST)
    clock = local.time()
    sched = get_schedule(local, trading_day=is_trading_day)
    if sched.phase is SessionPhase.UNKNOWN:
        return SessionState(False, "unknown")
    if sched.phase in (SessionPhase.CAS_REFERENCE, SessionPhase.CAS_ENTRY,
                       SessionPhase.CAS_MATCH, SessionPhase.FNO_EXTENDED):
        return SessionState(True, "cas_window", cas_window=True)
    if clock < MARKET_OPEN:
        return SessionState(False, "pre_open")
    if sched.phase is SessionPhase.POST_CLOSE:
        return SessionState(False, "after_close")
    if sched.phase is SessionPhase.CLOSED:
        return SessionState(False, "holiday")
    if sched.phase is SessionPhase.OPEN:
        if clock >= MARKET_CLOSE and sched.regime == "PRE_CAS_2026_12_07":
            return SessionState(False, "after_close")
        if clock < MARKET_OPEN:
            return SessionState(False, "pre_open")
        opened_at = local.replace(hour=9, minute=15, second=0, microsecond=0)
        if (local - opened_at).total_seconds() < config.opening_grace_s:
            return SessionState(False, "opening_grace")
        return SessionState(True, "open")
    return SessionState(False, "after_close")


@dataclass(frozen=True)
class SocketHealth:
    name: str
    expected: bool
    connected: bool
    age_s: float | None
    subs: int = 0
    reconnecting: bool = False


@dataclass(frozen=True)
class WatchdogHealth:
    now_mono: float
    now_ist: datetime
    is_trading_day: bool
    ws1: SocketHealth
    ws2: SocketHealth
    processor_alive: bool
    processor_dead_s: float | None = None
    queue_depth: int = 0
    refresh_in_progress: bool = False
    refresh_finished_mono: float | None = None


@dataclass(frozen=True)
class Decision:
    kind: str = "none"
    reason: str = ""
    sockets: tuple[str, ...] = ()
    state: str = "normal"


@dataclass
class _Attempt:
    times: list[float] = field(default_factory=list)
    next_allowed: float = 0.0


class WatchdogPolicy:
    def __init__(self, config: WatchdogConfig | None = None):
        self.config = config or WatchdogConfig()
        self.state = "normal"
        self._attempts = {"ws1": _Attempt(), "ws2": _Attempt()}
        self._processor_attempts: list[float] = []
        self._processor_next_allowed = 0.0
        self._warned = {"ws1": False, "ws2": False}
        self._observe_sent = False
        self._degraded_until = 0.0

    def _prune(self, now: float) -> None:
        cut = now - self.config.reconnect_window_s
        for attempt in self._attempts.values():
            attempt.times = [ts for ts in attempt.times if ts >= cut]
        self._processor_attempts = [ts for ts in self._processor_attempts if ts >= cut]

    def _reset_episode(self) -> None:
        self._attempts = {"ws1": _Attempt(), "ws2": _Attempt()}
        self._processor_attempts = []
        self._processor_next_allowed = 0.0
        self._warned = {"ws1": False, "ws2": False}
        self._observe_sent = False
        self._degraded_until = 0.0

    def _next_allowed(self, sockets: tuple[str, ...]) -> float:
        return max((self._attempts[name].next_allowed for name in sockets), default=0.0)

    def _record(self, sockets: tuple[str, ...], now: float) -> None:
        backoff = self.config.backoff_s
        for name in sockets:
            attempt = self._attempts[name]
            attempt.times.append(now)
            index = min(len(attempt.times) - 1, len(backoff) - 1)
            attempt.next_allowed = now + backoff[index]

    def evaluate(self, health: WatchdogHealth) -> Decision:
        config = self.config
        if not config.enabled:
            self.state = "disabled"
            return Decision(state="disabled", reason="disabled")

        session = session_state(health.now_ist, health.is_trading_day, config)
        cas_observe_only = bool(session.cas_window and config.mode == "enforce")
        if not session.is_open:
            if self.state != "closed":
                self._reset_episode()
            self.state = "closed"
            return Decision(state="closed", reason=session.reason)

        if self.state == "closed":
            self.state = "normal"

        if health.refresh_in_progress or (
            health.refresh_finished_mono is not None
            and health.now_mono - health.refresh_finished_mono < config.refresh_grace_s
        ):
            self.state = "refresh_grace"
            return Decision(state="refresh_grace", reason="enctoken_refresh")

        self._prune(health.now_mono)

        if not health.processor_alive and health.processor_dead_s is not None:
            both_up = health.ws1.connected and (
                not health.ws2.expected or health.ws2.connected
            )
            if both_up and health.processor_dead_s >= config.processor_dead_grace_s:
                if cas_observe_only:
                    self.state = "would_reconnect"
                    return Decision("observe", "processor_dead", (), "would_reconnect")
                if health.now_mono < self._processor_next_allowed:
                    self.state = "reconnecting"
                    return Decision(state="reconnecting", reason="processor_backoff")
                if len(self._processor_attempts) >= config.max_reconnects:
                    self._degraded_until = health.now_mono + config.degraded_cooldown_s
                    self.state = "degraded"
                    return Decision("degraded", "processor_dead", state="degraded")
                self._processor_attempts.append(health.now_mono)
                self._processor_next_allowed = (
                    health.now_mono + config.reconnect_window_s
                )
                self.state = "reconnecting"
                return Decision(
                    "restart_processor", "processor_dead", state="reconnecting"
                )

        stale: list[SocketHealth] = []
        for socket in (health.ws1, health.ws2):
            if not socket.expected or not socket.connected or socket.reconnecting:
                continue
            if socket.name == "ws2" and socket.subs <= 0:
                continue
            timeout = config.ws1_stall_s if socket.name == "ws1" else config.ws2_stall_s
            if socket.age_s is None:
                continue
            if socket.age_s > timeout:
                stale.append(socket)
            elif (
                socket.age_s > timeout * config.warn_fraction
                and not self._warned[socket.name]
            ):
                self._warned[socket.name] = True
                self.state = "suspect"
                return Decision(
                    "warn", f"{socket.name}_slow", (socket.name,), "suspect"
                )

        if not stale:
            for name in self._warned:
                self._warned[name] = False
            self._observe_sent = False
            if self.state in ("would_reconnect", "reconnecting", "degraded"):
                self.state = "normal"
                return Decision("recovered", "ticks_resumed", state="normal")
            self.state = "normal"
            return Decision(state="normal")

        sockets = tuple(socket.name for socket in stale)
        action = (
            "reconnect_both"
            if len(stale) == 2
            else "reconnect_ws1"
            if stale[0].name == "ws1"
            else "reconnect_ws2"
        )
        reason = "both_stall" if len(stale) == 2 else f"{sockets[0]}_stall"

        if cas_observe_only:
            if not self._observe_sent:
                self._observe_sent = True
                self.state = "would_reconnect"
                return Decision("observe", reason, sockets, "would_reconnect")
            self.state = "would_reconnect"
            return Decision(state="would_reconnect", reason=reason, sockets=sockets)

        if self._degraded_until:
            if health.now_mono < self._degraded_until:
                self.state = "degraded"
                return Decision(
                    state="degraded", reason="degraded_cooldown", sockets=sockets
                )
            self._degraded_until = 0.0
            self._reset_episode()

        attempts = max(len(self._attempts[name].times) for name in sockets)
        if attempts >= config.max_reconnects:
            self._degraded_until = health.now_mono + config.degraded_cooldown_s
            self.state = "degraded"
            return Decision("degraded", "max_reconnects", sockets, "degraded")

        if health.now_mono < self._next_allowed(sockets):
            self.state = "reconnecting"
            return Decision(state="reconnecting", reason="backoff", sockets=sockets)

        if config.mode != "enforce":
            if not self._observe_sent:
                self._observe_sent = True
                self.state = "would_reconnect"
                return Decision("observe", reason, sockets, "would_reconnect")
            self.state = "would_reconnect"
            return Decision(state="would_reconnect", reason=reason, sockets=sockets)

        for name in sockets:
            self._warned[name] = False
        self._record(sockets, health.now_mono)
        self.state = "reconnecting"
        return Decision(action, reason, sockets, "reconnecting")

    def record_failed_attempt(self, sockets: tuple[str, ...], now_mono: float) -> None:
        """Called by the executor when connect raises instead of returning False."""
        for name in sockets:
            attempt = self._attempts[name]
            index = min(max(len(attempt.times) - 1, 0), len(self.config.backoff_s) - 1)
            attempt.next_allowed = now_mono + self.config.backoff_s[index]
