"""Daily contract roll for the option chains.

The 2026-11..12 stale-expiry days happened because option tokens were
registered once at start-up: after an expiry the service kept recording and
analysing a dead contract until someone restarted it. This thread reconciles
the registered chain with the exchange dump:

- 08:30–09:14: move to the nearest expiry >= today (the normal roll)
- 09:15–15:35: only if the registered chain is already expired (incident fix)
- after 15:36 on an expiry day: pre-register the next expiry for tomorrow

All swaps happen outside the session except the expired-chain repair, which is
strictly better than trading a dead contract.
"""
from __future__ import annotations

import threading
from datetime import datetime, time as dtime
from zoneinfo import ZoneInfo

import common.constants as constant
from common.token_registry import TokenInfo, TokenType, derive_strike_gap
from lib.logging_util import get_logger
from lib.market.session import cas_session_enabled, get_schedule
from services.market_data.instruments import InstrumentMaster, expiry_date

logger = get_logger("market-data.roller")

IST = ZoneInfo("Asia/Kolkata")

PREOPEN_START = dtime(8, 30)
OPEN = dtime(9, 15)
CLOSE = dtime(15, 35)
PRE_ROLL_AFTER = dtime(15, 36)


class ContractRoller(threading.Thread):
    def __init__(self, manager, registry, master: InstrumentMaster, redis, *,
                 stock_by_symbol, notifier=None, now_fn=None,
                 is_trading_day_fn=None, poll_s: float = 30.0):
        super().__init__(name="contract-roller", daemon=True)
        self.manager = manager
        self.registry = registry
        self.master = master
        self.redis = redis
        self.stock_by_symbol = stock_by_symbol
        self._notifier = notifier
        self._now_fn = now_fn or (lambda: datetime.now(IST))
        self._is_trading_day = is_trading_day_fn
        self._poll_s = poll_s
        self._stop_event = threading.Event()
        self.rolls = 0
        self._pending_subscribe: set[str] = set()

    def stop(self, timeout: float = 5.0) -> None:
        self._stop_event.set()
        if self.is_alive() and threading.current_thread() is not self:
            self.join(timeout=timeout)

    def run(self) -> None:
        logger.info("[roller] started poll=%.0fs", self._poll_s)
        while not self._stop_event.wait(self._poll_s):
            try:
                self.tick_once()
            except Exception:
                logger.exception("[roller] roll check failed")

    def tick_once(self, now: datetime | None = None) -> list[str]:
        now = now or self._now_fn()
        if not self._is_trading(now):
            return []
        if not (PREOPEN_START <= now.time()):
            return []
        rolled = []
        for symbol in constant.LIVE_OPTIONS_INDICES:
            stock = self.stock_by_symbol.get(symbol)
            if stock is None:
                continue
            target = self._target_expiry(symbol, now)
            if target is None:
                continue
            current = str(stock._tick_store.options_aggregate.get("expiry") or "")[:10]
            if current == target.isoformat():
                self._ensure_subscribed(symbol, stock)
                continue
            if self._swap_allowed(current, target, now):
                self._swap(symbol, stock, target)
                rolled.append(symbol)
        return rolled

    def _is_trading(self, now: datetime) -> bool:
        if self._is_trading_day is None:
            try:
                from common.market_calendar import is_trading_day
                self._is_trading_day = is_trading_day
            except Exception:
                return now.weekday() < 5
        try:
            return bool(self._is_trading_day(now.date()))
        except Exception:
            return now.weekday() < 5

    def _roll_windows(self, now: datetime) -> tuple[dtime, dtime]:
        if cas_session_enabled():
            sched = get_schedule(now, trading_day=True)
            if sched.regime == "CAS_2026_12_07" and sched.fno_close and sched.fno_close > CLOSE:
                return sched.fno_close, dtime(15, 46)
        return CLOSE, PRE_ROLL_AFTER

    def _target_expiry(self, symbol: str, now: datetime):
        today = now.date()
        clock = now.time()
        _, pre_roll_after = self._roll_windows(now)
        # Never download/parse the ~130k-row instrument dump during the session:
        # it holds the GIL for 10-16 s and starved the tick processor, causing
        # options_agg staleness (2026-12-17 10:31 and 10:47 rejections).
        may_refresh = clock < OPEN or clock >= pre_roll_after
        if may_refresh:
            self.master.refresh()
        if clock >= pre_roll_after:
            nxt = [d for d in self.master.option_expiries(symbol, today, refresh=False) if d > today]
            return nxt[0] if nxt else None
        days = self.master.option_expiries(symbol, today, refresh=False)
        return days[0] if days else None

    def _swap_allowed(self, current: str, target, now: datetime) -> bool:
        clock = now.time()
        repair_close, pre_roll_after = self._roll_windows(now)
        if PREOPEN_START <= clock < OPEN:
            return True
        if OPEN <= clock <= repair_close:
            # Only repair a chain that is already expired.
            cur = expiry_date(current)
            return cur is None or cur < now.date()
        if clock >= pre_roll_after:
            return True
        return False

    def _swap(self, symbol: str, stock, target) -> None:
        old_tokens = list(self.registry.get_tokens_by_type(symbol, TokenType.OPTION))
        if old_tokens:
            try:
                self.manager.unsubscribe(old_tokens, ws_name="options")
            except Exception as exc:
                logger.warning("[roller] %s unsubscribe failed: %s", symbol, exc)
            for token in old_tokens:
                self.registry.unregister(token)

        frame = self.master.options()
        rows = frame[frame["name"] == symbol] if not frame.empty else frame
        rows = rows[rows["expiry"].map(expiry_date) == target] if not rows.empty else rows
        if rows.empty:
            logger.error("[roller] %s: no contracts for %s", symbol, target)
            return

        gap = derive_strike_gap(rows["strike"].tolist())
        if gap:
            self.registry.set_strike_gap(symbol, gap)
        for _, row in rows.iterrows():
            self.registry.register(TokenInfo(
                token=int(row["instrument_token"]),
                token_type=TokenType.OPTION,
                parent_symbol=symbol,
                tradingsymbol=row["tradingsymbol"],
                strike=float(row["strike"]),
                option_type=row["instrument_type"],
                expiry=str(target),
            ))

        tick_store = stock._tick_store
        with tick_store._lock:
            tick_store.options_live.clear()
            tick_store.option_tick_count = 0
        tick_store.set_options_expiry(str(target))
        stock.zerodha_ctx["option_chain"]["current"] = rows
        expires = self.master.option_expiries(symbol, target)
        nxt = [d for d in expires if d > target]
        stock.zerodha_ctx["option_chain"]["next"] = (
            frame[(frame["name"] == symbol) & (frame["expiry"].map(expiry_date) == nxt[0])]
            if nxt else frame.iloc[0:0]
        )
        self._pending_subscribe.add(symbol)
        self._ensure_subscribed(symbol, stock)

        self.rolls += 1
        self._mirror(symbol, target)
        logger.info("[roller] %s chain %s -> %s (%d tokens)",
                    symbol, "old" if not old_tokens else "rolled", target, len(rows))
        self._notify(f"Contract roll: {symbol} -> {target}")

    def _ensure_subscribed(self, symbol: str, stock) -> None:
        if symbol not in self._pending_subscribe:
            return
        spot = 0.0
        try:
            spot = float(stock._tick_store._zerodha_data.get("last_price") or 0)
        except (TypeError, ValueError, AttributeError):
            spot = 0.0
        if spot <= 0:
            return
        try:
            self.manager.subscribe_options_for_symbol(symbol, spot)
            self._pending_subscribe.discard(symbol)
        except Exception as exc:
            logger.warning("[roller] %s subscribe failed: %s", symbol, exc)

    def _mirror(self, symbol: str, target) -> None:
        try:
            self.redis.hset("service:registry:market-data", mapping={
                f"chain_expiry_{symbol}": str(target),
                "contract_rolls": str(self.rolls),
            })
        except Exception as exc:
            logger.debug("[roller] registry mirror failed: %s", exc)

    def _notify(self, text: str) -> None:
        if self._notifier is None:
            return
        try:
            self._notifier(text)
        except Exception as exc:
            logger.debug("[roller] notify failed: %s", exc)
