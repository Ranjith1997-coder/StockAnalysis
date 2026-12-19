import json
import os
import sys
import time as _time
import traceback
import html
import argparse
import uuid
from lib.notification.Notification import TELEGRAM_NOTIFICATIONS, notify_alert
from zoneinfo import ZoneInfo
from datetime import datetime, time, timedelta
import common.constants as constant
import common.shared as shared
from common.Stock import Stock
from common.helperFunctions import *
from common.market_calendar import is_trading_day
from enum import Enum
from time import sleep
from lib.logging_util import get_logger
from lib.market.session import SessionPhase, get_schedule, is_active_phase
logger = get_logger("orchestrator")
from typing import List, Tuple, Optional
from dotenv import load_dotenv
from lib.notification.bot_listener import init_telegram_bot
import threading
from lib.zerodha.pubsub import listen_until_closed
from lib.zerodha.zerodha_connect import KiteConnect
from .post_market_analysis.runner import run_and_summarize_with_data
from .premarket.premarket_report import run_global_cues_report, run_preopen_report
from common.token_registry import TokenRegistry, TokenInfo, TokenType
from lib.intelligence.correlator import Confluence
from lib.intelligence.signal import Signal, Direction, Layer, weight_to_strength
from services.common.redis_proxy import RedisProxy
from services.market_data.signal_publisher import RedisSignalBus
from services.common.stock_loader import (
    load_price_data_from_redis,
    load_sensibull_from_redis,
    load_tick_from_redis,
)
from services.common.metrics import incr_stock, incr_system, set_system, incr_daily
from services.common.cycle_subscriber import CycleSubscriber


def _session_schedule(now=None):
    try:
        return get_schedule(now or datetime.now())
    except Exception as exc:
        logger.error("[session] schedule unavailable — fail-closed: %s", exc)
        return None


def _intraday_session_active(now=None) -> bool:
    sched = _session_schedule(now)
    if sched is None or sched.phase is SessionPhase.UNKNOWN:
        return False
    return bool(sched.is_trading_day and is_active_phase(sched.phase))


def _pre_or_intraday_window(now=None) -> bool:
    sched = _session_schedule(now)
    if sched is None or sched.phase is SessionPhase.UNKNOWN:
        return False
    return bool(sched.is_trading_day and (
        sched.phase is SessionPhase.PRE_OPEN or is_active_phase(sched.phase)
    ))


# ═══════════════════════════════════════════════════════════════════════════
# Layer 1: Global Exception Catcher — sends fatal tracebacks to Telegram
# ═══════════════════════════════════════════════════════════════════════════

def _crash_handler(exc_type, exc_value, exc_tb):
    """Last-resort handler for uncaught exceptions.

    Formats the traceback and fires a high-priority Telegram alert so the
    on-call engineer knows the process died, even at 2 AM.
    """
    if issubclass(exc_type, KeyboardInterrupt):
        sys.__excepthook__(exc_type, exc_value, exc_tb)
        return

    tb_text = "".join(traceback.format_exception(exc_type, exc_value, exc_tb))
    # Truncate to fit Telegram's 4096-char limit with room for the wrapper
    max_tb = 3500
    if len(tb_text) > max_tb:
        tb_text = tb_text[:max_tb] + "\n… (truncated)"

    # Also cap the one-liner summary (exc_value can be huge)
    exc_summary = f"{exc_type.__name__}: {exc_value}"
    if len(exc_summary) > 200:
        exc_summary = exc_summary[:200] + "…"

    # HTML-escape so repr strings like <urllib3.HTTPSConnection object> don't
    # break Telegram's HTML parser (status 400 "Unsupported start tag").
    message = (
        "🚨 <b>FATAL CRASH — Process Died</b>\n\n"
        f"<b>Exception:</b> <code>{html.escape(exc_summary)}</code>\n\n"
        f"<pre>{html.escape(tb_text)}</pre>"
    )

    try:
        TELEGRAM_NOTIFICATIONS.send_notification(
            message, parse_mode="HTML", alert_kind="system", priority="CRITICAL",
            action_required=True, message_type="crash", title="FATAL CRASH")
    except Exception:
        pass  # absolutely must not raise here

    logger.critical("Uncaught exception — crash handler fired", exc_info=(exc_type, exc_value, exc_tb))

sys.excepthook = _crash_handler


# ═══════════════════════════════════════════════════════════════════════════
# Layer 2: Heartbeat — pings healthchecks.io at end of each analysis cycle
# ═══════════════════════════════════════════════════════════════════════════

def _ping_healthcheck():
    """Ping an external dead-man's switch (healthchecks.io) to signal liveness.

    Reads the URL from the HEALTHCHECK_URL env var.  If the variable is
    unset or the request fails, the trading loop is *never* disrupted.
    """
    url = os.getenv("HEALTHCHECK_URL")
    if not url:
        return
    try:
        import requests
        requests.get(url, timeout=5)
    except Exception:
        logger.debug("Healthcheck ping failed (non-fatal)")


# ═══════════════════════════════════════════════════════════════════════════
# Layer 3: Zombie Data Watchdog — detects stale live-options data
# ═══════════════════════════════════════════════════════════════════════════

_stale_alerts_sent = set()  # tracks symbols already alerted this session
_stale_alerts_lock  = threading.Lock()  # guards check-then-add on _stale_alerts_sent

def check_data_freshness(stock, stale_threshold_sec=120):
    """Check that live options data has been updated recently.

    Only fires during market hours on trading days.  If
    ``stock.options_aggregate['last_updated']`` is older than
    *stale_threshold_sec* seconds, sends a one-time Telegram warning.

    Returns:
        True  — data is fresh or check was skipped (outside market hours)
        False — stale data detected and alert sent
    """
    now = datetime.now()

    # Gate 1: only during active session (OPEN + CAS/FNO extended)
    if not _intraday_session_active(now):
        return True

    # Gate 2: only on trading days
    try:
        from common.market_calendar import is_trading_day
        if not is_trading_day(now.date()):
            return True
    except Exception:
        pass  # fail-open — assume trading day

    # Gate 3: check the timestamp — prefer Redis (market-data service snapshot)
    last_updated = None
    try:
        last_val = redis_proxy.hget(f"data:options_agg:{stock.stock_symbol}", "last_updated")
        if last_val:
            last_updated = float(last_val)
    except Exception:
        pass
    if last_updated is None:
        # Fallback: in-memory options_aggregate
        options_agg = getattr(stock, "options_aggregate", None)
        if not options_agg:
            return True  # no options tracking for this stock — nothing to check
        last_updated = options_agg.get("last_updated")
        if not last_updated:
            return True  # field not populated yet (0.0 = never written)

    if isinstance(last_updated, (int, float)):
        age = now.timestamp() - last_updated
    elif hasattr(last_updated, "timestamp"):
        # datetime-like object
        age = now.timestamp() - last_updated.timestamp()
    else:
        return True  # unknown format — skip

    if age > stale_threshold_sec:
        symbol = getattr(stock, "stock_symbol", "UNKNOWN")
        with _stale_alerts_lock:
            if symbol in _stale_alerts_sent:
                return False
            _stale_alerts_sent.add(symbol)
        # Build and send the alert outside the lock so we never hold a lock over I/O
        msg = (
            f"⚠️ <b>STALE DATA — {symbol}</b>\n\n"
            f"options_aggregate last updated <b>{int(age)}s ago</b> "
            f"(threshold: {stale_threshold_sec}s).\n"
            f"WebSocket may have dropped silently."
        )
        try:
            TELEGRAM_NOTIFICATIONS.send_notification(
                msg, parse_mode="HTML", symbol=symbol, alert_kind="system",
                priority="HIGH", action_required=True, message_type="stale_data",
                title="STALE DATA")
            incr_stock(symbol, "alerts_stale_data")
            incr_system("stale_stocks_count")
        except Exception:
            pass
        logger.warning(f"Stale data detected for {symbol}: {int(age)}s old")
        return False

    return True

class Trend (Enum):
    BULLISH = "BULLISH"
    BEARISH = "BEARISH"
    NEUTRAL = "NEUTRAL"

PRODUCTION = False
DEV_NOTIFY = False      # True = send Telegram alerts even in dev mode (DEV_NOTIFY=1)
ENABLE_ZERODHA_DERIVATIVES = False
ENABLE_ZERODHA_API = False
ENABLE_TELEGRAM_BOT = False
ENABLE_POST_MARKET = False
ENABLE_LIVE_OPTIONS = False
LIVE_OPTIONS_ONLY   = False   # When True: skip all regular analysis, run live options engine only
ENABLE_INTELLIGENCE = False   # When True: RedisSignalBus + morning bias + LiveStockEngine
redis_proxy: Optional[RedisProxy] = None
cycle_subscriber: Optional[CycleSubscriber] = None

class MonitorResult(Enum):
    SUCCESS = 0
    NO_DATA = 1
    ERROR = 2

def process_monitor_results(results):
    for result, trend_found, message in results:
        shared.app_ctx.monitor_result_counts[result.name] = \
            shared.app_ctx.monitor_result_counts.get(result.name, 0) + 1
        if result == MonitorResult.NO_DATA:
            if message:
                logger.warning(message)
        elif result == MonitorResult.ERROR:
            shared.app_ctx.error_count += 1
            logger.error(f"Error during monitoring: {message}")
        elif trend_found:
            logger.info(f"Trend found: \n{message}")

def _register_base_tokens():
    """Register all equity, index, commodity, and global index tokens in the token registry."""
    registry = shared.app_ctx.token_registry
    if registry is None:
        return

    for token, stock in shared.app_ctx.stock_token_obj_dict.items():
        registry.register(TokenInfo(
            token=token, token_type=TokenType.EQUITY,
            parent_symbol=stock.stock_symbol, tradingsymbol=stock.stock_symbol
        ))
        registry.set_parent_object(stock.stock_symbol, stock)

    for token, index in shared.app_ctx.index_token_obj_dict.items():
        registry.register(TokenInfo(
            token=token, token_type=TokenType.INDEX,
            parent_symbol=index.stock_symbol, tradingsymbol=index.stock_symbol
        ))
        registry.set_parent_object(index.stock_symbol, index)

    for token, commodity in shared.app_ctx.commodity_token_obj_dict.items():
        registry.register(TokenInfo(
            token=token, token_type=TokenType.COMMODITY,
            parent_symbol=commodity.stock_symbol, tradingsymbol=commodity.stock_symbol
        ))
        registry.set_parent_object(commodity.stock_symbol, commodity)

    for token, gi in shared.app_ctx.global_indices_token_obj_dict.items():
        registry.register(TokenInfo(
            token=token, token_type=TokenType.GLOBAL_INDEX,
            parent_symbol=gi.stock_symbol, tradingsymbol=gi.stock_symbol
        ))
        registry.set_parent_object(gi.stock_symbol, gi)

    stats = registry.get_stats()
    logger.info(f"Token registry initialized: {stats}")


def _register_option_and_future_tokens(parent_symbol, options_df, futures_df, token_type_parent=TokenType.EQUITY):
    """Register option and futures instrument tokens for a symbol in the token registry."""
    registry = shared.app_ctx.token_registry
    if registry is None:
        return

    # Register option tokens
    if options_df is not None and not options_df.empty:
        for _, row in options_df.iterrows():
            registry.register(TokenInfo(
                token=int(row['instrument_token']),
                token_type=TokenType.OPTION,
                parent_symbol=parent_symbol,
                tradingsymbol=row['tradingsymbol'],
                strike=float(row['strike']),
                option_type=row['instrument_type'],  # CE or PE
                expiry=row['expiry'],
            ))

    # Register futures tokens
    if futures_df is not None and not futures_df.empty:
        for _, row in futures_df.iterrows():
            registry.register(TokenInfo(
                token=int(row['instrument_token']),
                token_type=TokenType.FUTURE,
                parent_symbol=parent_symbol,
                tradingsymbol=row['tradingsymbol'],
                expiry=row['expiry'],
            ))

    # Auto-detect strike gap for options
    if options_df is not None and not options_df.empty:
        strikes = sorted(options_df['strike'].unique())
        if len(strikes) >= 2:
            gap = strikes[1] - strikes[0]
            registry.set_strike_gap(parent_symbol, gap)
            logger.info(f"Strike gap for {parent_symbol}: {gap}")


def update_zerodha_option_chain(stockName = None, indexName = None):

    kc = KiteConnect(constant.DUMMY_API_KEY_ZERODHA)
    all_instruments_df = pd.DataFrame(kc.instruments())
    all_options_df = all_instruments_df[all_instruments_df['segment'].isin(['NFO-OPT', 'BFO-OPT'])]
    all_futures_df = all_instruments_df[all_instruments_df['segment'].isin(['NFO-FUT', 'BFO-FUT'])]
    count = 0
    for stock in shared.app_ctx.stock_token_obj_dict.values():
        if not PRODUCTION and constant.NO_OF_STOCKS != -1 and count >= constant.NO_OF_STOCKS:
            break
        if stockName and stock.stock_symbol != stockName:
            continue
        zerodha_ctx = stock.zerodha_ctx
        # Fetch options data for the stock
        stock_options = all_options_df[all_options_df['name'] == stock.stock_symbol]
        stock_options = stock_options[['instrument_token', 'tradingsymbol', 'expiry', 'strike', 'instrument_type']]
        # Fetch futures data for the stock
        stock_futures = all_futures_df[all_futures_df['name'] == stock.stock_symbol]
        stock_futures = stock_futures[['instrument_token', 'tradingsymbol', 'expiry', 'instrument_type']]

        expiry_dates = sorted(stock_options['expiry'].unique())
        if not expiry_dates:
            logger.warning(f"No expiry dates found for stock {stock.stock_symbol}")
            continue

        zerodha_ctx["option_chain"]["current"] = stock_options[stock_options['expiry'] == expiry_dates[0]]
        zerodha_ctx["futures_mdata"]["current"] = stock_futures[stock_futures['expiry'] == expiry_dates[0]]
        if len(expiry_dates) > 1:
            zerodha_ctx["option_chain"]["next"] = stock_options[stock_options['expiry'] == expiry_dates[1]]
            zerodha_ctx["futures_mdata"]["next"] = stock_futures[stock_futures['expiry'] == expiry_dates[1]]
        else:
            logger.info(f"stock {stock.stock_symbol} next expiry not available")
            zerodha_ctx["option_chain"]["next"] = pd.DataFrame()

        # Register option and futures tokens in the registry (current expiry only for live ticks)
        current_options = stock_options[stock_options['expiry'] == expiry_dates[0]]
        current_futures = stock_futures[stock_futures['expiry'] == expiry_dates[0]]
        _register_option_and_future_tokens(stock.stock_symbol, current_options, current_futures)

        logger.info(f"stock {stock.stock_symbol} zerodha_ctx updated")
        count += 1

    count = 0
    for index in  shared.app_ctx.index_token_obj_dict.values():
        if not PRODUCTION and constant.NO_OF_INDEX != -1 and count >= constant.NO_OF_INDEX:
            break
        if (index.stock_symbol in constant.INDEX_ANALYSIS_EXCLUDE) or (indexName and index.stock_symbol != indexName):
            continue

        zerodha_ctx = index.zerodha_ctx
        # Fetch options data for the index
        index_options = all_options_df[all_options_df['name'] == index.stock_symbol]
        index_options = index_options[['instrument_token', 'tradingsymbol', 'expiry', 'strike', 'instrument_type']]
        # Fetch futures data for the index
        index_futures = all_futures_df[all_futures_df['name'] == index.stock_symbol]
        index_futures = index_futures[['instrument_token', 'tradingsymbol', 'expiry', 'instrument_type']]

        expiry_dates = sorted(index_options['expiry'].unique())

        if not expiry_dates:
            logger.warning(f"No expiry dates found for index {index.stock_symbol}")
            continue

        # expiry_dates is already sorted; [0] = nearest weekly, [1] = next weekly
        # Previously this filtered to monthly only — now we keep weekly expiries
        # since weekly options have the highest liquidity and OI for intraday trading

        logger.info(f"Index {index.stock_symbol} available expiries: {expiry_dates}")
        logger.info(f"Index {index.stock_symbol} selected current expiry: {expiry_dates[0]}, "
                     f"options count: {len(index_options[index_options['expiry'] == expiry_dates[0]])}")

        zerodha_ctx["option_chain"]["current"] = index_options[index_options['expiry'] == expiry_dates[0]]
        if len(expiry_dates) > 1:
            zerodha_ctx["option_chain"]["next"] = index_options[index_options['expiry'] == expiry_dates[1]]
        else:
            logger.info(f"Index {index.stock_symbol} next expiry not available")
            zerodha_ctx["option_chain"]["next"] = pd.DataFrame()

        # Futures may have different expiry cadence than options (e.g. SENSEX: weekly options,
        # monthly futures) — use futures' own nearest expiry dates instead of option expiry dates.
        futures_expiry_dates = sorted(index_futures['expiry'].unique())
        if futures_expiry_dates:
            zerodha_ctx["futures_mdata"]["current"] = index_futures[index_futures['expiry'] == futures_expiry_dates[0]]
            zerodha_ctx["futures_mdata"]["next"] = index_futures[index_futures['expiry'] == futures_expiry_dates[1]] if len(futures_expiry_dates) > 1 else pd.DataFrame()
        else:
            zerodha_ctx["futures_mdata"]["current"] = pd.DataFrame()
            zerodha_ctx["futures_mdata"]["next"] = pd.DataFrame()
            logger.warning(f"No futures found for index {index.stock_symbol}")

        # Register option and futures tokens in the registry (current expiry only for live ticks)
        current_options = index_options[index_options['expiry'] == expiry_dates[0]]
        current_futures = index_futures[index_futures['expiry'] == expiry_dates[0]]
        _register_option_and_future_tokens(index.stock_symbol, current_options, current_futures, TokenType.INDEX)

        # Populate stockExpires from the first index that has valid expiry dates.
        # This seeds _get_current_expiry() used by futures tick routing.
        if not shared.app_ctx.stockExpires and expiry_dates:
            shared.app_ctx.stockExpires = [str(e) for e in expiry_dates]
            logger.info(f"stockExpires seeded from {index.stock_symbol}: {shared.app_ctx.stockExpires[:2]}")

        logger.info(f"Index {index.stock_symbol} zerodha_ctx updated")

    # Log final registry stats
    if shared.app_ctx.token_registry:
        stats = shared.app_ctx.token_registry.get_stats()
        logger.info(f"Token registry after option chain update: {stats}")


def create_stock_and_index_objects(stockName = None, indexName = None, commodityName = None, globalIndexName = None):
    def is_before_market_open():
        now = datetime.now()
        return now.weekday() < 5 and now.time() < time(9, 15)
    
    stock_list, index_list, commodity_list, global_indices_list = get_stock_objects_from_json()

    count = 0
    yfinanceIndexSymbols = []
    for index in index_list:
        if not PRODUCTION and constant.NO_OF_INDEX != -1 and count >= constant.NO_OF_INDEX:
            break
        if indexName and index["tradingsymbol"] != indexName:
            continue
        
        yfinanceIndexSymbols.append(index["yfinancetradingsymbol"]) 

        ticker = Stock(index["name"], index["tradingsymbol"], yfinanceSymbol=index["yfinancetradingsymbol"], is_index=True)
        shared.app_ctx.index_token_obj_dict[index["instrument_token"]] = ticker
        shared.app_ctx.index_list.append(index["tradingsymbol"])
        count += 1

    count = 0
    yfinanceSymbols = []
    for stock in stock_list:
        if not PRODUCTION and constant.NO_OF_STOCKS != -1 and count >= constant.NO_OF_STOCKS:
            break
        if stockName and stock["tradingsymbol"] != stockName:
            continue
        yfinanceSymbols.append(stock["tradingsymbol"]+".NS") 
        ticker = Stock(stock["name"], stock["tradingsymbol"])
        shared.app_ctx.stock_token_obj_dict[stock["instrument_token"]] = ticker
        shared.app_ctx.stocks_list.append(stock["tradingsymbol"])
        count += 1
    
    # Create commodity objects
    count = 0
    yfinanceCommoditySymbols = []
    for commodity in commodity_list:
        if commodityName and commodity["tradingsymbol"] != commodityName:
            continue
        
        yfinanceCommoditySymbols.append(commodity["yfinancetradingsymbol"]) 

        ticker = Stock(commodity["name"], commodity["tradingsymbol"], yfinanceSymbol=commodity["yfinancetradingsymbol"], is_index=True)
        shared.app_ctx.commodity_token_obj_dict[commodity["instrument_token"]] = ticker
        shared.app_ctx.commodity_list.append(commodity["tradingsymbol"])
        count += 1

    # Create global indices objects
    count = 0
    yfinanceGlobalIndicesSymbols = []
    for global_index in global_indices_list:
        if globalIndexName and global_index["tradingsymbol"] != globalIndexName:
            continue
        
        yfinanceGlobalIndicesSymbols.append(global_index["yfinancetradingsymbol"]) 
        
        ticker = Stock(global_index["name"], global_index["tradingsymbol"], yfinanceSymbol=global_index["yfinancetradingsymbol"], is_index=True)
        shared.app_ctx.global_indices_token_obj_dict[global_index["instrument_token"]] = ticker
        shared.app_ctx.global_indices_list.append(global_index["tradingsymbol"])
        count += 1

    # Data is loaded from Redis by _load_initial_data_from_redis() after init.

def _convert_stream_result(fields: dict, stock_obj) -> Tuple[MonitorResult, bool, Optional[str]]:
    """Convert a stream result dict to the standard tuple format + side effects.
    
    Side effects performed:
    - Updates stock_obj.analysis from result (for reporting/intelligence)
    - Adds to 52-week lists if applicable
    - Sends Telegram notification if trend found

    Signal emission for INTRADAY/POSITIONAL layers happens directly in the
    analysis-engine worker process now (services/analysis_engine/main.py
    wires a RedisSignalBus at startup), not here — this function used to
    reconstruct and re-emit signals as a workaround for that being broken.
    """
    result_str = fields.get("result", "ERROR")
    trend_found = fields.get("trend_found", "false").lower() == "true"
    message = fields.get("message", "")

    monitor_result = {
        "SUCCESS": MonitorResult.SUCCESS,
        "NO_DATA": MonitorResult.NO_DATA,
        "ERROR": MonitorResult.ERROR,
    }.get(result_str, MonitorResult.ERROR)

    analysis_json = fields.get("analysis_json", "{}")
    try:
        stock_obj.analysis = json.loads(analysis_json)
    except Exception:
        stock_obj.analysis = {"BULLISH": {}, "BEARISH": {}, "NEUTRAL": {}, "NoOfTrends": 0}

    is_52w_high = fields.get("is_52w_high", "false").lower() == "true"
    is_52w_low = fields.get("is_52w_low", "false").lower() == "true"
    if is_52w_high:
        shared.ticker_52_week_high_list.append(stock_obj)
    if is_52w_low:
        shared.ticker_52_week_low_list.append(stock_obj)

    if trend_found and message:
        _send_trend_notification(stock_obj, message)

    return (monitor_result, trend_found, message if trend_found else None)


# ── Alert cooldown / dedup ─────────────────────────────────────────────────
# Prevents the same stock from spamming notifications every 5-min cycle.
# Three tiers:
#   1. PANIC_MODE alerts  → 30-min cooldown per symbol
#   2. RANGE_BOUND_SETUP (Iron Condor) → once per day per symbol
#   3. All other trend alerts → 15-min cooldown per symbol

TREND_COOLDOWN_SEC = 900       # 15 min — general trend alerts
PANIC_COOLDOWN_SEC = 1800      # 30 min — PANIC_MODE alerts


def _has_analysis(stock_obj, sentiment: str, key: str) -> bool:
    """Check if a specific analysis key exists in the stock's analysis dict."""
    return bool(stock_obj.analysis.get(sentiment, {}).get(key))


def _is_panic_alert(stock_obj) -> bool:
    """Check if this trend alert contains a PANIC_MODE signal."""
    return (
        _has_analysis(stock_obj, "BULLISH", "PANIC_MODE")
        or _has_analysis(stock_obj, "BEARISH", "PANIC_MODE")
    )


def _is_range_bound_alert(stock_obj) -> bool:
    """Check if this trend alert is a RANGE_BOUND_SETUP (Iron Condor/Strangle)."""
    return _has_analysis(stock_obj, "NEUTRAL", "RANGE_BOUND_SETUP")


def _alert_meta(stock_obj) -> dict:
    """Structured fields for the dashboard alert chips (score/setup/direction)."""
    meta: dict = {}
    score_result = stock_obj.analysis.get("ScoreResult")
    if score_result is not None:
        try:
            meta["score"] = float(score_result.total_score)
            meta["level"] = score_result.priority.name
            meta["direction"] = score_result.dominant_sentiment
            for attr_key, meta_key in (("confidence_pct", "conviction_pct"),
                                       ("signal_alignment", "alignment"),
                                       ("base_score", "base_score"),
                                       ("alignment_bonus", "alignment_bonus")):
                val = getattr(score_result, attr_key, None)
                if val is not None:
                    meta[meta_key] = val
        except (AttributeError, TypeError, ValueError) as exc:
            logger.debug(f"[alert_meta] score fields unavailable for {stock_obj.stock_symbol}: {exc}")
    neutral = stock_obj.analysis.get("NEUTRAL", {}) or {}
    for key in ("GAMMA_TRAP", "SKEW_FADE_SETUP", "RANGE_BOUND_SETUP", "OI_WALL", "GEX_WALL"):
        if key in neutral:
            meta["setup"] = key
            break
    setup_key = meta.get("setup")
    if setup_key == "RANGE_BOUND_SETUP":
        meta["direction"] = "NEUTRAL"
    elif setup_key in ("GAMMA_TRAP", "SKEW_FADE_SETUP"):
        raw_setup = neutral.get(setup_key)
        if isinstance(raw_setup, dict):
            setup_dir = raw_setup.get("direction") or raw_setup.get("fade_direction")
            if setup_dir:
                meta["direction"] = str(setup_dir).upper()
    if "direction" not in meta:
        if stock_obj.analysis.get("BULLISH"):
            meta["direction"] = "BULLISH"
        elif stock_obj.analysis.get("BEARISH"):
            meta["direction"] = "BEARISH"
        else:
            meta["direction"] = "NEUTRAL"
    if "level" not in meta:
        meta["level"] = "HIGH" if meta.get("setup") else "MEDIUM"
    return meta


def _send_trend_notification(stock_obj, message: str):
    """Send a trend notification with per-symbol cooldown / dedup.

    - PANIC_MODE: 30-min cooldown (Redis key with TTL)
    - RANGE_BOUND_SETUP: once per day (Redis key with TTL until midnight)
    - All others: 15-min cooldown (Redis key with TTL)

    If the cooldown is active, the alert is silently suppressed and a counter
    is incremented instead. The trend_found flag is NOT affected — the analysis
    still feeds into reporting, SignalBus, and intelligence pipelines.
    """
    symbol = stock_obj.stock_symbol

    try:
        from datetime import datetime as _dt

        if _is_panic_alert(stock_obj):
            cooldown_key = f"alert_cooldown:panic:{symbol}"
            ttl = PANIC_COOLDOWN_SEC
        elif _is_range_bound_alert(stock_obj):
            # Once per day: key expires at end of trading day
            now = _dt.now()
            end_of_day = now.replace(hour=16, minute=0, second=0, microsecond=0)
            if end_of_day <= now:
                end_of_day = end_of_day + timedelta(days=1)
            ttl = int((end_of_day - now).total_seconds())
            cooldown_key = f"alert_cooldown:range_bound:{symbol}"
        else:
            cooldown_key = f"alert_cooldown:trend:{symbol}"
            ttl = TREND_COOLDOWN_SEC

        if redis_proxy is not None:
            acquired = redis_proxy.set_with_ttl(cooldown_key, "1", ex=ttl, nx=True)
            if not acquired:
                logger.debug(
                    f"[cooldown] Suppressing alert for {symbol} "
                    f"(key={cooldown_key}, ttl={ttl}s)"
                )
                incr_stock(symbol, "alerts_suppressed")
                incr_system("alerts_suppressed")
                incr_daily("alerts_suppressed")
                return
    except Exception as e:
        logger.debug(f"[cooldown] Redis check failed for {symbol}: {e} — sending anyway")

    meta = _alert_meta(stock_obj)
    kind = "positional" if not TELEGRAM_NOTIFICATIONS.is_intraday else "intraday"
    TELEGRAM_NOTIFICATIONS.send_notification(
        message, parse_mode="HTML", symbol=symbol, alert_kind=kind,
        priority=meta.get("level"), meta=meta,
    )
    incr_stock(symbol, "alerts_trend")
    incr_system("trends_found")
    incr_daily("trends_found")


def _time_to_next_5min_bar() -> int:
    """Seconds remaining until the next 5-minute bar boundary."""
    now = datetime.now()
    seconds_into_bar = now.second + (now.minute % 5) * 60
    return constant.INTRADAY_SLEEP_TIME - seconds_into_bar


def _analysis_collection_deadline(reporting_buffer: int = 15) -> float:
    """Compute the wall-clock deadline for collecting analysis results.

    Uses the time remaining until the next 5-min bar (intraday mode) or
    a generous fixed budget (positional mode, which runs once).

    Args:
        reporting_buffer: Seconds reserved for reporting + healthcheck after
                          collection completes.  Default 15s.

    Returns:
        Unix timestamp (time.time() + seconds) at which collection should stop.
    """
    if shared.app_ctx.mode == shared.Mode.POSITIONAL:
        return _time.time() + 180  # 3 min for positional (single run, no next-bar pressure)
    budget = _time_to_next_5min_bar() - reporting_buffer
    return _time.time() + max(60, budget)


def _publish_options_snapshot(index_objs: list) -> None:
    """Publish live options tick snapshot to Redis for GEX analyser in workers.

    For each index in LIVE_OPTIONS_INDICES, serialises the orchestrator's in-memory
    options_live (WS2 + Sensibull greeks) to a Redis hash so stateless analysis
    workers can run GEXAnalyser.  Uses DELETE + HSET to remove stale strikes
    from WS2 re-centering.
    """
    for idx in index_objs:
        if idx.stock_symbol not in constant.LIVE_OPTIONS_INDICES:
            continue
        ts = idx._tick_store
        if not ts.options_live:
            continue

        mapping = {}
        for strike, sides in ts.options_live.items():
            strike_key = str(float(strike))
            for opt_type in ("CE", "PE"):
                tick = sides.get(opt_type)
                if tick:
                    mapping[f"{strike_key}_{opt_type}"] = json.dumps(tick, default=str)

        if not mapping:
            continue

        key = f"data:options_live:{idx.stock_symbol}"
        redis_proxy.delete(key)
        redis_proxy.hset(key, mapping=mapping)

    n_indices = sum(1 for i in index_objs if i.stock_symbol in constant.LIVE_OPTIONS_INDICES)
    logger.debug(f"[stream] Published options_live snapshot for {n_indices} indices")


def _dispatch_and_collect_stream(
    stock_objs: list, index_objs: list
) -> List[Tuple[MonitorResult, bool, Optional[str]]]:
    """Dispatch analysis jobs to Redis Stream, collect results by cycle_id.

    Uses a dynamic deadline based on the next 5-min bar (intraday) or a
    generous fixed budget (positional).  Results from a different cycle_id
    (e.g. late stragglers from a previous cycle) are acked and discarded.
    """
    cycle_id = (
        f"{datetime.now().strftime('%Y-%m-%d')}-{shared.app_ctx.intraday_cycle_count}"
    )
    mode_str = (
        "positional"
        if shared.app_ctx.mode == shared.Mode.POSITIONAL
        else "intraday"
    )

    redis_proxy.hset("orchestrator:state", mapping={
        "mode": mode_str,
        "cycle_id": cycle_id,
        "last_cycle_time": str(_time.time()),
    })

    # options_live snapshot is now published by the market-data service every 1 second

    jobs = []
    for obj in index_objs + stock_objs:
        job_id = uuid.uuid4().hex[:8]
        jobs.append((job_id, obj))
        redis_proxy.xadd(constant.ANALYSIS_JOBS_STREAM, {
            "job_id": job_id,
            "cycle_id": cycle_id,
            "symbol": obj.stock_symbol,
            "is_index": str(obj.is_index).lower(),
            "mode": mode_str,
        }, maxlen=500)

    logger.info(f"[stream] Dispatched {len(jobs)} analysis jobs (cycle={cycle_id})")
    incr_system("total_jobs_dispatched", len(jobs))

    expected = len(jobs)
    job_ids = {jid for jid, _ in jobs}
    results_by_job = {}
    deadline = _analysis_collection_deadline()

    while len(results_by_job) < expected and _time.time() < deadline:
        remaining_ms = int((deadline - _time.time()) * 1000)
        block_ms = min(remaining_ms, 5000)
        if block_ms <= 0:
            break

        try:
            messages = redis_proxy.xreadgroup(
                constant.ANALYSIS_RESULTS_GROUP,
                "prod-1",
                {constant.ANALYSIS_RESULTS_STREAM: ">"},
                count=expected - len(results_by_job),
                block=block_ms,
            )
        except Exception as e:
            logger.error(f"[stream] xreadgroup error: {e}")
            sleep(1)
            continue

        if not messages:
            continue

        entries = messages[0][1] if isinstance(messages, list) and messages else []
        for msg_id, fields in entries:
            result_cycle = fields.get("cycle_id", "")
            if result_cycle != cycle_id:
                logger.debug(
                    f"[stream] Discarding stale result for {fields.get('symbol', '?')} "
                    f"(cycle={result_cycle}, current={cycle_id})"
                )
            else:
                jid = fields.get("job_id", "")
                if jid in job_ids:
                    results_by_job[jid] = fields
            try:
                redis_proxy.xack(constant.ANALYSIS_RESULTS_STREAM, constant.ANALYSIS_RESULTS_GROUP, msg_id)
            except Exception:
                pass

    results = []
    for job_id, obj in jobs:
        fields = results_by_job.get(job_id)
        if fields is None:
            logger.warning(f"[stream] No result for {obj.stock_symbol} (job={job_id}) — timeout")
            results.append((MonitorResult.ERROR, False, "stream_timeout"))
        else:
            results.append(_convert_stream_result(fields, obj))

    missing = expected - len(results_by_job)
    if missing > 0:
        logger.warning(f"[stream] {missing}/{expected} jobs timed out for cycle={cycle_id}")

    completed = len(results_by_job)
    logger.info(f"[stream] Collected {completed}/{expected} results for cycle={cycle_id}")

    incr_system("total_jobs_completed", completed)
    set_system(
        intraday_cycle_count=str(shared.app_ctx.intraday_cycle_count),
        last_cycle_age_s="0",
        last_cycle_time=str(_time.time()),
    )
    return results


def fetch_and_analyze_stocks() -> List[Tuple[MonitorResult, bool, Optional[str]]]:
    from lib.logging_util import refresh_level_from_redis
    refresh_level_from_redis(redis_proxy, "orchestrator")
    logger.info("Fetching and analyzing data for all stocks")

    stock_objs = list(shared.app_ctx.stock_token_obj_dict.values())
    index_objs = list(shared.app_ctx.index_token_obj_dict.values())
    commodity_objs = list(shared.app_ctx.commodity_token_obj_dict.values())
    global_indices_objs = list(shared.app_ctx.global_indices_token_obj_dict.values())

    load_price_data_from_redis(
        redis_proxy, stock_objs, index_objs,
        commodity_objs, global_indices_objs,
    )

    # Load live tick data from market-data service's Redis snapshots
    # (data:tick:*, data:options_agg:*) so update_latest_data() has real-time prices
    for obj in stock_objs + index_objs:
        try:
            load_tick_from_redis(redis_proxy, obj)
        except Exception:
            pass

    for obj in stock_objs + index_objs + commodity_objs + global_indices_objs:
        try:
            obj.update_latest_data()
        except Exception as e:
            logger.debug(f"[cycle] update_latest_data failed for {obj.stock_symbol}: {e}")

    n_with_ltp = sum(1 for o in index_objs if o.ltp is not None)
    logger.info(f"[cycle] update_latest_data: {n_with_ltp}/{len(index_objs)} indices have ltp")

    return _dispatch_and_collect_stream(stock_objs, index_objs)

def get_top_gainers_and_losers(stock_objs):
    """
    Returns the top 5 gainers and top 5 losers based on percentage change in stock prices.

    Args:
        stock_objs (list): List of Stock objects with price data.

    Returns:
        Tuple[List[Tuple[str, float]], List[Tuple[str, float]]]: 
            - List of top 5 gainers as tuples of (stock symbol, percentage gain).
            - List of top 5 losers as tuples of (stock symbol, percentage loss).
    """
    gainers = []
    losers = []

    for _ , stock in stock_objs.items():
        try:
            if stock.ltp is None or stock.ltp_change_perc is None:
                continue
            if stock.ltp_change_perc > 0:
                gainers.append((stock.stock_symbol, stock.ltp_change_perc))
            else:
                losers.append((stock.stock_symbol, stock.ltp_change_perc))
        except Exception as e:
            logger.error(f"Error calculating percentage change for {stock.stock_symbol}: {e}")

    # Sort gainers and losers by percentage change
    gainers.sort(key=lambda x: x[1], reverse=True)
    losers.sort(key=lambda x: x[1])

    # Return top 5 gainers and top 5 losers
    return gainers[:5], losers[:5]

def generate_top_gainers_and_losers_report(gainers, losers):
    """
    Generates an HTML-formatted report with top gainers and top losers.
    """
    report = "\U0001F4C8 <b>Top Gainers</b>\n"
    for i, (stock, change_percent) in enumerate(gainers):
        report += f"  \U0001F7E2 {i+1}. <b>{stock}</b>: <code>{change_percent:+.2f}%</code>\n"

    report += "\n\U0001F4C9 <b>Top Losers</b>\n"
    for i, (stock, change_percent) in enumerate(losers):
        report += f"  \U0001F534 {i+1}. <b>{stock}</b>: <code>{change_percent:.2f}%</code>\n"

    return report

def report_top_gainers_and_losers():
    top_gainers , top_losers = get_top_gainers_and_losers(shared.app_ctx.stock_token_obj_dict)
    report = generate_top_gainers_and_losers_report(top_gainers, top_losers)
    TELEGRAM_NOTIFICATIONS.send_notification(report, parse_mode="HTML")
    logger.info(f"EOD Report\n {report}")
    return report

def _format_paper_trading_section() -> str:
    """Read paper trading state from Redis and return a formatted section.

    Returns empty string if no positions are open or paper service is not running."""
    try:
        import json
        positions_raw = redis_proxy.hgetall("paper:positions:open") or {}
        if not positions_raw:
            return ""
        account = redis_proxy.hgetall("paper:account") or {}
        used = float(account.get("margin_used", 0))
        cap = float(account.get("capital", 1000000))
        realized = float(account.get("realized_pnl", 0))
        unrealized = float(account.get("unrealized_pnl", 0))
        total_pnl = realized + unrealized
        used_pct = (used / cap * 100) if cap > 0 else 0.0
        pnl_pct = (total_pnl / cap * 100) if cap > 0 else 0.0

        pnl_icon = "\U0001F7E2" if total_pnl >= 0 else "\U0001F534"
        lines = ["\n── \U0001F4CA <b>Paper Trading</b> ──"]
        lines.append(
            "   %d pos | P&L: %s \u20B9%+.0f (%+.1f%%) | Margin: \u20B9%s/%s (%d%%)" % (
                len(positions_raw), pnl_icon, total_pnl, pnl_pct,
                _format_inr(used), _format_inr(cap), int(used_pct),
            )
        )
        for pid, raw in positions_raw.items():
            pos = json.loads(raw)
            symbol = pos.get("symbol", "?")
            strategy = pos.get("strategy", "?")
            direction = pos.get("direction", "?")
            entry_credit = pos.get("entry_credit", 0)
            legs = pos.get("legs", [])

            pnl = _compute_position_pnl(pos)
            pos_icon = "\U0001F7E2" if pnl >= 0 else "\U0001F534"

            lines.append(
                "  %s <b>%s</b> %s %s | Cr:\u20B9%.0f P&L:%s\u20B9%+.0f" % (
                    pos_icon, symbol, strategy, direction,
                    entry_credit, pos_icon, pnl,
                )
            )
            lines.append("   %s" % _fmt_legs_compact(legs))
        return "\n".join(lines)
    except Exception:
        return ""


def _compute_position_pnl(pos: dict) -> float:
    """Compute unrealized P&L from position leg data."""
    legs = pos.get("legs", [])
    if not legs:
        return 0.0
    entry_credit = pos.get("entry_credit", 0)
    lot_size = pos.get("lot_size", 15)
    lots = legs[0].get("lots", 1) if legs else 1
    qty = lot_size * lots
    sell_val = sum(leg.get("current_premium", 0) for leg in legs if leg.get("side") == "SELL") * qty
    buy_val = sum(leg.get("current_premium", 0) for leg in legs if leg.get("side") == "BUY") * qty
    current_debit = sell_val - buy_val
    return entry_credit - current_debit


def _fmt_legs_compact(legs: list) -> str:
    """Compact leg summary: 'PE24550 ₹91→₹123  CE80000 ₹23→₹21'"""
    parts = []
    for leg in legs:
        side = leg.get("side", "")
        if side == "BUY":
            continue  # skip protective legs, show only short legs
        ot = leg.get("option_type", "")
        strike = leg.get("strike", 0)
        ep = leg.get("entry_premium", 0)
        cp = leg.get("current_premium", 0)
        chg = (cp - ep) / ep * 100 if ep > 0 else 0
        arrow = "\u2191" if chg > 0 else "\u2193" if chg < 0 else "\u2192"
        parts.append("%s%d %s\u20B9%.0f\u2192\u20B9%.0f (%+.0f%%)" % (ot, int(strike), arrow, ep, cp, chg))
    return " | ".join(parts) if parts else "\u2014"


def _format_inr(val: float) -> str:
    if abs(val) >= 100000:
        return "\u20B9%.1fL" % (val / 100000)
    if abs(val) >= 1000:
        return "\u20B9%dk" % (val / 1000)
    return "\u20B9%.0f" % val


def report_index_data():
    logger.info("Reporting index data")
    report = "\U0001F3E6 <b>Index Report</b>\n"
    index_objs = list(shared.app_ctx.index_token_obj_dict.values())
    for index in index_objs:
        try:
            if index.ltp is None:
                continue
            if index.ltp_change_perc is not None:
                dot = "\U0001F7E2" if index.ltp_change_perc >= 0 else "\U0001F534"
                sign = "+" if index.ltp_change_perc >= 0 else ""
                report += f"  {dot} <b>{index.stock_symbol}</b>: <code>{index.ltp:.2f}</code> ({sign}{index.ltp_change_perc:.2f}%)\n"
            else:
                report += f"  <b>{index.stock_symbol}</b>: <code>{index.ltp:.2f}</code>\n"
        except Exception as e:
            logger.error(f"Error while getting index data for {index.stock_symbol}: {e}")

    # Append paper trading position summary if any positions are open
    paper_section = _format_paper_trading_section()
    if paper_section:
        report += paper_section

    TELEGRAM_NOTIFICATIONS.send_notification(report, parse_mode="HTML")
    logger.info(f"Index Report\n {report}")
    return report

def report_commodity_data():
    logger.info("Reporting commodity data")
    commodity_objs = list(shared.app_ctx.commodity_token_obj_dict.values())
    
    if not commodity_objs:
        return
    
    _COMMODITY_CURRENCY_SYMBOL = {"USDINR": "\u20B9"}
    _DEFAULT_CURRENCY_SYMBOL   = "$"

    report = "\U0001F6E2\uFE0F <b>Commodity Report</b>\n"
    for commodity in commodity_objs:
        try:
            if not commodity.is_price_data_empty():
                close_col = commodity.priceData['Close']

                # Handle MultiIndex columns from yfinance (e.g. Close > GOLD)
                if isinstance(close_col, pd.DataFrame):
                    close_col = close_col.iloc[:, 0]

                close_prices = close_col.dropna()
                if close_prices.empty:
                    logger.warning(f"No valid price data for {commodity.stock_symbol}")
                    continue

                current_price = close_prices.iloc[-1]

                if pd.isna(current_price) or not isinstance(current_price, (int, float)):
                    logger.warning(f"Invalid price for {commodity.stock_symbol}: {current_price} (type={type(current_price).__name__})")
                    continue

                prev_close = None
                if commodity.prevDayOHLCV and commodity.prevDayOHLCV.get("CLOSE") and pd.notna(commodity.prevDayOHLCV["CLOSE"]):
                    prev_close = commodity.prevDayOHLCV["CLOSE"]
                elif len(close_prices) >= 2:
                    prev_close = close_prices.iloc[-2]

                currency_sym = _COMMODITY_CURRENCY_SYMBOL.get(commodity.stock_symbol, _DEFAULT_CURRENCY_SYMBOL)
                if prev_close is not None and pd.notna(prev_close) and prev_close != 0:
                    change_percent = percentageChange(current_price, prev_close)
                    dot = "\U0001F7E2" if change_percent >= 0 else "\U0001F534"
                    report += f"  {dot} <b>{commodity.stock_symbol}</b>: <code>{currency_sym}{current_price:.2f}</code> ({change_percent:+.2f}%)\n"
                else:
                    report += f"  <b>{commodity.stock_symbol}</b>: <code>{currency_sym}{current_price:.2f}</code>\n"
        except Exception as e:
            logger.error(f"Error while getting commodity data for {commodity.stock_symbol}: {e}")
    
    TELEGRAM_NOTIFICATIONS.send_notification(report, parse_mode="HTML")
    logger.info(f"Commodity Report\n {report}")
    return report

def report_global_indices_data():
    logger.info("Reporting global indices data")
    global_indices_objs = list(shared.app_ctx.global_indices_token_obj_dict.values())
    
    if not global_indices_objs:
        return
    
    report = "\U0001F30D <b>Global Indices Report</b>\n"
    
    # Group by region
    usa_indices = []
    europe_indices = []
    asia_indices = []
    
    for global_index in global_indices_objs:
        symbol = global_index.stock_symbol
        if symbol in ["SPX", "DJI", "NASDAQ"]:
            usa_indices.append(global_index)
        elif symbol in ["FTSE", "DAX", "CAC40"]:
            europe_indices.append(global_index)
        else:
            asia_indices.append(global_index)
    
    region_icons = {"USA": "\U0001F1FA\U0001F1F8", "Europe": "\U0001F1EA\U0001F1FA", "Asia": "\U0001F30F"}

    def format_index_data(indices, region_name):
        icon = region_icons.get(region_name, "")
        region_report = f"\n{icon} <b>{region_name}</b>\n"
        for index in indices:
            try:
                if not index.is_price_data_empty():
                    close_col = index.priceData['Close']

                    # Handle MultiIndex columns from yfinance (e.g. Close > SPX)
                    if isinstance(close_col, pd.DataFrame):
                        close_col = close_col.iloc[:, 0]

                    close_prices = close_col.dropna()
                    if close_prices.empty:
                        logger.warning(f"No valid price data for {index.stock_symbol}")
                        continue
                    
                    current_price = close_prices.iloc[-1]
                    
                    if pd.isna(current_price) or not isinstance(current_price, (int, float)):
                        logger.warning(f"Invalid price for {index.stock_symbol}: {current_price} (type={type(current_price).__name__})")
                        continue
                    
                    prev_close = None
                    if index.prevDayOHLCV and index.prevDayOHLCV.get("CLOSE") and pd.notna(index.prevDayOHLCV["CLOSE"]):
                        prev_close = index.prevDayOHLCV["CLOSE"]
                    elif len(close_prices) >= 2:
                        prev_close = close_prices.iloc[-2]

                    if prev_close is not None and pd.notna(prev_close) and prev_close != 0:
                        change_percent = percentageChange(current_price, prev_close)
                        dot = "\U0001F7E2" if change_percent >= 0 else "\U0001F534"
                        region_report += f"  {dot} <b>{index.stock_symbol}</b>: <code>{current_price:.2f}</code> ({change_percent:+.2f}%)\n"
                    else:
                        region_report += f"  <b>{index.stock_symbol}</b>: <code>{current_price:.2f}</code>\n"
            except Exception as e:
                logger.error(f"Error while getting global index data for {index.stock_symbol}: {e}")
        return region_report
    
    if usa_indices:
        report += format_index_data(usa_indices, "USA")
    if europe_indices:
        report += format_index_data(europe_indices, "Europe")
    if asia_indices:
        report += format_index_data(asia_indices, "Asia")
    
    TELEGRAM_NOTIFICATIONS.send_notification(report, parse_mode="HTML")
    logger.info(f"Global Indices Report\n {report}")
    return report

def _build_pulse_snapshot(cycle: int = 0, redis_proxy=None) -> dict:
    """Structured 5-min market pulse: indices, top/bottom 5, breadth, world, commodities."""
    now = datetime.now()
    indices = []
    for idx in shared.app_ctx.index_token_obj_dict.values():
        try:
            if idx.ltp is None:
                continue
            expiry = ""
            dte = None
            dq = "CLOSED"
            try:
                agg = idx._tick_store.options_aggregate or {}
                expiry = str(agg.get("expiry") or "")[:10]
                dte = agg.get("dte_business")
                last = float(agg.get("last_updated") or 0)
                age = (now.timestamp() - last) if last else None
                opened = 9 * 60 + 15 <= now.hour * 60 + now.minute <= 15 * 60 + 30
                if not expiry or expiry < now.date().isoformat():
                    dq = "STALE"
                elif not opened:
                    dq = "OK"
                elif age is not None and age <= 10:
                    dq = "OK"
                else:
                    dq = "DEGRADED"
            except Exception as exc:
                logger.debug(f"[pulse] options context unavailable for {idx.stock_symbol}: {exc}")
            chg = float(idx.ltp_change_perc) if idx.ltp_change_perc is not None else None
            indices.append({"symbol": idx.stock_symbol, "ltp": round(float(idx.ltp), 2),
                            "chg_pct": round(chg, 2) if chg is not None else None,
                            "expiry": expiry, "dte": dte, "dq": dq})
        except Exception as exc:
            logger.debug(f"[pulse] index read failed: {exc}")

    movers = []
    advances = declines = unchanged = 0
    for stock in shared.app_ctx.stock_token_obj_dict.values():
        try:
            if stock.ltp is None or stock.ltp_change_perc is None:
                continue
            chg = float(stock.ltp_change_perc)
            if chg != chg:
                continue
            if chg > 0:
                advances += 1
            elif chg < 0:
                declines += 1
            else:
                unchanged += 1
            movers.append({"symbol": stock.stock_symbol, "ltp": round(float(stock.ltp), 2),
                           "chg_pct": round(chg, 2)})
        except Exception as exc:
            logger.debug(f"[pulse] mover read failed: {exc}")
    movers.sort(key=lambda m: m["chg_pct"], reverse=True)
    gainers = [m for m in movers if m["chg_pct"] > 0][:5]
    losers = sorted([m for m in movers if m["chg_pct"] < 0], key=lambda m: m["chg_pct"])[:5]

    def _quote(obj):
        try:
            if obj.is_price_data_empty():
                return None
            close_col = obj.priceData["Close"]
            if isinstance(close_col, pd.DataFrame):
                close_col = close_col.iloc[:, 0]
            close_prices = close_col.dropna()
            if close_prices.empty:
                return None
            cur = float(close_prices.iloc[-1])
            prev = None
            if obj.prevDayOHLCV and obj.prevDayOHLCV.get("CLOSE") and pd.notna(obj.prevDayOHLCV["CLOSE"]):
                prev = float(obj.prevDayOHLCV["CLOSE"])
            elif len(close_prices) >= 2:
                prev = float(close_prices.iloc[-2])
            chg = round((cur - prev) / prev * 100, 2) if prev else None
            return {"symbol": obj.stock_symbol, "price": round(cur, 2), "chg_pct": chg}
        except Exception as exc:
            logger.debug(f"[pulse] quote failed for {getattr(obj, 'stock_symbol', '?')}: {exc}")
            return None

    commodities = [q for q in (_quote(c) for c in shared.app_ctx.commodity_token_obj_dict.values()) if q]
    global_map = {"USA": [], "Europe": [], "Asia": []}
    for g in shared.app_ctx.global_indices_token_obj_dict.values():
        q = _quote(g)
        if not q:
            continue
        sym = str(g.stock_symbol)
        region = "USA" if sym in ("SPX", "DJI", "NASDAQ") else (
            "Europe" if sym in ("FTSE", "DAX", "CAC40") else "Asia")
        global_map[region].append(q)

    paper = None
    if redis_proxy is not None:
        try:
            positions = redis_proxy.hgetall("paper:positions:open") or {}
            acct = redis_proxy.hgetall("paper:account") or {}
            paper = {"positions": len(positions),
                     "unrealized": float(acct.get("unrealized_pnl") or 0),
                     "realized": float(acct.get("realized_pnl") or 0),
                     "margin_used": float(acct.get("margin_used") or 0)}
        except Exception as exc:
            logger.debug(f"[pulse] paper snapshot failed: {exc}")

    return {"ts": now.astimezone(ZoneInfo("Asia/Kolkata")).isoformat(timespec="seconds"),
            "date": now.date().isoformat(), "cycle": int(cycle),
            "indices": indices, "gainers": gainers, "losers": losers,
            "breadth": {"advances": advances, "declines": declines, "unchanged": unchanged},
            "commodities": commodities, "global": global_map, "paper": paper}


def report_52_week_high_low(max_items: int = 40, clear_after: bool = False):
    """
    Report 52-week High / Low stocks.
    shared.ticker_52_week_high_list / low_list contain Stock objects.
    Uses stock.ltp and stock.ltp_change_perc directly (fallbacks if missing).
    """
    high_objs = shared.ticker_52_week_high_list
    low_objs  = shared.ticker_52_week_low_list

    if not high_objs and not low_objs:
        shared.last_week52_data = {"highs": [], "lows": []}
        TELEGRAM_NOTIFICATIONS.send_notification(
            "\U0001F4A5 <b>52W High/Low</b>: None today.", parse_mode="HTML",
            alert_kind="positional", meta={"section": "week52", "highs": 0, "lows": 0},
            link={"page": "daily"},
        )
        logger.info("52W High/Low: None today.")
        return

    def dedup(objs):
        seen = set()
        out = []
        for o in objs:
            if not o:
                continue
            sym = o.stock_symbol
            if sym not in seen:
                seen.add(sym)
                out.append(o)
        return out

    high_objs = dedup(high_objs)
    low_objs  = dedup(low_objs)

    def price_and_change(stk: 'Stock'):
        price = None
        chg = None
        try:
            price = float(stk.ltp) if stk.ltp is not None else None
        except Exception:
            price = None
        try:
            chg = float(stk.ltp_change_perc) if stk.ltp_change_perc is not None else None
        except Exception:
            chg = None

        # Fallbacks if missing
        if price is None and not stk.is_price_data_empty():
            try:
                price = float(stk.priceData['Close'].iloc[-1])
            except Exception:
                pass
        if chg is None and price is not None and stk.prevDayOHLCV and stk.prevDayOHLCV.get("CLOSE"):
            try:
                prev_close = float(stk.prevDayOHLCV["CLOSE"])
                if prev_close:
                    chg = percentageChange(price, prev_close)
            except Exception:
                pass
        return price, chg

    def build_section(title, icon, stocks, sort_desc=True):
        if not stocks:
            return f"{icon} <b>{title}</b> (0): None", []
        rows = []
        for s in stocks:
            p, c = price_and_change(s)
            rows.append({"symbol": s.stock_symbol, "price": p, "chg": c})
        rows = [r for r in rows if r["price"] is not None]
        rows.sort(key=lambda r: (r["chg"] if r["chg"] is not None else (-1e9 if sort_desc else 1e9)),
                  reverse=sort_desc)

        display = rows[:max_items]
        extra = len(rows) - len(display)

        lines = [f"{icon} <b>{title}</b> ({len(rows)})"]
        for r in display:
            price_str = f"{r['price']:.2f}" if r['price'] is not None else "NA"
            if r['chg'] is not None:
                dot = "\U0001F7E2" if r['chg'] >= 0 else "\U0001F534"
                chg_str = f"{r['chg']:+.2f}%"
            else:
                dot = "\u26AA"
                chg_str = "NA"
            lines.append(f"  {dot} <b>{r['symbol']}</b>: <code>{price_str:>9}</code>  {chg_str}")
        if extra > 0:
            lines.append(f"  <i>... (+{extra} more)</i>")
        return "\n".join(lines), rows

    high_text, high_rows = build_section("52W Highs", "\U0001F4C8", high_objs, sort_desc=True)
    low_text, low_rows = build_section("52W Lows", "\U0001F4C9", low_objs, sort_desc=False)
    msg = (
        "\U0001F4A5 <b>52-Week High / Low</b>\n\n"
        + high_text + "\n\n" + low_text
    )
    shared.last_week52_data = {"highs": high_rows, "lows": low_rows}

    TELEGRAM_NOTIFICATIONS.send_notification(
        msg, parse_mode="HTML", alert_kind="positional",
        meta={"section": "week52", "highs": len(high_rows), "lows": len(low_rows)},
        link={"page": "daily"},
    )
    logger.info(msg)

    if clear_after:
        shared.ticker_52_week_high_list.clear()
        shared.ticker_52_week_low_list.clear()

    return msg

def _init_signal_intelligence():
    """Wire the orchestrator's own signal emissions (morning bias + 8pm positional
    run) into the shared intelligence:signals stream.

    Cross-layer confluence detection itself now lives in the standalone
    signal-intelligence service (services/signal_intelligence/) — it's the
    only process that ever sees LIVE + INTRADAY + POSITIONAL signals
    together. The orchestrator no longer runs its own local SignalCorrelator;
    it only consumes the resulting intelligence:confluence stream for
    HIGH-level LLM narration (see _start_confluence_narrator_subscriber),
    since that's the one piece that needs this process's live Stock/
    zerodha_ctx state.
    """
    shared.app_ctx.signal_bus = RedisSignalBus(redis_proxy)
    logger.info("Signal intelligence initialised (RedisSignalBus -> intelligence:signals)")


def _start_confluence_narrator_subscriber():
    """Consume intelligence:confluence for HIGH-level LLM narration only.

    The base Telegram alert for every confluence (MODERATE + HIGH) is
    already sent by the signal-intelligence service itself — that call is
    stateless (notification/Notification.py just XADDs to notification:jobs).
    This consumer's only job is the narrative enrichment, which needs
    MarketNarrator/ContextBuilder reading live stock.zerodha_ctx objects
    that exist only in this process.
    """
    import threading as _th

    consumer_group = constant.CONFLUENCE_GROUP
    consumer_name = "orchestrator-1"

    try:
        redis_proxy.xgroup_create(consumer_group, constant.CONFLUENCE_STREAM, mkstream=True)
    except Exception:
        pass  # Group already exists

    def _listen():
        logger.info(f"[orchestrator] Subscribed to {constant.CONFLUENCE_STREAM} (HIGH-only narration)")
        while True:
            try:
                messages = redis_proxy.xreadgroup(
                    consumer_group, consumer_name,
                    {constant.CONFLUENCE_STREAM: ">"},
                    count=10, block=5000,
                )
            except Exception as e:
                logger.error(f"[orchestrator] confluence xreadgroup error: {e}")
                sleep(2)
                continue

            if not messages:
                continue

            entries = messages[0][1] if isinstance(messages, list) and messages else []
            for msg_id, fields in entries:
                try:
                    confluence = Confluence.from_stream_fields(fields)
                    if confluence.level == "HIGH" and shared.app_ctx.narrator:
                        shared.app_ctx.narrator.narrate_async(confluence)
                except Exception as e:
                    logger.error(f"[orchestrator] Failed to process confluence {msg_id}: {e}")
                finally:
                    try:
                        redis_proxy.xack(constant.CONFLUENCE_STREAM, consumer_group, msg_id)
                    except Exception:
                        pass

    t = _th.Thread(target=_listen, daemon=True, name="confluence-narrator-subscriber")
    t.start()








def update_morning_bias():
    """Fast path: extract bias signals from 8 PM positional analysis results.

    Since the orchestrator is always running, stock.analysis is still populated
    from yesterday's 8 PM positional_analysis() run. Just extract the BULLISH/
    BEARISH results as POSITIONAL layer signals → SignalBus. Zero HTTP, zero
    re-computation. ~0.5s for 213 stocks.

    """
    bus = shared.app_ctx.signal_bus
    if not bus:
        return

    all_stocks = list(shared.app_ctx.stock_token_obj_dict.values()) + [
        idx for idx in shared.app_ctx.index_token_obj_dict.values()
        if idx.stock_symbol not in constant.INDEX_ANALYSIS_EXCLUDE
    ]

    has_analysis = any(
        s.analysis.get("BULLISH") or s.analysis.get("BEARISH")
        for s in all_stocks
    )

    if has_analysis:
        shared.app_ctx.mode = shared.Mode.POSITIONAL
        signals_emitted = []
        for stock in all_stocks:
            for sentiment in ("BULLISH", "BEARISH"):
                for analysis_type in stock.analysis.get(sentiment, {}):
                    weight = constant.ANALYSIS_WEIGHTS.get(
                        analysis_type, constant.ANALYSIS_WEIGHTS.get("DEFAULT", 10)
                    )
                    signals_emitted.append(Signal(
                        symbol=stock.stock_symbol,
                        direction=Direction[sentiment],
                        source=analysis_type.lower(),
                        layer=Layer.POSITIONAL,
                        strength=weight_to_strength(weight),
                    ))
        for sig in signals_emitted:
            bus.emit(sig)
        shared.app_ctx.mode = shared.Mode.INTRADAY
        logger.info(f"Morning bias (fast path): {len(signals_emitted)} signals from 8 PM analysis")


# ---------------------------------------------------------------------------
# Sensibull WS helpers — used when OPTIONS_SOURCE=sensibull
# ---------------------------------------------------------------------------

def _write_orchestrator_heartbeat(redis_proxy) -> None:
    """Publish this process's build to the service registry.

    Runs from a dedicated thread (every 60 s) as well as from the intraday
    loop, so /version can see the orchestrator outside market hours too.
    """
    if redis_proxy is None:
        return
    try:
        from services.common.version import BUILD_LABEL, GIT_COMMIT, GIT_DIRTY
        redis_proxy.hset("service:registry:orchestrator", mapping={
            "name": "orchestrator",
            "pid": str(os.getpid()),
            "status": "healthy",
            "last_heartbeat": str(_time.time()),
            "version": BUILD_LABEL,
            "commit": GIT_COMMIT,
            "dirty": str(GIT_DIRTY),
        })
        redis_proxy.expire("service:registry:orchestrator", 180)
    except Exception:
        logger.debug("[orchestrator] heartbeat write failed", exc_info=True)


def _orchestrator_heartbeat_loop(redis_proxy) -> None:
    while True:
        _write_orchestrator_heartbeat(redis_proxy)
        sleep(60)


def intraday_analysis(loop = True, loop_wait_time = 30, max_cycles = 0):
    """
    Run intraday analysis loop.

    Args:
        loop:           Dev mode only — False = single cycle then stop.
        loop_wait_time: Dev mode sleep between cycles (seconds).
                        -1 = use the same production wait logic (align to next 5-min bar).
                        Controlled by DEV_LOOP_WAIT_TIME env var.
        max_cycles:     Dev mode only — stop after this many cycles.
                        0 = unlimited. Controlled by DEV_MAX_CYCLES env var.
    """
    shared.app_ctx.mode = shared.Mode.INTRADAY

    logger.info("Market time open. Starting Intraday analysis")

    notify_alert("\U0001F4C8 <b>Intraday Analysis Started</b> \U0001F4C8", kind="session",
                 priority="INFO", message_type="startup",
                 title="Intraday analysis started",
                 meta={"phase": "intraday_start"})

    is_in_time_period = _intraday_session_active()
    cycle = 0

    while(is_in_time_period or not PRODUCTION):
        cycle += 1
        shared.app_ctx.intraday_cycle_count = cycle
        shared.app_ctx.last_cycle_time = _time.time()
        logger.info("current iteration time : {}  cycle={}{}".format(
            datetime.now(), cycle,
            f"/{max_cycles}" if max_cycles > 0 else "",
        ))

        # Wait for data-gateway to publish current cycle's data
        if not _wait_for_cycle_ready():
            logger.warning("[cycle] Cycle signal timeout — using last cycle's data")

        try:
            results = fetch_and_analyze_stocks()
            process_monitor_results(results)
        except Exception as e:
            logger.error(f"Critical error in stock analysis: {e}")

        try:
            import psutil
            import os as _os
            _proc = psutil.Process(_os.getpid())
            _rss_mb = _proc.memory_info().rss / 1024 / 1024
            logger.info(f"[memory] cycle={cycle} RSS={_rss_mb:.1f} MB")
        except Exception:
            pass

        # Option token subscription is handled by the market-data service.

        try:
            from lib.pulse import save_snapshot
            save_snapshot(_build_pulse_snapshot(cycle=cycle, redis_proxy=redis_proxy))
        except Exception as e:
            logger.error(f"Pulse snapshot failed: {e}")

        # Layer 3: Zombie data watchdog — check live options freshness
        if ENABLE_LIVE_OPTIONS:
            for idx_obj in shared.app_ctx.index_token_obj_dict.values():
                check_data_freshness(idx_obj)

        for stock in shared.app_ctx.stock_token_obj_dict:
            shared.app_ctx.stock_token_obj_dict[stock].reset_price_data()

        # Layer 2: Heartbeat — signal liveness to healthchecks.io
        _ping_healthcheck()

        _write_orchestrator_heartbeat(redis_proxy)

        if PRODUCTION:
            sleeptime = (constant.INTRADAY_SLEEP_TIME) - (datetime.now().second + ((datetime.now().minute % 5) * 60))
            logger.info("sleeping for {} sec".format(sleeptime))
            sleep(sleeptime)

            is_in_time_period = _intraday_session_active()
        else:
            if not loop:
                break
            if max_cycles > 0 and cycle >= max_cycles:
                logger.info(f"Dev mode: reached max_cycles={max_cycles}, stopping.")
                break
            if loop_wait_time == -1:
                # Mirror production wait: align to next 5-min bar
                sleeptime = (constant.INTRADAY_SLEEP_TIME) - (datetime.now().second + ((datetime.now().minute % 5) * 60))
                logger.info(f"Dev mode: production-style wait — sleeping {sleeptime}s to next 5-min bar")
                sleep(sleeptime)
            else:
                logger.info("Sleeping for {} sec in dev mode".format(loop_wait_time))
                sleep(loop_wait_time)
            is_in_time_period = True  # In dev mode, keep looping

    logger.info("Market time closed")


def positional_analysis():
    shared.app_ctx.mode = shared.Mode.POSITIONAL
    TELEGRAM_NOTIFICATIONS.is_intraday = False
    if PRODUCTION:
        if datetime.now().time() > time(16,0):
            logger.info("Market time closed")
        else:
            logger.info("Sleeping till 4:00 PM to start EOD analysis")
            now = datetime.now()
            new_time = now.replace(hour=16, minute=0, second=0, microsecond=0)
            time_to_sleep = new_time - now
            logger.info("Sleeping for {} sec".format(time_to_sleep.total_seconds()))
            sleep(time_to_sleep.total_seconds())
    
    logger.info("EOD analysis Started")
    notify_alert("\U0001F4CA <b>EOD Analysis Started</b> \U0001F4CA", kind="session",
                 priority="INFO", message_type="startup",
                 title="EOD / positional analysis started",
                 meta={"phase": "eod_start"})
    stock_alerts = []

    shared.ticker_52_week_high_list.clear()
    shared.ticker_52_week_low_list.clear()

    # Wait for data-gateway to publish current cycle's data
    if not _wait_for_cycle_ready():
        logger.warning("[cycle] Cycle signal timeout — using last cycle's data")

    try:
        results = fetch_and_analyze_stocks()
        process_monitor_results(results)
        # Collect alert messages for narrator
        for _, trend_found, message in results:
            if trend_found and message:
                stock_alerts.append(message)
    except Exception as e:
        logger.error(f"Critical error in stock analysis: {e}")

    movers_report = report_top_gainers_and_losers()
    index_report = report_index_data()
    commodity_report = report_commodity_data()
    global_report = report_global_indices_data()
    week52_report = report_52_week_high_low()
    try:
        from lib.pulse import day_snapshots as _pulse_day, save_snapshot
        _today = datetime.now().date().isoformat()
        _existing = _pulse_day(None, _today)
        if not any(s.get("cycle") == 0 and s.get("date") == _today for s in _existing):
            save_snapshot(_build_pulse_snapshot(cycle=0, redis_proxy=redis_proxy))
    except Exception as e:
        logger.error(f"Pulse EOD snapshot failed: {e}")

    # Post-market flows (sector, FII/DII)
    post_market_msgs = []
    if ENABLE_POST_MARKET:
        try:
            post_data = run_and_summarize_with_data()
            post_market_msgs, post_market_outputs = post_data if post_data else ([], [])
            for msg in post_market_msgs:
                TELEGRAM_NOTIFICATIONS.send_notification(
                    msg, parse_mode="HTML", alert_kind="positional",
                    meta={"section": "post_market"}, link={"page": "daily"},
                )
                logger.info(msg)
            try:
                from lib.daily_info import save_daily_info
                saved = save_daily_info(
                    post_market_outputs or [],
                    extra_sections={"week52": getattr(shared, "last_week52_data", None) or {}},
                )
                logger.info("[post-market] daily info saved for %s (%d sections)",
                            saved.get("date"), len(saved.get("sections") or {}))
                notify_alert("\U0001F4CA <b>Post-market report ready</b> \U0001F4CA",
                             kind="session", priority="INFO", message_type="report",
                             title="Post-market report ready",
                             meta={"phase": "post_market_ready"})
            except Exception as e:
                logger.error(f"Daily info save failed: {e}")
        except Exception as e:
            logger.error(f"Post-market pipeline failed: {e}")

    # LLM-powered EOD market briefing
    if shared.app_ctx.narrator:
        try:
            sector_report = ""
            fii_dii_report = ""
            for msg in post_market_msgs:
                if "FII" in msg or "DII" in msg or "Participant" in msg:
                    fii_dii_report += msg + "\n"
                else:
                    sector_report += msg + "\n"

            shared.app_ctx.narrator.narrate_positional({
                "stock_alerts": "\n\n".join(stock_alerts),
                "index_report": index_report or "",
                "commodity_report": commodity_report or "",
                "global_report": global_report or "",
                "week52_report": week52_report or "",
                "movers_summary": movers_report or "",
                "sector_report": sector_report,
                "fii_dii_report": fii_dii_report,
            })
        except Exception as e:
            logger.error(f"EOD narrative failed: {e}")

    for stock in shared.app_ctx.stock_token_obj_dict:
        shared.app_ctx.stock_token_obj_dict[stock].reset_price_data()

    logger.info("EOD analysis completed.")

def init():
    load_dotenv()
    global PRODUCTION
    global ENABLE_ZERODHA_DERIVATIVES
    global ENABLE_ZERODHA_API
    global ENABLE_TELEGRAM_BOT
    global ENABLE_POST_MARKET
    global ENABLE_LIVE_OPTIONS
    global LIVE_OPTIONS_ONLY
    global ENABLE_INTELLIGENCE
    global DEV_NOTIFY
    global redis_proxy
    global cycle_subscriber


    if os.getenv(constant.ENV_PRODUCTION, "0") == "1":
        logger.info("Running in production mode")
        PRODUCTION = True
        TELEGRAM_NOTIFICATIONS.is_production = True
    else:
        logger.info("Running in development mode")
        PRODUCTION = False
        if os.getenv(constant.ENV_DEV_NOTIFY, "0") == "1":
            DEV_NOTIFY = True
            TELEGRAM_NOTIFICATIONS.dev_notify = True
            logger.info("DEV_NOTIFY=1 — Telegram alerts enabled in dev mode")

    from services.common.version import BUILD_LABEL
    logger.info(f"[orchestrator] v{BUILD_LABEL} starting")

    redis_url = os.environ.get("REDIS_URL", "redis://localhost:6379")
    redis_proxy = RedisProxy(redis_url)
    try:
        redis_proxy.get("ping")
        logger.info(f"[cycle] Connected to Redis at {redis_url}")
    except Exception as e:
        logger.error(f"[cycle] Cannot connect to Redis at {redis_url}: {e}")
        sys.exit(1)

    threading.Thread(
        target=_orchestrator_heartbeat_loop,
        args=(redis_proxy,),
        daemon=True,
        name="orchestrator-heartbeat",
    ).start()

    cycle_subscriber = CycleSubscriber(redis_proxy)
    cycle_subscriber.start()

    _start_enctoken_subscriber()

    try:
        redis_proxy.xgroup_create(
            constant.ANALYSIS_RESULTS_GROUP,
            constant.ANALYSIS_RESULTS_STREAM,
            mkstream=True,
        )
        logger.info(f"[stream] Created consumer group '{constant.ANALYSIS_RESULTS_GROUP}' on {constant.ANALYSIS_RESULTS_STREAM}")
    except Exception:
        pass  # Group already exists

    if os.getenv(constant.ENV_ENABLE_ZERODHA_DERIVATIVES, "0") == "1":
        logger.info("Zerodha Derivative analysis enabled")
        ENABLE_ZERODHA_DERIVATIVES = True
    else:
        logger.info("Zerodha Derivative analysis disabled")
        ENABLE_ZERODHA_DERIVATIVES = False
    
    if os.getenv(constant.ENV_ENABLE_ZERODHA_API, "0") == "1":
        logger.info(" Zerodha analysis enabled")
        ENABLE_ZERODHA_API = True
    else:
        logger.info(" Zerodha analysis disabled")
        ENABLE_ZERODHA_API = False
    
    if os.getenv(constant.ENV_ENABLE_TELEGRAM_BOT, "0") == "1":
        logger.info(" Telegram Bot enabled")
        ENABLE_TELEGRAM_BOT = True
    else:
        logger.info(" Telegram Bot disabled")
        ENABLE_TELEGRAM_BOT = False
    
    if os.getenv(constant.ENV_ENABLE_POST_MARKET, "0") == "1":
        ENABLE_POST_MARKET = True
    else:
        logger.info(" Post market analysis disabled")
        ENABLE_POST_MARKET = False

    if os.getenv(constant.ENV_ENABLE_LIVE_OPTIONS, "0") == "1":
        logger.info("Live options real-time analysis enabled")
        ENABLE_LIVE_OPTIONS = True
    else:
        logger.info("Live options real-time analysis disabled")
        ENABLE_LIVE_OPTIONS = False

    if os.getenv(constant.ENV_LIVE_OPTIONS_ONLY, "0") == "1":
        logger.info("LIVE OPTIONS ONLY mode — all regular analysis disabled")
        LIVE_OPTIONS_ONLY   = True
        ENABLE_LIVE_OPTIONS = True   # implies live options engine must be active
    else:
        LIVE_OPTIONS_ONLY = False

    if os.getenv(constant.ENV_ENABLE_INTELLIGENCE, "0") == "1":
        logger.info("Intelligence layer enabled (RedisSignalBus + morning bias + confluence narrator)")
        ENABLE_INTELLIGENCE = True
    else:
        logger.info("Intelligence layer disabled")
        ENABLE_INTELLIGENCE = False

    if PRODUCTION:
        if _pre_or_intraday_window():
            shared.app_ctx.mode = shared.Mode.INTRADAY
        else:
            shared.app_ctx.mode = shared.Mode.POSITIONAL
    else:
        if os.getenv(constant.ENV_DEV_POSITIONAL, "0") == "1":
            logger.info("Positional analysis enabled")
            shared.app_ctx.mode = shared.Mode.POSITIONAL
        
        if os.getenv(constant.ENV_DEV_INTRADAY, "0") == "1":
            logger.info("Intraday analysis enabled")
            shared.app_ctx.mode = shared.Mode.INTRADAY
    
    if shared.app_ctx.mode == shared.Mode.INTRADAY:
        TELEGRAM_NOTIFICATIONS.is_intraday = True
    else:
        TELEGRAM_NOTIFICATIONS.is_intraday = False

    args = parse_arguments()

    # Initialize token registry
    shared.app_ctx.token_registry = TokenRegistry()

    # Initialize intelligence layer (RedisSignalBus + confluence narrator)
    if ENABLE_INTELLIGENCE:
        _init_signal_intelligence()

        # Initialize LLM narrator (requires ENABLE_NARRATOR=1 + GEMINI_API_KEY)
        if os.getenv(constant.ENV_ENABLE_NARRATOR, "0") == "1":
            from lib.intelligence.llm_client import GeminiClient
            from lib.intelligence.context_builder import ContextBuilder
            from lib.intelligence.narrator import MarketNarrator

            gemini = GeminiClient()
            if gemini.available:
                shared.app_ctx.narrator = MarketNarrator(gemini, ContextBuilder())
                logger.info("MarketNarrator initialised (Gemini Flash)")
            else:
                logger.warning("ENABLE_NARRATOR=1 but GEMINI_API_KEY not set — narrator disabled")

        _start_confluence_narrator_subscriber()

    create_stock_and_index_objects(args.stock, args.index)

    # Wait for data-gateway's initial cycle signal via stream catch-up
    cycle_subscriber.catch_up_on_startup(timeout=120)
    _load_initial_data_from_redis()

    # Register equity and index tokens in the registry
    _register_base_tokens()

    if ENABLE_ZERODHA_DERIVATIVES or LIVE_OPTIONS_ONLY:
        update_zerodha_option_chain(args.stock, args.index)
    if ENABLE_ZERODHA_API:
        logger.info("Zerodha API enabled")
        # Read enctoken from Redis (published by auth-service) first, fall back to .env
        encToken_raw = redis_proxy.hget("auth:zerodha", "enctoken")
        if not encToken_raw:
            encToken_raw = os.getenv(constant.ENV_ZERODHA_ENC_TOKEN)
            if encToken_raw:
                logger.info("[orchestrator] Enctoken loaded from .env (auth-service may not have published yet)")
        else:
            logger.info("[orchestrator] Enctoken loaded from Redis (auth-service)")
        shared.app_ctx.zd_kc = KiteConnect(constant.DUMMY_API_KEY_ZERODHA, root="https://kite.zerodha.com/", enctoken=encToken_raw)

        # Set options_source (used by market-data service via shared.app_ctx)
        options_source = os.getenv(constant.ENV_OPTIONS_SOURCE, "zerodha").lower()
        shared.app_ctx.options_source = options_source
        logger.info(f"OPTIONS_SOURCE={options_source}")
        # WS connections + live engines are managed by the market-data service


def parse_arguments():
    parser = argparse.ArgumentParser(description="Stock Analysis Tool")
    parser.add_argument("--stock", type=str, help="Name of the stock to analyze (optional)")
    parser.add_argument("--index", type=str, help="Name of the index to analyze (optional)")
    parser.add_argument(
        "--premarket",
        action="store_true",
        help="Dev mode only: run the pre-market report (global cues + pre-open) and exit.",
    )
    return parser.parse_args()

# ═══════════════════════════════════════════════════════════════════════════
# Always-running loop helpers
# ═══════════════════════════════════════════════════════════════════════════

def _wait_until(hour: int, minute: int):
    """Sleep until specified time today. Returns immediately if already past."""
    while True:
        now = datetime.now()
        target = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
        sleep_sec = (target - now).total_seconds()
        if sleep_sec <= 0:
            return
        chunk = min(sleep_sec, 60)
        logger.debug(f"[schedule] Waiting until {hour:02d}:{minute:02d} ({sleep_sec:.0f}s remaining)")
        sleep(chunk)


def _sleep_until_midnight():
    """Sleep until midnight. Re-checks every 5 min (allows holiday detection)."""
    target = datetime.now().replace(hour=0, minute=0, second=0, microsecond=0) + timedelta(days=1)
    while True:
        sleep_sec = (target - datetime.now()).total_seconds()
        if sleep_sec <= 0:
            break
        sleep(min(sleep_sec, 300))
 

def _start_enctoken_subscriber():
    """Listen for auth:enctoken_refreshed and update zd_kc.

    The auth-service publishes new enctokens to Redis after TOTP login.
    This subscriber keeps the orchestrator's KiteConnect instance (zd_kc) updated
    for the /enctoken bot command and deprecated Stock shims.
    """
    import threading as _th

    def _listen():
        ps = redis_proxy.pubsub()
        ps.subscribe("auth:enctoken_refreshed")
        logger.info("[orchestrator] Subscribed to auth:enctoken_refreshed")

        def _on_message(message):
            if message["type"] == "message":
                enctoken = redis_proxy.hget("auth:zerodha", "enctoken")
                if enctoken and shared.app_ctx.zd_kc:
                    try:
                        shared.app_ctx.zd_kc.update_enctoken(enctoken)
                        logger.info("[orchestrator] zd_kc enctoken updated via Pub/Sub")
                    except Exception as e:
                        logger.error(f"[orchestrator] zd_kc enctoken update failed: {e}")

        listen_until_closed(ps, _on_message, logger=logger, label="orchestrator")

    t = _th.Thread(target=_listen, daemon=True, name="enctoken-subscriber")
    t.start()


_SECTOR_UPDATE_LOCK = threading.Lock()
_sector_update_running = False


def _run_sector_indices_update():
    global _sector_update_running
    try:
        from tools.eod_warehouse.daily import update_sector_indices
        days_back = int(os.getenv("SECTOR_INDICES_DAYS_BACK", "5"))
        result = update_sector_indices(days_back=days_back)
        logger.info(f"[sector-indices] 20:00 daily update: {result}")
    except Exception as exc:
        logger.error(f"[sector-indices] daily update failed: {exc}", exc_info=True)
    finally:
        with _SECTOR_UPDATE_LOCK:
            _sector_update_running = False


def _start_sector_indices_update():
    """Start the 20:00 sector-index EOD capture in the background (single-flight)."""
    global _sector_update_running
    if os.getenv("ENABLE_SECTOR_INDICES_UPDATE", "1").strip().lower() in ("0", "false", "off"):
        logger.info("[sector-indices] daily update disabled (ENABLE_SECTOR_INDICES_UPDATE=0)")
        return None
    with _SECTOR_UPDATE_LOCK:
        if _sector_update_running:
            logger.info("[sector-indices] updated already running — skipping duplicate trigger")
            return None
        _sector_update_running = True
    thread = threading.Thread(target=_run_sector_indices_update, daemon=True, name="sector-indices-update")
    thread.start()
    return thread


def _run_daily_loop():
    """Always-running main loop. Self-schedules pre-market, intraday, positional.

    Production mode only — dev mode uses start_stock_analysis() as before.

    Time-aware: if the service restarts mid-day, phases whose time window has
    already passed are skipped (e.g. restarting at 16:00 skips pre-market and
    intraday, jumps straight to waiting for positional).
    """

    while True:
        try:
            now = datetime.now()

            # ── Holiday check ──
            if PRODUCTION:
                if not is_trading_day():
                    today_str = now.date().strftime("%A, %d %b %Y")
                    logger.info("Today (%s) is not an NSE trading day. Sleeping until midnight.", today_str)
                    TELEGRAM_NOTIFICATIONS.is_intraday = False
                    TELEGRAM_NOTIFICATIONS.send_notification(
                        "\U0001F4C5 <b>Market Holiday</b>\n\n"
                        f"Today is <b>{today_str}</b> and NSE is <b>closed</b>.\n"
                        "No analysis will run. Sleeping until next trading day.\U0001F3D6\uFE0F",
                        parse_mode="HTML",
                    )
                    _sleep_until_midnight()
                    continue

            # ── Determine current session phase from SSOT schedule ──
            sched = _session_schedule(now)
            if sched is None or sched.phase is SessionPhase.UNKNOWN:
                logger.error("[session] UNKNOWN/malformed schedule — treating intraday as closed (fail-closed)")
                run_pre_market = False
                run_intraday = False
            else:
                run_pre_market = bool(sched.is_trading_day and sched.phase is SessionPhase.PRE_OPEN)
                run_intraday = bool(sched.is_trading_day and (
                    sched.phase is SessionPhase.PRE_OPEN or is_active_phase(sched.phase)
                ))

            # ── Pre-market phase (only if before 9:15) ──
            if run_pre_market:
                _wait_until(9, 0)
                logger.info("=== Pre-market phase ===")

                TELEGRAM_NOTIFICATIONS.is_intraday = False
                TELEGRAM_NOTIFICATIONS.send_notification(
                    "\U0001F4CB <b>Pre-Market Analysis Started</b> \U0001F4CB", parse_mode="HTML"
                )

                try:
                    run_global_cues_report()
                except Exception as e:
                    logger.error(f"Global cues report failed: {e}")

                _wait_until(9, 7)
                try:
                    run_preopen_report()
                except Exception as e:
                    logger.error(f"Pre-open report failed: {e}")

                TELEGRAM_NOTIFICATIONS.is_intraday = True

                if ENABLE_INTELLIGENCE:
                    try:
                        update_morning_bias()
                    except Exception as e:
                        logger.error(f"Morning bias failed: {e}")
            else:
                logger.info("=== Skipping pre-market (past 9:15, service restarted mid-day) ===")
                TELEGRAM_NOTIFICATIONS.is_intraday = run_intraday

            # ── Intraday phase (PRE_OPEN wait / OPEN through CAS & FNO_EXTENDED) ──
            if run_intraday:
                _wait_until(9, 15)
                logger.info("=== Intraday phase ===")
                intraday_analysis(
                    max_cycles=int(os.getenv(constant.ENV_DEV_MAX_CYCLES, "0")),
                    loop_wait_time=int(os.getenv(constant.ENV_DEV_LOOP_WAIT, "30")),
                )
                logger.info("=== Intraday complete. Waiting for 8 PM positional analysis ===")
            else:
                logger.info("=== Skipping intraday (session closed or schedule UNKNOWN) ===")

            # ── Wait for positional (15:30 - 20:00) ──
            _wait_until(18, 50)

            _wait_until(20, 0)

            # ── Positional analysis (20:00) ──
            logger.info("=== Positional phase ===")
            _start_sector_indices_update()
            positional_analysis()

            logger.info("=== Daily cycle complete. Sleeping until midnight ===")
            _sleep_until_midnight()

        except Exception as e:
            logger.exception(f"[daily-loop] Unhandled exception — will retry in 60s: {e}")
            sleep(60)


def start_stock_analysis():
        logger.info("Running in development mode. No shutdown operation.")

        if ENABLE_INTELLIGENCE:
            try:
                update_morning_bias()
            except Exception as e:
                logger.error(f"Morning bias computation failed: {e}")

        # Live options analysis is handled by the market-data service.
        # The orchestrator always runs the standard intraday analysis loop.
        if shared.app_ctx.mode and shared.app_ctx.mode.name == shared.Mode.INTRADAY.name:
            intraday_analysis(
                max_cycles=int(os.getenv(constant.ENV_DEV_MAX_CYCLES, "0")),
                loop_wait_time=int(os.getenv(constant.ENV_DEV_LOOP_WAIT, "30")),
            )
        elif shared.app_ctx.mode and shared.app_ctx.mode.name == shared.Mode.POSITIONAL.name:
            positional_analysis()

        _shutdown_background_services()
        # Stop the Telegram bot in dev mode too so the process exits cleanly
        if ENABLE_TELEGRAM_BOT:
            from lib.notification.bot_listener import stop_telegram_bot
            stop_telegram_bot()

def _wait_for_cycle_ready(timeout: float = 120.0) -> bool:
    """Wait for the next data-gateway cycle signal via Pub/Sub subscriber.

    Returns True if signal received, False on timeout (stale data fallback).
    """
    if cycle_subscriber is None:
        return False
    return cycle_subscriber.wait_for_cycle(timeout=timeout)


def _load_initial_data_from_redis(max_retries: int = 12, retry_delay: float = 30.0):
    """Load initial price + sensibull data from data-gateway's Redis hashes.

    After a clean Redis restart (no RDB), data will be empty until the
    data-gateway completes its initial cycle.  Retry for up to 6 minutes
    before proceeding with empty data.
    """
    logger.info("[cycle] Loading initial data from Redis...")

    stock_objs = list(shared.app_ctx.stock_token_obj_dict.values())
    index_objs = list(shared.app_ctx.index_token_obj_dict.values())
    commodity_objs = list(shared.app_ctx.commodity_token_obj_dict.values())
    global_indices_objs = list(shared.app_ctx.global_indices_token_obj_dict.values())

    for attempt in range(1, max_retries + 1):
        updated = load_price_data_from_redis(
            redis_proxy, stock_objs, index_objs,
            commodity_objs, global_indices_objs,
        )

        sensibull_loaded = 0
        for stock in stock_objs + index_objs:
            if load_sensibull_from_redis(redis_proxy, stock):
                sensibull_loaded += 1

        if updated > 0 or sensibull_loaded > 0:
            logger.info(
                "[cycle] Loaded price data for %d symbols, sensibull for %d symbols",
                updated, sensibull_loaded,
            )
            return updated, sensibull_loaded

        if attempt < max_retries:
            logger.warning(
                "[cycle] No data in Redis (attempt %d/%d) — waiting %.0fs for data-gateway",
                attempt, max_retries, retry_delay,
            )
            _time.sleep(retry_delay)

    logger.warning(
        "[cycle] No data after %d retries — proceeding with empty data",
        max_retries,
    )
    return 0, 0


def _shutdown_background_services():
    """
    Shut down non-daemon background threads so the process exits cleanly in dev mode.
    """
    narrator = shared.app_ctx.narrator
    if narrator:
        try:
            narrator.shutdown()
            logger.debug("[shutdown] narrator executor stopped")
        except Exception as e:
            logger.warning(f"[shutdown] narrator shutdown error: {e}")

    # WS connections are managed by market-data service — no shutdown needed here

if __name__ =="__main__":

    # ── Dev-mode premarket-only shortcut ─────────────────────────────────────
    # Run with: python3 intraday_monitor.py --premarket
    # Skips all heavy init. Works without PRODUCTION=1.
    _pre_args = argparse.ArgumentParser(add_help=False)
    _pre_args.add_argument("--premarket", action="store_true")
    _known, _ = _pre_args.parse_known_args()
    if _known.premarket:
        load_dotenv()
        logger.info("--premarket flag detected: running pre-market report only.")
        TELEGRAM_NOTIFICATIONS.is_production = os.getenv(constant.ENV_PRODUCTION, "0") == "1"
        TELEGRAM_NOTIFICATIONS.is_intraday = False
        run_global_cues_report()
        run_preopen_report()
        logger.info("Pre-market report complete. Exiting.")
        sys.exit(0)
    # ─────────────────────────────────────────────────────────────────────────

    init()
    if PRODUCTION:
        # Always-running daily loop (self-schedules pre-market, intraday, positional)
        if ENABLE_TELEGRAM_BOT:
            thread = threading.Thread(target=_run_daily_loop)
            thread.start()
            init_telegram_bot()
        else:
            _run_daily_loop()
    else:
        # Dev mode — single run, exit after (unchanged behavior)
        if ENABLE_TELEGRAM_BOT:
            thread = threading.Thread(target=start_stock_analysis)
            thread.start()
            init_telegram_bot()
        else:
            start_stock_analysis()
    
    
