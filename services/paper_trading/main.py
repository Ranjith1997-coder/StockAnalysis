"""
Paper Trading — Service Entry Point

Wires signal_router, strategy_builder, span_calculator, and engine together
into a standalone always-running service. See
docs/PAPER_TRADING_DESIGN.md section 9 for the full spec.
"""
from __future__ import annotations

import gc
import json
import os
import queue
import signal
import sys
import threading
import time
from datetime import date, datetime, time as dtime, timedelta
from pathlib import Path

import common.constants as constant
from common.market_calendar import is_trading_day
from lib.logging_util import get_logger
logger = get_logger("paper-trading")
from lib.notification.Notification import TELEGRAM_NOTIFICATIONS
from lib.market.session import (
    CAS_WINDOW_PHASES,
    SessionPhase,
    get_schedule,
    is_active_phase,
)
from services.common.redis_proxy import RedisProxy
from services.common.version import BUILD_LABEL, GIT_COMMIT, GIT_DIRTY
from services.paper_trading import engine, ledger
from services.paper_trading.decision_recorder import get_decision_recorder
from services.paper_trading.models import (
    ACCOUNT_KEY,
    CONFIG_KEY,
    CONFIG_SCHEMA,
    COOLDOWN_TTL_SECONDS,
    POSITIONS_OPEN_KEY,
    STOP_LOSS_COOLDOWN_TTL_SECONDS,
    TRADES_STREAM,
    TRADES_STREAM_MAXLEN,
    PaperAccount,
    PaperPosition,
    cooldown_key,
    daily_pnl_key,
    parse_config_value,
    positions_closed_key,
)
from services.paper_trading.trace import Trace
from services.paper_trading.signal_router import (
    MAX_POSITIONS,
    check_entry_filters,
    get_pinn_confirmation,
    parse_analysis_result,
    parse_confluence_message,
    parse_pinn_signal,
    portfolio_margin_exceeded,
    MAX_PORTFOLIO_MARGIN_PCT,
)
from services.paper_trading.span_calculator import (
    SpanCalculator,
    build_instruments_cache,
    load_instruments_cache,
    load_instruments_fetched_at,
    save_instruments_cache,
)
from services.paper_trading.strategy_builder import build_position

# pinn:signals stream consumed by pinn_signal_consumer().  Defined locally
# (must match SIGNALS_STREAM in services/volatility_engine/signal_emitter.py)
# so this service never imports volatility_engine — that chain pulls torch,
# which is excluded from requirements.txt and will not fit the unit's
# MemoryMax=200M.  PINN's absence must leave paper-trading fail-open.
PINN_SIGNALS_STREAM = "pinn:signals"

ANALYSIS_GROUP = "paper-trader"
CONFLUENCE_GROUP = "paper-trader-confluence"
PINN_GROUP = "paper-trader-pinn"
COMMANDS_STREAM = "paper:commands"
COMMANDS_GROUP = "paper-trader-cmd"
CONSUMER_NAME = "paper-trader-1"

MARKET_OPEN = dtime(9, 15)
MARKET_CLOSE = dtime(15, 30)
ENTRY_WINDOW_START = dtime(9, 20)
ENTRY_WINDOW_END = dtime(15, 0)
ENTRY_MAX_AGG_AGE_SECONDS = 10.0
MTM_CYCLE_SECONDS = 3

# Design doc section 9.3's original thresholds -- never empirically
# validated (no accepted PINN model has run against live composite signals
# yet, see docs/pinn-volatility-engine.md 0.6.1), kept as documented pending
# real data to tune against.
PINN_CONFIRM_SUPPRESS_THRESHOLD = 0.5
PINN_CONFIRM_BOOST_THRESHOLD = 1.0


_last_heartbeat = [0.0]


def _ping_heartbeat(interval_s: float = 30.0) -> None:
    now = time.time()
    if now - _last_heartbeat[0] < interval_s:
        return
    _last_heartbeat[0] = now
    try:
        from lib.heartbeat import ping
        ping()
    except Exception as exc:
        logger.debug("[paper-trading] heartbeat ping failed: %s", exc)


def position_mark_policy() -> str:
    return os.environ.get("PAPER_MARK_POLICY", "mid").strip().lower()


def _pinn_mode() -> str:
    """shadow (default): record PINN as an opinion only; enforce: old veto."""
    return os.environ.get("PAPER_PINN_MODE", "shadow").strip().lower()

_running = True
entry_queue: "queue.Queue" = queue.Queue()
exit_queue: "queue.Queue" = queue.Queue()

# Guards every read-modify-write of paper:account and paper:positions:open.
# MTM, strategy-processor and command-listener threads all mutate them; RLock
# because persist_closed_position() is called from inside other locked paths.
_state_lock = threading.RLock()

# Validated /paper_config overrides (see models.CONFIG_SCHEMA).
_runtime_config: dict = {}


def signal_handler(signum, frame):
    global _running
    logger.info("[paper-trading] Received signal %s, shutting down...", signum)
    _running = False


def _env_flag(name: str, default: bool = False) -> bool:
    raw = os.environ.get(name)
    if raw is None:
        return default
    return str(raw).strip().lower() in {"1", "true", "yes", "on"}


def is_market_hours(now: datetime, expiry: str | None = None) -> bool:
    sched = get_schedule(now, expiry=expiry, trading_day=True)
    return bool(sched.is_trading_day and is_active_phase(sched.phase))


def _cas_mtm_enabled() -> bool:
    return bool(_env_flag("CAS_SESSION_ENABLED", False) and _env_flag("CAS_MTM_EXTENDED", False))


_SETTLEMENT_BACKOFF_S = (30, 60, 120, 300)


def _settlement_state_path() -> Path:
    return Path(os.environ.get("PAPER_SETTLEMENT_STATE_PATH", "data/paper/settlement_state.json"))


def _load_settlement_state() -> dict:
    path = _settlement_state_path()
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError) as exc:
        logger.debug("[settlement] state file unreadable: %s", exc)
        return {}


def _save_settlement_state(state: dict) -> None:
    path = _settlement_state_path()
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(path.name + ".tmp")
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(state, fh, indent=1, sort_keys=True)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, path)
    except OSError as exc:
        logger.debug("[settlement] state persist failed: %s", exc)


# ── Account / position persistence ──────────────────────────────────────────

def get_account(redis, today: "str | None" = None) -> PaperAccount:
    """Load the account, resetting daily_* counters if the trading day changed
    (the caller's save_account persists the reset)."""
    account = PaperAccount.from_redis_mapping(redis.hgetall(ACCOUNT_KEY))
    today = today or date.today().isoformat()
    if account.roll_day(today):
        logger.debug(f"[paper-trading] ACCOUNT | SOURCE trading_day={today} — daily counters reset")
    return account


def save_account(redis, account: PaperAccount) -> None:
    account.available_margin = account.capital - account.margin_used
    redis.hset(ACCOUNT_KEY, mapping=account.to_redis_mapping())


def load_open_positions(redis) -> list[PaperPosition]:
    positions = []
    for raw in redis.hgetall(POSITIONS_OPEN_KEY).values():
        try:
            positions.append(PaperPosition.from_json(raw))
        except Exception as e:
            logger.error("[paper-trading] Malformed position in %s: %s", POSITIONS_OPEN_KEY, e, exc_info=True)
    return positions


def persist_new_position(redis, position: PaperPosition) -> None:
    with _state_lock:
        redis.hset(POSITIONS_OPEN_KEY, mapping={position.position_id: position.to_json()})
        account = get_account(redis)
        account.margin_used += position.margin_blocked
        account.open_positions += 1
        save_account(redis, account)

    TELEGRAM_NOTIFICATIONS.send_live_options_notification(
        format_entry_notification(position), parse_mode="HTML", symbol=position.symbol,
        alert_kind="paper", priority="MEDIUM",
        link={"page": "positions", "position_id": position.position_id},
        meta={"strategy": position.strategy, "direction": position.direction,
              "score": position.signal_score},
    )
    logger.info("[paper-trading] Opened %s %s credit=₹%.0f margin=₹%.0f",
                position.symbol, position.strategy, position.entry_credit, position.margin_blocked)


def persist_closed_position(redis, position: PaperPosition) -> bool:
    """Book a closed position. Returns False (no-op) if another thread already
    removed it from paper:positions:open -- HDEL is the atomic claim."""
    with _state_lock:
        return _persist_closed_position_locked(redis, position)


def _persist_closed_position_locked(redis, position: PaperPosition) -> bool:
    today = date.today().isoformat()

    if redis.hdel(POSITIONS_OPEN_KEY, position.position_id) == 0:
        logger.debug(f"[paper-trading] {position.symbol} | SOURCE position_id={position.position_id} "
                     f"— already closed elsewhere, skipping")
        return False
    # Cooldown starts at EXIT so a stopped-out trade can't immediately re-enter.
    ttl = (STOP_LOSS_COOLDOWN_TTL_SECONDS if position.exit_reason in ("STOP_LOSS", "GAMMA_TRAP")
           else COOLDOWN_TTL_SECONDS)
    redis.set_with_ttl(cooldown_key(position.symbol, position.strategy), "1", ex=ttl)
    redis.hset(positions_closed_key(today), mapping={position.position_id: position.to_json()})
    lots = position.legs[0].lots if position.legs else 0
    margin_per_lot = (position.margin_blocked / lots) if lots else 0.0
    redis.xadd(TRADES_STREAM, {
        "position_id": position.position_id,
        "symbol": position.symbol,
        "strategy": position.strategy,
        "signal_source": position.signal_source,
        "entry_credit": str(position.entry_credit),
        "exit_premium": str(position.exit_premium),
        "pnl": str(position.pnl),
        "exit_reason": position.exit_reason or "",
        "timestamp": str(position.exit_timestamp),
        "entry_timestamp": str(position.entry_timestamp),
        "exit_timestamp": str(position.exit_timestamp or ""),
        "lots": str(lots),
        "margin_per_lot": str(round(margin_per_lot, 2)),
        "pinn_z": str(position.signal_context.get("pinn_z", "")),
        "mode": position.mode,
    }, maxlen=TRADES_STREAM_MAXLEN)

    account = get_account(redis)
    pnl = position.pnl or 0.0
    account.realized_pnl += pnl
    account.daily_realized_pnl += pnl
    account.margin_used = max(0.0, account.margin_used - position.margin_blocked)
    account.open_positions = max(0, account.open_positions - 1)
    account.daily_trades += 1
    if pnl >= 0:
        account.daily_wins += 1
    else:
        account.daily_losses += 1
    save_account(redis, account)

    pnl_key = daily_pnl_key(today)
    redis.hset(pnl_key, mapping={
        "realized": str(account.daily_realized_pnl),
        "trades_count": str(account.daily_trades),
        "wins": str(account.daily_wins),
        "losses": str(account.daily_losses),
    })

    ledger.insert_trade(position)

    TELEGRAM_NOTIFICATIONS.send_live_options_notification(
        format_exit_notification(position), parse_mode="HTML", symbol=position.symbol,
        alert_kind="paper", priority="HIGH",
        link={"page": "positions", "position_id": position.position_id},
        meta={"strategy": position.strategy, "direction": position.direction,
              "score": position.signal_score,
              "exit_reason": position.exit_reason},
    )
    logger.info("[paper-trading] Closed %s %s reason=%s pnl=₹%.0f",
                position.symbol, position.strategy, position.exit_reason, pnl)
    return True


def format_entry_notification(position: PaperPosition) -> str:
    legs_str = "\n".join(
        f"{leg.side} {leg.option_type} {leg.strike:.0f} @ ₹{leg.entry_premium:.2f}"
        for leg in position.legs
    )
    return (
        f"📋 <b>PAPER TRADE OPENED</b>\n"
        f"Symbol: {position.symbol} | Strategy: {position.strategy} | Mode: {position.mode}\n"
        f"{legs_str}\n"
        f"Credit: ₹{position.entry_credit:.0f} | Margin: ₹{position.margin_blocked:.0f}\n"
        f"Signal: {position.signal_source}"
    )


def format_exit_notification(position: PaperPosition) -> str:
    pnl = position.pnl or 0.0
    icon = "✅" if pnl >= 0 else "❌"
    return (
        f"{icon} <b>PAPER TRADE CLOSED</b>\n"
        f"Symbol: {position.symbol} | Strategy: {position.strategy}\n"
        f"Entry credit: ₹{position.entry_credit:.0f} | Exit debit: ₹{(position.exit_premium or 0):.0f}\n"
        f"P&L: ₹{pnl:+.0f}\n"
        f"Exit reason: {position.exit_reason}"
    )


# ── Instruments cache (docs/PAPER_TRADING_DESIGN.md section 4.5) ───────────

def try_load_instruments(redis) -> "dict | None":
    """One attempt at fetching + caching Zerodha instruments. None on failure."""
    enctoken = redis.hget("auth:zerodha", "enctoken")
    if not enctoken:
        return None
    try:
        from lib.zerodha.zerodha_connect import KiteConnect
        kc = KiteConnect(constant.DUMMY_API_KEY_ZERODHA, enctoken=enctoken)
        raw_instruments = kc.instruments()
    except Exception as e:
        logger.error("[paper-trading] Instruments fetch failed: %s", e, exc_info=True)
        return None

    cache = build_instruments_cache(raw_instruments, symbols=constant.LIVE_OPTIONS_INDICES)
    if cache:
        save_instruments_cache(redis, cache)
    return cache


def wait_for_instruments(redis, retry_seconds: int = 30) -> dict:
    """Redis copy if present (it carries a TTL, so it can't be stale forever),
    else fetch from Zerodha. In-process staleness/misses are handled by
    SpanCalculator.maybe_refresh()."""
    cache = load_instruments_cache(redis, constant.LIVE_OPTIONS_INDICES)
    if cache:
        return cache
    while _running:
        cache = try_load_instruments(redis)
        if cache:
            return cache
        logger.warning("[paper-trading] Waiting for valid enctoken to fetch instruments...")
        time.sleep(retry_seconds)
    return {}


# ── Threads ──────────────────────────────────────────────────────────────

def analysis_consumer(redis):
    try:
        redis.xgroup_create(ANALYSIS_GROUP, constant.ANALYSIS_RESULTS_STREAM, mkstream=True)
    except Exception as e:
        logger.debug("[paper-trading] xgroup_create %s: %s", ANALYSIS_GROUP, e)

    while _running:
        try:
            messages = redis.xreadgroup(
                ANALYSIS_GROUP, CONSUMER_NAME,
                {constant.ANALYSIS_RESULTS_STREAM: ">"}, count=10, block=5000,
            )
        except Exception as e:
            logger.error("[paper-trading] analysis consumer error: %s", e, exc_info=True)
            time.sleep(2)
            continue
        if not messages:
            continue
        entries = messages[0][1] if isinstance(messages, list) and messages else []
        for msg_id, fields in entries:
            try:
                process_analysis_fields(redis, fields)
            except Exception as e:
                logger.exception("[paper-trading] Error parsing analysis result %s: %s", msg_id, e)
            finally:
                try:
                    redis.xack(constant.ANALYSIS_RESULTS_STREAM, ANALYSIS_GROUP, msg_id)
                except Exception as e:
                    logger.debug("[paper-trading] xack analysis %s: %s", msg_id, e)


def process_analysis_fields(redis, fields) -> "tuple[list, list]":
    """Parse one analysis:results entry and queue its signals (T5 seam).

    The stream plumbing stays in ``analysis_consumer``; this is the unit the
    e2e harness drives so a simulated cycle exercises the real parser.
    """
    entries, exits = parse_analysis_result(fields)
    for exit_signal in exits:
        exit_queue.put(exit_signal)
    for entry_signal in entries:
        entry_queue.put(entry_signal)
    return entries, exits


def process_confluence_fields(fields):
    """Parse one signals:confluence entry and queue it (T5 seam)."""
    signal = parse_confluence_message(fields)
    if signal:
        entry_queue.put(signal)
    return signal


def process_pinn_fields(fields):
    """Parse one pinn:signals entry and queue it (T5 seam)."""
    signal = parse_pinn_signal(fields)
    if signal:
        entry_queue.put(signal)
    return signal


def confluence_consumer(redis):
    try:
        redis.xgroup_create(CONFLUENCE_GROUP, constant.CONFLUENCE_STREAM, mkstream=True)
    except Exception as e:
        logger.debug("[paper-trading] xgroup_create %s: %s", CONFLUENCE_GROUP, e)

    while _running:
        try:
            messages = redis.xreadgroup(
                CONFLUENCE_GROUP, CONSUMER_NAME,
                {constant.CONFLUENCE_STREAM: ">"}, count=10, block=5000,
            )
        except Exception as e:
            logger.error("[paper-trading] confluence consumer error: %s", e, exc_info=True)
            time.sleep(2)
            continue
        if not messages:
            continue
        entries = messages[0][1] if isinstance(messages, list) and messages else []
        for msg_id, fields in entries:
            try:
                process_confluence_fields(fields)
            except Exception as e:
                logger.exception("[paper-trading] Error parsing confluence %s: %s", msg_id, e)
            finally:
                try:
                    redis.xack(constant.CONFLUENCE_STREAM, CONFLUENCE_GROUP, msg_id)
                except Exception as e:
                    logger.debug("[paper-trading] xack confluence %s: %s", msg_id, e)


def pinn_signal_consumer(redis):
    try:
        redis.xgroup_create(PINN_GROUP, PINN_SIGNALS_STREAM, mkstream=True)
    except Exception as e:
        logger.debug("[paper-trading] xgroup_create %s: %s", PINN_GROUP, e)

    while _running:
        try:
            messages = redis.xreadgroup(
                PINN_GROUP, CONSUMER_NAME,
                {PINN_SIGNALS_STREAM: ">"}, count=10, block=5000,
            )
        except Exception as e:
            logger.error("[paper-trading] pinn consumer error: %s", e, exc_info=True)
            time.sleep(2)
            continue
        if not messages:
            continue
        entries = messages[0][1] if isinstance(messages, list) and messages else []
        for msg_id, fields in entries:
            try:
                process_pinn_fields(fields)
            except Exception as e:
                logger.exception("[paper-trading] Error parsing pinn signal %s: %s", msg_id, e)
            finally:
                try:
                    redis.xack(PINN_SIGNALS_STREAM, PINN_GROUP, msg_id)
                except Exception as e:
                    logger.debug("[paper-trading] xack pinn %s: %s", msg_id, e)


def _close_at_market(redis, position: PaperPosition, reason: str) -> bool:
    from services.common.redis_keys import load_options_live
    options_live = load_options_live(redis, position.symbol, position.expiry)
    if options_live:
        engine.update_leg_premiums(position, options_live)
    engine.close_position(position, reason, now=time.time(), options_live=options_live)
    return persist_closed_position(redis, position)


def _handle_exit_signal(redis, signal) -> None:
    direction = getattr(signal, "direction", None)
    with _state_lock:
        for position in load_open_positions(redis):
            if position.symbol != signal.symbol:
                continue
            if signal.position_id and position.position_id != signal.position_id:
                continue
            if direction and not engine.is_threatened_by_move(position, direction):
                logger.debug(f"[{signal.reason}] {position.symbol} | SOURCE direction={direction} "
                             f"— {position.strategy} {position.position_id} has no short leg on that side, kept")
                continue
            if not direction:
                logger.debug(f"[{signal.reason}] {position.symbol} | SOURCE direction=None "
                             f"— closing {position.strategy} {position.position_id} regardless of side")
            _close_at_market(redis, position, signal.reason)


def _max_sensibull_age_seconds() -> float:
    import os
    try:
        return max(0.0, float(os.getenv("PAPER_MAX_SENSIBULL_AGE_SECONDS", "1800")))
    except ValueError:
        return 1800.0


def _sensibull_age_seconds(redis, symbol: str, now: "datetime") -> float | None:
    raw = redis.hget(f"data:sensibull:{symbol}", "last_fetch_time")
    if not raw:
        return None
    try:
        stamp = datetime.fromisoformat(str(raw))
    except ValueError:
        return None
    if stamp.tzinfo is not None:
        stamp = stamp.replace(tzinfo=None)
    return (now - stamp).total_seconds()


def check_entry_gate(redis, symbol: str, now: "datetime | None" = None,
                     trace=None) -> str:
    """Time/data-freshness gate for new entries. Returns '' if allowed, else reason."""
    now = now or datetime.now()
    if redis.get("paper:entry_gate") == "PAUSED":
        if trace is not None:
            trace.fail("gate", "entries_paused", "entries_paused", label="Entry gate",
                       observed="PAUSED", summary="Entries are paused by the operator")
        return "entries_paused"
    window = f"{ENTRY_WINDOW_START:%H:%M}-{ENTRY_WINDOW_END:%H:%M}"
    if not (ENTRY_WINDOW_START <= now.time() <= ENTRY_WINDOW_END):
        if trace is not None:
            trace.fail("gate", "entry_window", "outside_entry_window",
                       label="Entry window", observed=now.strftime("%H:%M"),
                       threshold=window,
                       summary=f"Signal at {now:%H:%M} outside entry window {window}")
        return "outside_entry_window"
    if not is_trading_day(now.date()):
        if trace is not None:
            trace.fail("gate", "trading_day", "not_trading_day",
                       label="Trading day", observed=False,
                       summary=f"{now.date().isoformat()} is not a trading day")
        return "not_trading_day"
    if trace is not None:
        trace.check("gate", "trading_day", "pass", label="Trading day", observed=True)
        trace.check("gate", "entry_window", "pass", label="Entry window",
                    observed=now.strftime("%H:%M"), threshold=window)
    agg = redis.hgetall(f"data:options_agg:{symbol}")
    try:
        agg_age = round(now.timestamp() - float(agg.get("last_updated", 0)), 1)
    except (TypeError, ValueError):
        agg_age = None
    if engine.is_agg_data_stale(agg, now=now.timestamp(), max_age_seconds=ENTRY_MAX_AGG_AGE_SECONDS):
        if trace is not None:
            trace.fail("gate", "options_agg_age", "stale_options_agg",
                       label="Options aggregate age", observed=agg_age,
                       threshold=ENTRY_MAX_AGG_AGE_SECONDS, unit="s",
                       summary=(f"Options aggregate is {agg_age}s old "
                                f"(limit {ENTRY_MAX_AGG_AGE_SECONDS}s)" if agg_age is not None
                                else f"Options aggregate is missing (limit {ENTRY_MAX_AGG_AGE_SECONDS}s)"))
        return "stale_options_agg"
    if trace is not None:
        trace.check("gate", "options_agg_age", "pass", label="Options aggregate age",
                    observed=agg_age, threshold=ENTRY_MAX_AGG_AGE_SECONDS, unit="s")
    max_age = _max_sensibull_age_seconds()
    if max_age > 0 and symbol in constant.LIVE_OPTIONS_INDICES:
        age = _sensibull_age_seconds(redis, symbol, now)
        if age is None or age > max_age:
            if trace is not None:
                trace.fail("gate", "sensibull_age", "stale_sensibull",
                           label="Sensibull fetch age",
                           observed=round(age, 1) if age is not None else None,
                           threshold=max_age, unit="s",
                           summary=(f"Sensibull fetch is {round(age, 1)}s old (limit {max_age}s)"
                                    if age is not None else
                                    f"Sensibull fetch age unavailable (limit {max_age}s)"))
            return "stale_sensibull"
        if trace is not None:
            trace.check("gate", "sensibull_age", "pass", label="Sensibull fetch age",
                        observed=round(age, 1), threshold=max_age, unit="s")
    elif trace is not None:
        trace.skip("gate", "sensibull_age", label="Sensibull fetch age",
                   note="guard disabled (max age 0)")
    return ""


def _decision_spot(redis, symbol: str):
    try:
        raw = redis.hget(f"data:tick:{symbol}", "last_price")
        return float(raw) if raw not in (None, "") else None
    except (TypeError, ValueError):
        return None


def _record_decision(signal, action: str, *, reason: str = "", spot=None,
                     margin_per_lot=None, lots=None, pinn_z=None,
                     max_loss_per_lot=None, r_multiple=None, risk_flag=None,
                     mark_policy=None, depth_capped=None, detail=None) -> None:
    detail = detail if isinstance(detail, dict) else None
    get_decision_recorder().record({
        "symbol": signal.symbol,
        "strategy": signal.strategy,
        "source": signal.signal_source,
        "action": action,
        "reason": reason,
        "level": signal.level,
        "score": signal.score,
        "spot": spot,
        "put_wall": signal.put_wall_strike,
        "call_wall": signal.call_wall_strike,
        "sr_level": signal.sr_level,
        "margin_per_lot": margin_per_lot,
        "lots": lots,
        "pinn_z": pinn_z if pinn_z is not None else signal.signal_context.get("pinn_z"),
        "mode": signal.mode,
        "max_loss_per_lot": max_loss_per_lot,
        "r_multiple": r_multiple,
        "risk_flag": risk_flag,
        "mark_policy": mark_policy,
        "depth_capped": depth_capped,
        "decision_id": detail.get("decision_id") if detail else None,
        "detail_json": json.dumps(detail, default=str) if detail else None,
        "config_versions": json.dumps(detail.get("config_versions")) if detail else None,
    })


def record_entry_rejection(redis, signal, reason: str, now=None, *, spot=None,
                           margin_per_lot=None, lots=None, pinn_z=None,
                           max_loss_per_lot=None, r_multiple=None, risk_flag=None,
                           mark_policy=None, depth_capped=None, detail=None) -> None:
    """Make every blocked entry attributable (log + daily counter).

    The 2026-12-01 replay-vs-live gap could not be explained because rejections
    were DEBUG-only. Counters live in one hash per day for easy querying:
        HGETALL paper:rejections:<YYYY-MM-DD>  ->  symbol:strategy:reason
    """
    now = now or datetime.now()
    key = f"paper:rejections:{now.date().isoformat()}"
    field = f"{signal.symbol}:{signal.strategy}:{reason}"
    try:
        redis.hincrby(key, field, 1)
        redis.expire(key, 7 * 86400)
    except Exception as e:          # never let bookkeeping block trading
        logger.debug("[paper-trading] rejection counter failed: %s", e)
    logger.info(
        "entry_rejected symbol=%s strategy=%s source=%s reason=%s",
        signal.symbol, signal.strategy, signal.signal_source, reason,
    )
    _record_decision(signal, "rejected", reason=reason, spot=spot,
                     margin_per_lot=margin_per_lot, lots=lots, pinn_z=pinn_z,
                     max_loss_per_lot=max_loss_per_lot, r_multiple=r_multiple,
                     risk_flag=risk_flag, mark_policy=mark_policy,
                     depth_capped=depth_capped, detail=detail)


def get_rejection_counts(redis, day: str) -> dict[str, int]:
    raw = redis.hgetall(f"paper:rejections:{day}") or {}
    return {
        field: int(value)
        for field, value in raw.items()
        if str(value).lstrip("-").isdigit()
    }


def _weights_version(redis) -> int | None:
    try:
        raw = redis.get("config:weights:active")
        if not isinstance(raw, str) or not raw:
            return None
        record = json.loads(raw)
        version = int(record.get("version") or 0)
        return version or None
    except Exception as exc:
        logger.debug("[paper-trading] weights version read failed: %s", exc)
        return None


def _new_trace(signal, redis=None, pipeline: str = "paper_trading.handle_entry_signal") -> Trace:
    weights_version = _weights_version(redis) if redis is not None else None
    trace = Trace(pipeline=pipeline, config_versions={"weights": weights_version, "paper": None})
    sc = signal.signal_context or {}
    criteria = sc.get("criteria")
    trace.context["signal"] = {
        "strategy": signal.strategy, "source": signal.signal_source,
        "level": signal.level, "score": signal.score,
        "direction": signal.direction, "mode": signal.mode,
        "expiry": signal.expiry,
        "put_wall_strike": signal.put_wall_strike,
        "call_wall_strike": signal.call_wall_strike,
        "iv_percentile": signal.iv_percentile, "sr_level": signal.sr_level,
        "criteria": criteria,
        "signal_context": {k: v for k, v in sc.items() if k in (
            "fair_iv", "live_iv", "overpriced_type", "fair_iv_ce", "fair_iv_pe",
            "pinn_would_veto", "pinn_z", "pinn_confirmed")},
    }
    trace.check("signal", "source", "info", label="Source", observed=signal.signal_source)
    if isinstance(criteria, dict) and criteria.get("conditions_met") is not None:
        met = criteria.get("conditions_met")
        total = criteria.get("conditions_total") or 6
        trace.check("signal", "setup_conditions", "pass" if met >= 5 else "info",
                    label="Setup conditions", observed=f"{met}/{total}",
                    threshold=">= 5", detail=criteria)
    if signal.score is not None:
        trace.check("signal", "score", "info", label="Signal score", observed=signal.score)
    return trace


def _attach_market_context(trace, redis, signal) -> None:
    try:
        agg = redis.hgetall(f"data:options_agg:{signal.symbol}") or {}
        tick = redis.hgetall(f"data:tick:{signal.symbol}") or {}
    except Exception as exc:
        logger.debug("[paper-trading] market context read failed: %s", exc)
        return

    def _num(value):
        try:
            return float(value)
        except (TypeError, ValueError):
            return None

    spot = _num(tick.get("last_price"))
    prev_close = _num(tick.get("close"))
    change = round((spot - prev_close) / prev_close * 100.0, 3) if spot and prev_close else None
    trace.context["market"] = {
        "spot": spot, "change_pct": change,
        "chain_expiry": str(agg.get("expiry") or "")[:10],
        "expiry": signal.expiry,
        "dte_business": _num(agg.get("dte_business")),
        "atm_strike": _num(agg.get("atm_strike")),
        "atm_straddle": _num(agg.get("atm_straddle_premium")),
        "atm_iv": _num(agg.get("atm_iv")),
        "live_pcr": _num(agg.get("live_pcr")),
        "max_pain": _num(agg.get("max_pain_strike")),
        "put_wall": signal.put_wall_strike,
        "call_wall": signal.call_wall_strike,
    }


def _handle_entry_signal(redis, span_calculator: SpanCalculator, signal) -> None:
    trace = _new_trace(signal, redis)
    _attach_market_context(trace, redis, signal)
    spot_now = _decision_spot(redis, signal.symbol)

    gate_reason = check_entry_gate(redis, signal.symbol, trace=trace)
    if gate_reason:
        record_entry_rejection(redis, signal, gate_reason, spot=spot_now,
                               detail=trace.to_dict())
        return

    account = get_account(redis)
    open_positions = load_open_positions(redis)

    passed, reason = check_entry_filters(signal, redis, account, open_positions,
                                         max_positions=int(_runtime_config.get("max_positions", MAX_POSITIONS)),
                                         trace=trace)
    if not passed:
        record_entry_rejection(redis, signal, reason, spot=spot_now,
                               detail=trace.to_dict())
        return

    # ── PINN confirmation (design doc 9.3, only for non-PINN-sourced
    # signals -- a PINN signal confirming itself would be circular) ──
    pinn_mode = _pinn_mode()
    pinn_thresholds = {"suppress_below": PINN_CONFIRM_SUPPRESS_THRESHOLD,
                       "boost_above": PINN_CONFIRM_BOOST_THRESHOLD}
    if signal.signal_source == "PINN_MISPRICING":
        if pinn_mode == "shadow":
            pinn_z = get_pinn_confirmation(redis, signal)
            trace.context["pinn"] = {"z": pinn_z, "mode": "shadow", "would_veto": False}
            trace.fail("pinn", "pinn_shadow", "pinn_shadow",
                       label="PINN-sourced signal (shadow mode)",
                       observed=pinn_z, threshold=pinn_thresholds,
                       summary=f"PINN-sourced {signal.signal_source} signal not opened in shadow mode (z={pinn_z})")
            record_entry_rejection(redis, signal, "pinn_shadow", spot=spot_now,
                                   pinn_z=pinn_z, detail=trace.to_dict())
            return
        trace.info("pinn", "pinn_source", label="PINN-sourced signal",
                   observed=pinn_mode, note="opened in enforce mode")
        trace.context["pinn"] = {"z": None, "mode": pinn_mode, "would_veto": False}
    else:
        pinn_z = get_pinn_confirmation(redis, signal)
        if pinn_z is not None:
            if pinn_z < PINN_CONFIRM_SUPPRESS_THRESHOLD:
                if pinn_mode == "enforce":
                    trace.context["pinn"] = {"z": pinn_z, "mode": pinn_mode, "would_veto": True}
                    trace.fail("pinn", "pinn_z", "pinn_suppressed", label="PINN z",
                               observed=round(pinn_z, 3), threshold=pinn_thresholds,
                               summary=f"PINN z {pinn_z:.2f} < {PINN_CONFIRM_SUPPRESS_THRESHOLD} (enforce mode)")
                    record_entry_rejection(redis, signal, "pinn_suppressed", spot=spot_now,
                                           pinn_z=pinn_z, detail=trace.to_dict())
                    logger.info("[paper-trading] %s %s suppressed by PINN (z=%.2f < %.1f)",
                                signal.symbol, signal.strategy, pinn_z, PINN_CONFIRM_SUPPRESS_THRESHOLD)
                    return
                logger.info("[paper-trading] PINN would suppress %s %s (z=%.2f, shadow)",
                            signal.symbol, signal.strategy, pinn_z)
                signal.signal_context["pinn_would_veto"] = True
                signal.signal_context["pinn_z"] = pinn_z
                trace.context["pinn"] = {"z": pinn_z, "mode": "shadow", "would_veto": True}
                trace.check("pinn", "pinn_z", "pass", label="PINN z",
                            observed=round(pinn_z, 3), threshold=pinn_thresholds,
                            note="shadow mode; would veto: yes")
                try:
                    redis.hincrby("paper:pinn_shadow", "would_veto", 1)
                except Exception as exc:
                    logger.debug("[paper-trading] pinn shadow counter failed: %s", exc)
            elif pinn_z > PINN_CONFIRM_BOOST_THRESHOLD:
                logger.info("[paper-trading] %s %s boosted by PINN (z=%.2f > %.1f)",
                            signal.symbol, signal.strategy, pinn_z, PINN_CONFIRM_BOOST_THRESHOLD)
                signal.signal_context["pinn_confirmed"] = True
                signal.signal_context["pinn_z"] = pinn_z
                trace.context["pinn"] = {"z": pinn_z, "mode": pinn_mode,
                                         "would_veto": False, "boosted": True}
                trace.check("pinn", "pinn_z", "pass", label="PINN z",
                            observed=round(pinn_z, 3), threshold=pinn_thresholds,
                            note=f"mode {pinn_mode}; boosted")
            else:
                trace.context["pinn"] = {"z": pinn_z, "mode": pinn_mode, "would_veto": False}
                trace.check("pinn", "pinn_z", "pass", label="PINN z",
                            observed=round(pinn_z, 3), threshold=pinn_thresholds,
                            note=f"mode {pinn_mode}")
        else:
            trace.context["pinn"] = {"z": None, "mode": pinn_mode, "would_veto": False}
            trace.skip("pinn", "pinn_z", label="PINN z", note="no z-score available")

    rejection: list[str] = []
    details: dict = {}
    position = build_position(signal, redis, span_calculator, account, mode=signal.mode,
                              risk_scale=float(_runtime_config.get("risk_scale", 1.0)),
                              rejection_reason=rejection, details=details,
                              trace=trace)
    if position is None:
        record_entry_rejection(
            redis, signal, rejection[0] if rejection else "no_position",
            spot=details.get("spot"), margin_per_lot=details.get("margin_per_lot"),
            lots=details.get("lots"), max_loss_per_lot=details.get("max_loss_per_lot"),
            r_multiple=details.get("r_multiple"), risk_flag=details.get("risk_flag"),
            mark_policy=position_mark_policy(),
            depth_capped=details.get("depth_capped"), detail=trace.to_dict(),
        )
        return
    with _state_lock:
        # Re-read: margin may have moved while SPAN was being called.
        acct_after = get_account(redis)
        new_margin_total = acct_after.margin_used + position.margin_blocked
        if portfolio_margin_exceeded(acct_after, new_margin=position.margin_blocked):
            cap = MAX_PORTFOLIO_MARGIN_PCT * acct_after.capital
            trace.fail("execution", "portfolio_margin_after_trade",
                       "portfolio_margin_exceeded_with_new",
                       label="Portfolio margin after trade",
                       observed=round(new_margin_total, 2), threshold=round(cap, 2),
                       summary=f"Margin after trade ₹{new_margin_total:,.0f} > cap ₹{cap:,.0f}")
            record_entry_rejection(
                redis, signal, "portfolio_margin_exceeded_with_new",
                spot=details.get("spot"),
                margin_per_lot=details.get("margin_per_lot"),
                lots=details.get("lots"),
                max_loss_per_lot=details.get("max_loss_per_lot"),
                r_multiple=details.get("r_multiple"),
                risk_flag=details.get("risk_flag"),
                mark_policy=position_mark_policy(),
                depth_capped=details.get("depth_capped"),
                detail=trace.to_dict(),
            )
            return
        persist_new_position(redis, position)
        trace.outcome = "entry"
        trace.summary = (
            f"Entered {signal.strategy} on {signal.symbol} · {details.get('lots')} lot(s) · "
            f"credit ₹{position.entry_credit:,.0f} · "
            f"max loss/lot ₹{details.get('max_loss_per_lot') or 0:,.0f} · "
            f"R {details.get('r_multiple') or 0:.2f}"
        )
        trace.check("execution", "portfolio_margin", "pass",
                    label="Portfolio margin after trade",
                    observed=round(new_margin_total, 2),
                    threshold=round(MAX_PORTFOLIO_MARGIN_PCT * acct_after.capital, 2))
        trace.check("execution", "persisted", "pass", label="Position persisted",
                    observed=position.position_id)
        trace.context.setdefault("execution", {})["position_id"] = position.position_id
        _record_decision(signal, "entry", spot=details.get("spot"),
                         margin_per_lot=details.get("margin_per_lot"),
                         lots=details.get("lots"),
                         max_loss_per_lot=details.get("max_loss_per_lot"),
                         r_multiple=details.get("r_multiple"),
                         risk_flag=details.get("risk_flag"),
                         mark_policy=position_mark_policy(),
                         depth_capped=details.get("depth_capped"),
                         detail=trace.to_dict())


def drain_signal_queues(redis, span_calculator: SpanCalculator) -> int:
    """Handle at most one queued exit and one queued entry.

    Returns the number handled (0 means the caller should idle). Extracted from
    ``strategy_processor`` so the e2e harness can drain deterministically.
    """
    handled = 0
    try:
        _handle_exit_signal(redis, exit_queue.get_nowait())
        handled += 1
    except queue.Empty:
        pass
    try:
        _handle_entry_signal(redis, span_calculator, entry_queue.get_nowait())
        handled += 1
    except queue.Empty:
        pass
    return handled


def strategy_processor(redis, span_calculator: SpanCalculator):
    while _running:
        if not drain_signal_queues(redis, span_calculator):
            time.sleep(0.5)


def apply_mtm_result(redis, result: PaperPosition) -> bool:
    """Persist one MTM outcome. The write-back of a still-open position only
    happens if it is still in paper:positions:open -- another thread (exit
    signal / manual close) may have closed it while MTM was evaluating."""
    with _state_lock:
        if result.status == "CLOSED":
            return persist_closed_position(redis, result)
        if redis.hget(POSITIONS_OPEN_KEY, result.position_id) is None:
            logger.debug(f"[paper-trading] {result.symbol} | SOURCE position_id={result.position_id} "
                         f"— closed during MTM, not writing back")
            return False
        redis.hset(POSITIONS_OPEN_KEY, mapping={result.position_id: result.to_json()})
        return True


def settle_expired_positions(redis, now: datetime) -> None:
    """Non-blocking validated expiry settlement with retry backoff + state audit."""
    state = _load_settlement_state()
    changed = False
    for position in load_open_positions(redis):
        if not engine.is_past_expiry(position, now):
            continue
        key = f"{now.date().isoformat()}:{position.symbol}:{position.expiry}"
        rec = dict(state.get(key) or {})
        if rec.get("settled"):
            continue
        attempts = int(rec.get("attempts", 0) or 0)
        next_epoch = float(rec.get("next_retry_epoch", 0) or 0)
        if now.timestamp() < next_epoch:
            continue
        result = engine.evaluate_position(position, redis, now=now)
        attempts += 1
        if result is not None and result.status == "CLOSED":
            if apply_mtm_result(redis, result):
                is_fb = result.settlement_source == "LAST_TICK"
                rec.update({
                    "date": now.date().isoformat(), "symbol": position.symbol,
                    "expiry": position.expiry, "attempts": attempts,
                    "settled": True, "settled_at_ist": now.isoformat(),
                    "settlement_source": result.settlement_source,
                    "settlement_asof_ist": now.isoformat(),
                    "settlement_value": result.settlement_value,
                    "is_fallback": is_fb,
                    "alerted": bool(rec.get("alerted", False)),
                })
                if is_fb and not rec["alerted"]:
                    logger.warning("[settlement] LAST_TICK fallback used for %s %s expiry %s value=%s",
                                   position.symbol, position.position_id, position.expiry,
                                   result.settlement_value)
                    rec["alerted"] = True
                state[key] = rec
                changed = True
        else:
            delay = _SETTLEMENT_BACKOFF_S[min(attempts - 1, len(_SETTLEMENT_BACKOFF_S) - 1)]
            rec.update({
                "date": now.date().isoformat(), "symbol": position.symbol,
                "expiry": position.expiry, "attempts": attempts, "settled": False,
                "last_attempt_at_ist": now.isoformat(),
                "next_retry_epoch": now.timestamp() + delay,
                "next_retry_at_ist": (now + timedelta(seconds=delay)).isoformat(),
            })
            state[key] = rec
            changed = True
            logger.debug("[settlement] %s %s not ready — attempt %d, retry in %ds",
                         position.symbol, position.expiry, attempts, delay)
    if changed:
        _save_settlement_state(state)


def close_invalid_structures(redis, now: datetime) -> int:
    """Close any position whose credit exceeds its structural maximum payoff.

    Such a position can only come from non-executable quotes (stale legs) or
    a mispriced model strike; entry guards now prevent it, and this sweep
    removes anything that slipped in before they existed.
    """
    closed = 0
    sched = get_schedule(now, trading_day=True)
    if sched.phase in CAS_WINDOW_PHASES:
        return 0
    for position in load_open_positions(redis):
        max_loss = engine.compute_max_loss(position)
        if max_loss is None or max_loss > 0:
            continue
        from services.common.redis_keys import load_options_live
        options_live = load_options_live(redis, position.symbol, position.expiry)
        result = engine.close_position(position, "INVALID_STRUCTURE",
                                       now=now.timestamp(), options_live=options_live)
        if persist_closed_position(redis, result):
            closed += 1
            logger.error(
                "[paper-trading] Closed INVALID_STRUCTURE %s %s: credit %.0f > "
                "structural width (max_loss %.0f)",
                position.symbol, position.strategy, position.entry_credit, max_loss,
            )
    return closed


def square_off_stale_intraday(redis, now: datetime) -> int:
    """Close intraday positions left open after the session (T5 seam).

    Covers service downtime at 15:15 and the DTE-gate bug: an intraday trade
    must never be carried into the next session.
    """
    closed = 0
    for position in load_open_positions(redis):
        if position.mode != "intraday":
            continue
        from services.common.redis_keys import load_options_live
        options_live = load_options_live(redis, position.symbol, position.expiry)
        result = engine.close_position(position, "SQUARE_OFF",
                                       now=now.timestamp(), options_live=options_live)
        if persist_closed_position(redis, result):
            closed += 1
    return closed


def mtm_once(redis, now: datetime, spot_tracker) -> int:
    """Evaluate every open position once. Returns the number evaluated (T5 seam)."""
    sched = get_schedule(now, trading_day=True)
    phase = sched.phase
    cas_window = phase in CAS_WINDOW_PHASES
    base_open = phase is SessionPhase.OPEN
    if cas_window:
        try:
            settle_expired_positions(redis, now)
        except Exception as e:
            logger.error("[paper-trading] expiry settlement error: %s", e, exc_info=True)
        try:
            square_off_stale_intraday(redis, now)
        except Exception as e:
            logger.error("[paper-trading] stale square-off error: %s", e, exc_info=True)
        if not _cas_mtm_enabled():
            return 0
    elif not base_open:
        try:
            settle_expired_positions(redis, now)
        except Exception as e:
            logger.error("[paper-trading] expiry settlement error: %s", e, exc_info=True)
        try:
            close_invalid_structures(redis, now)
        except Exception as e:
            logger.error("[paper-trading] invalid-structure sweep error: %s", e, exc_info=True)
        try:
            square_off_stale_intraday(redis, now)
        except Exception as e:
            logger.error("[paper-trading] stale square-off error: %s", e, exc_info=True)
        return 0

    if not cas_window:
        try:
            close_invalid_structures(redis, now)
        except Exception as e:
            logger.error("[paper-trading] invalid-structure sweep error: %s", e, exc_info=True)

    move_pct: dict[str, float] = {}
    total_unrealized = 0.0
    evaluated = 0
    positions = load_open_positions(redis)
    today_iso = now.date().isoformat()
    if cas_window:
        positions = [p for p in positions if str(p.expiry)[:10] > today_iso]

    for position in positions:
        if position.symbol not in move_pct:
            spot = engine.read_spot(redis, position.symbol)
            if spot is not None:
                spot_tracker.update(position.symbol, spot, now.timestamp())
            move_pct[position.symbol] = spot_tracker.move_pct(position.symbol)

        result = engine.evaluate_position(
            position, redis, now=now,
            gamma_trap_triggered=engine.check_gamma_trap_proxy(position, move_pct[position.symbol]),
        )
        if result is None:
            continue
        evaluated += 1
        if apply_mtm_result(redis, result) and result.status != "CLOSED":
            total_unrealized += engine.compute_unrealized_pnl(
                result, engine.compute_current_debit(result)
            )

    with _state_lock:
        account = get_account(redis)
        account.unrealized_pnl = total_unrealized
        save_account(redis, account)
    return evaluated


def mtm_engine(redis):
    spot_tracker = engine.SpotMoveTracker()
    while _running:
        mtm_once(redis, datetime.now(), spot_tracker)
        _ping_heartbeat()
        time.sleep(MTM_CYCLE_SECONDS)


def command_listener(redis):
    try:
        redis.xgroup_create(COMMANDS_GROUP, COMMANDS_STREAM, mkstream=True)
    except Exception as e:
        logger.debug("[paper-trading] xgroup_create %s: %s", COMMANDS_GROUP, e)

    while _running:
        try:
            messages = redis.xreadgroup(
                COMMANDS_GROUP, CONSUMER_NAME,
                {COMMANDS_STREAM: ">"}, count=10, block=5000,
            )
        except Exception as e:
            logger.error("[paper-trading] command listener error: %s", e, exc_info=True)
            time.sleep(2)
            continue
        if not messages:
            continue
        entries = messages[0][1] if isinstance(messages, list) and messages else []
        for msg_id, fields in entries:
            try:
                _handle_command(redis, fields)
            except Exception as e:
                logger.exception("[paper-trading] Error handling command %s: %s", msg_id, e)
            finally:
                try:
                    redis.xack(COMMANDS_STREAM, COMMANDS_GROUP, msg_id)
                except Exception as e:
                    logger.debug("[paper-trading] xack command %s: %s", msg_id, e)


def apply_config(overrides: dict) -> None:
    """Apply validated config values to the running service."""
    _runtime_config.update(overrides)
    engine.set_exit_params(
        stop_loss_multiple=overrides.get("stop_loss_multiple"),
        profit_target_pct=overrides.get("profit_target_pct"),
    )


def load_config(redis) -> dict:
    """Read paper:config at startup; ignore (and log) unsupported/invalid keys."""
    valid = {}
    for key, raw in (redis.hgetall(CONFIG_KEY) or {}).items():
        parsed = parse_config_value(key, raw)
        if parsed is None:
            logger.warning("[paper-trading] Ignoring unsupported/invalid config %s=%s (supported: %s)",
                           key, raw, ", ".join(CONFIG_SCHEMA))
            continue
        valid[key] = parsed
    apply_config(valid)
    return valid


def _handle_command(redis, fields: dict) -> None:
    command = fields.get("command", "")
    if command == "close":
        target = fields.get("position_id") or "all"
        with _state_lock:
            for position in load_open_positions(redis):
                if target != "all" and position.position_id != target:
                    continue
                _close_at_market(redis, position, "MANUAL")
    elif command == "pause":
        redis.set("paper:entry_gate", "PAUSED")
        logger.info("[paper-trading] entries PAUSED by operator command")
    elif command == "resume":
        redis.set("paper:entry_gate", "OPEN")
        logger.info("[paper-trading] entries RESUMED by operator command")
    elif command == "reset":
        # Book open positions at market (reason RESET) so the ledger keeps a
        # record, then restore a fresh account.
        with _state_lock:
            for position in load_open_positions(redis):
                _close_at_market(redis, position, "RESET")
            save_account(redis, PaperAccount(trading_day=date.today().isoformat()))
    elif command == "config_set":
        key, value = fields.get("key"), fields.get("value")
        parsed = parse_config_value(key, value) if key else None
        if parsed is None:
            logger.warning("[paper-trading] Rejected config_set %s=%s (supported: %s)",
                           key, value, ", ".join(CONFIG_SCHEMA))
            return
        redis.hset(CONFIG_KEY, mapping={key: value})
        apply_config({key: parsed})


def update_heartbeat(redis) -> None:
    redis.hset("service:registry:paper-trading", mapping={
        "name": "paper-trading",
        "pid": str(os.getpid()),
        "status": "healthy",
        "last_heartbeat": str(time.time()),
        "version": BUILD_LABEL,
        "commit": GIT_COMMIT,
        "dirty": str(GIT_DIRTY),
    })
    redis.expire("service:registry:paper-trading", 120)


def main():
    global _running

    signal.signal(signal.SIGTERM, signal_handler)
    signal.signal(signal.SIGINT, signal_handler)

    redis_url = os.environ.get("REDIS_URL", "redis://localhost:6379")
    redis = RedisProxy(redis_url)
    try:
        redis.get("ping")
        logger.info("[paper-trading] Connected to Redis at %s", redis_url)
        logger.info("[paper-trading] v%s starting", BUILD_LABEL)
    except Exception as e:
        logger.error("[paper-trading] Cannot connect to Redis at %s: %s", redis_url, e, exc_info=True)
        sys.exit(1)

    from services.common.crash_handler import install_crash_handler
    install_crash_handler("paper-trading")

    ledger.init_db()

    TELEGRAM_NOTIFICATIONS.is_production = os.getenv(constant.ENV_PRODUCTION, "0") == "1"
    TELEGRAM_NOTIFICATIONS.is_intraday = True

    instruments = wait_for_instruments(redis)
    span_calculator = SpanCalculator(
        instruments,
        refresher=lambda: try_load_instruments(redis),
        loaded_at=load_instruments_fetched_at(redis),
    )
    load_config(redis)

    if not redis.hgetall(ACCOUNT_KEY):
        save_account(redis, PaperAccount())

    threads = [
        threading.Thread(target=analysis_consumer, args=(redis,), name="analysis-consumer", daemon=True),
        threading.Thread(target=confluence_consumer, args=(redis,), name="confluence-consumer", daemon=True),
        threading.Thread(target=pinn_signal_consumer, args=(redis,), name="pinn-consumer", daemon=True),
        threading.Thread(target=strategy_processor, args=(redis, span_calculator), name="strategy-processor", daemon=True),
        threading.Thread(target=mtm_engine, args=(redis,), name="mtm-engine", daemon=True),
        threading.Thread(target=command_listener, args=(redis,), name="command-listener", daemon=True),
    ]
    for t in threads:
        t.start()

    logger.info("[paper-trading] Started, %d worker threads running", len(threads))

    from lib.logging_util import refresh_level_from_redis

    heartbeat_counter = 0
    while _running:
        update_heartbeat(redis)
        refresh_level_from_redis(redis, "paper-trading")
        time.sleep(30)
        heartbeat_counter += 1
        if heartbeat_counter % 10 == 0:
            gc.collect()

    logger.info("[paper-trading] Shutting down...")
    for t in threads:
        t.join(timeout=5)
    redis.hset("service:registry:paper-trading", mapping={
        "status": "shutdown", "last_heartbeat": str(time.time()),
    })
    redis.close()


if __name__ == "__main__":
    main()
