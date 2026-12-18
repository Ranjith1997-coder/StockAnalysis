from .zerodha_ticker import KiteTicker
import common.shared as shared
import time
from common.Stock import Stock
from lib.logging_util import get_logger
logger = get_logger("zerodha")
from common.token_registry import (
    TokenType, OptionZone, TokenRegistry, TokenInfo,
)
import threading
import queue
from collections import defaultdict
from lib.notification.Notification import TELEGRAM_NOTIFICATIONS
import requests


def futures_expiry_key(parent, expiry) -> str | None:
    """Map a futures tick to ``current``/``next`` using its own mdata.

    Comparing against option expiries (``app_ctx.stockExpires``) mislabels every
    monthly futures contract as "next" because index options expire weekly.
    """
    mdata = (getattr(parent, "zerodha_ctx", {}) or {}).get("futures_mdata", {}) or {}
    expiry = str(expiry)[:10]
    for key in ("current", "next"):
        frame = mdata.get(key)
        if frame is None or getattr(frame, "empty", True):
            continue
        try:
            candidate = str(frame["expiry"].iloc[0])[:10]
        except (KeyError, IndexError, AttributeError):
            logger.debug("[ZerodhaWS] futures_mdata.%s has no usable expiry", key)
            continue
        if candidate == expiry:
            return key
    return None


class ZerodhaTickerManager:
    # Aggregate recomputation throttle (seconds)
    AGGREGATE_INTERVAL = 1.0
    # How much spot must move (in strikes) before re-centering option subscriptions
    RECENTER_THRESHOLD_STRIKES = 2

    def __init__(self, userName, password, encToken):
        self.username = userName
        self.password = password
        self.encToken = encToken
        self.apiKey = "kitefront"
        self.root = "wss://ws.zerodha.com"

        # WS1: equity + index (215 tokens)
        self._base_connected = False
        self._kt_base: KiteTicker | None = None

        # WS2: options only (366 tokens)
        self._options_connected = False
        self._kt_options: KiteTicker | None = None
        # Sockets replaced by a reconnect; late callbacks from them are ignored.
        self._retired_sockets: list = []

        self.max_retries = 50
        self.retry_delay = 5
        self.tick_queue = queue.Queue(maxsize=5000)
        self.processor_thread = None
        self.stop_processor = False
        self.notification_cooldown = 300
        self.last_notification_time = defaultdict(float)
        self.is_enctoken_updated = False
        self.reconnect_attempts = 0
        self._unknown_tokens: set = set()
        self._reauth_lock = threading.Lock()
        self._is_reauthing = False
        self._tick_count = 0
        self._options_subscribed_once = False

        # Watchdog support: per-socket liveness and serialized reconnects.
        self._ws_lock = threading.RLock()
        self._last_tick_mono = {"ws1": 0.0, "ws2": 0.0}
        self._last_tick_wall = {"ws1": 0.0, "ws2": 0.0}
        self._tick_totals = {"ws1": 0, "ws2": 0}
        self._connected_since_mono = {"ws1": 0.0, "ws2": 0.0}
        self._socket_reconnecting = {"ws1": False, "ws2": False}
        self._ws_reconnect_counts = {"ws1": 0, "ws2": 0}
        self._refresh_in_progress = False
        self._refresh_finished_mono = 0.0

        self._last_atm: dict = {}
        self._last_aggregate_time: dict = defaultdict(float)

        self.live_options_engine = None
        self.live_stock_engine: object | None = None

        # When True: skip equity tokens in WS1 (LIVE_OPTIONS_ONLY mode).
        # No longer needed for the 500-limit workaround since options are on WS2.
        self.index_only_mode = False

    # ── Properties ──────────────────────────────────────────────────────

    @property
    def connected(self) -> bool:
        return self._base_connected

    @property
    def options_connected(self) -> bool:
        return self._options_connected

    @property
    def fully_connected(self) -> bool:
        return self._base_connected and self._options_connected

    @property
    def token_registry(self) -> TokenRegistry:
        return shared.app_ctx.token_registry

    def _needs_options_ws(self) -> bool:
        """True if a separate options WS is needed (not when OPTIONS_SOURCE=sensibull alone)."""
        return bool(
            self.live_options_engine is not None
            and shared.app_ctx.options_source in ("zerodha", "both")
        )

    # ─── Connection Management ──────────────────────────────────────────

    def _init_kite_ticker_base(self):
        self._kt_base = KiteTicker(self.apiKey, self.username, self.encToken, root=self.root,
                                    reconnect=True, reconnect_max_tries=self.max_retries, reconnect_max_delay=60)
        self._kt_base.on_connect = self.on_connect_base
        self._kt_base.on_close = self.on_close_base
        self._kt_base.on_error = self.on_error_base
        self._kt_base.on_ticks = self.on_ticks_ws1
        self._kt_base.on_reconnect = self.on_reconnect_base
        self._kt_base.on_noreconnect = self.on_noreconnect_base

    def _init_kite_ticker_options(self):
        self._kt_options = KiteTicker(self.apiKey, self.username, self.encToken, root=self.root,
                                       reconnect=True, reconnect_max_tries=self.max_retries, reconnect_max_delay=60)
        self._kt_options.on_connect = self.on_connect_options
        self._kt_options.on_close = self.on_close_options
        self._kt_options.on_error = self.on_error_options
        self._kt_options.on_ticks = self.on_ticks_ws2
        self._kt_options.on_reconnect = self.on_reconnect_options
        self._kt_options.on_noreconnect = self.on_noreconnect_options

    def connect(self):
        """Connect both WS (base + options). Returns True if base connected."""
        with self._ws_lock:
            return self._connect_locked()

    def _connect_locked(self):
        try:
            self._init_kite_ticker_base()
            self._kt_base.connect(threaded=True)
            if self._needs_options_ws():
                self._init_kite_ticker_options()
                self._kt_options.connect(threaded=True)

            connection_timeout = 30
            start_time = time.time()
            while time.time() - start_time < connection_timeout:
                if self._base_connected:
                    logger.info("Zerodha WS1 (base) connected — equity + index")
                    if not self._needs_options_ws() or self._options_connected:
                        break
                time.sleep(0.5)

            if not self._base_connected:
                logger.error("Zerodha WS1 (base) failed to connect after timeout")
                self.close_connection()
                return False
            return True
        except Exception as e:
            logger.error(f"Error connecting Zerodha WebSockets: {e}")
            self._base_connected = False
            self._options_connected = False
            self.is_enctoken_updated = False
            return False

    def close_connection(self):
        with self._ws_lock:
            self._close_connection_locked()

    def _close_connection_locked(self):
        for kt, label in [(self._kt_base, "base"), (self._kt_options, "options")]:
            if kt:
                try:
                    kt.close()
                    logger.info(f"Zerodha WS {label} closed")
                except Exception as e:
                    logger.warning(f"Error closing WS {label}: {e}")
        self._base_connected = False
        self._options_connected = False
        self._connected_since_mono["ws1"] = 0.0
        self._connected_since_mono["ws2"] = 0.0
        self.is_enctoken_updated = False

    def update_enctoken(self, new_enctoken):
        with self._ws_lock:
            self._refresh_in_progress = True
            try:
                return self._reconnect_both_locked(
                    new_enctoken, drain=True, reason="enctoken",
                )
            finally:
                self._refresh_in_progress = False
                self._refresh_finished_mono = time.monotonic()

    def _reconnect_both_locked(self, new_token, *, drain, reason):
        if new_token:
            self.encToken = new_token
        # Stop + join before closing so on_connect_base cannot see the old
        # processor thread still alive and skip starting a replacement.
        self.stop_tick_processor()
        if drain:
            while not self.tick_queue.empty():
                try:
                    self.tick_queue.get_nowait()
                except queue.Empty:
                    break
        self._close_connection_locked()
        self._init_kite_ticker_base()
        self._init_kite_ticker_options()
        logger.info("[ZerodhaWS] reconnecting both sockets (reason=%s)", reason)
        ok = False
        try:
            self._kt_base.connect(threaded=True)
            if self._needs_options_ws():
                self._kt_options.connect(threaded=True)
            deadline = time.time() + 30
            while time.time() < deadline:
                if self._base_connected and (
                    not self._needs_options_ws() or self._options_connected
                ):
                    break
                time.sleep(0.1)
            ok = self._base_connected
        except Exception as e:
            logger.error("[ZerodhaWS] reconnect both failed (reason=%s): %s", reason, e)
        if new_token:
            self.is_enctoken_updated = ok
        if ok:
            self._ws_reconnect_counts["ws1"] += 1
            if self._needs_options_ws() and self._options_connected:
                self._ws_reconnect_counts["ws2"] += 1
        self._refresh_finished_mono = time.monotonic()
        logger.info("[ZerodhaWS] reconnect both finished (reason=%s ok=%s)", reason, ok)
        return ok

    def force_reconnect_ws1(self, reason="watchdog"):
        with self._ws_lock:
            if self._refresh_in_progress or self._is_reauthing:
                logger.info("[ZerodhaWS] reconnect ws1 skipped while auth refresh runs")
                return False
            self._socket_reconnecting["ws1"] = True
            ok = False
            try:
                self.stop_tick_processor()
                old = self._kt_base
                self._kt_base = None
                if old:
                    self._retire_socket(old)
                    try:
                        old.close()
                    except Exception as e:
                        logger.debug("[ZerodhaWS] ws1 close failed: %s", e)
                self._base_connected = False
                self._init_kite_ticker_base()
                self._kt_base.connect(threaded=True)
                deadline = time.time() + 15
                while time.time() < deadline and not self._base_connected:
                    time.sleep(0.1)
                ok = self._base_connected
            except Exception as e:
                logger.error("[ZerodhaWS] ws1 reconnect failed: %s", e)
            finally:
                self._socket_reconnecting["ws1"] = False
            if ok:
                self._ws_reconnect_counts["ws1"] += 1
            logger.info("[ZerodhaWS] ws1 reconnect reason=%s ok=%s", reason, ok)
            return ok

    def force_reconnect_ws2(self, reason="watchdog"):
        with self._ws_lock:
            if self._refresh_in_progress or self._is_reauthing:
                logger.info("[ZerodhaWS] reconnect ws2 skipped while auth refresh runs")
                return False
            self._socket_reconnecting["ws2"] = True
            ok = False
            try:
                old = self._kt_options
                self._kt_options = None
                if old:
                    self._retire_socket(old)
                    try:
                        old.close()
                    except Exception as e:
                        logger.debug("[ZerodhaWS] ws2 close failed: %s", e)
                self._options_connected = False
                self._init_kite_ticker_options()
                self._kt_options.connect(threaded=True)
                deadline = time.time() + 15
                while time.time() < deadline and not self._options_connected:
                    time.sleep(0.1)
                ok = self._options_connected
            except Exception as e:
                logger.error("[ZerodhaWS] ws2 reconnect failed: %s", e)
            finally:
                self._socket_reconnecting["ws2"] = False
            if ok:
                self._ws_reconnect_counts["ws2"] += 1
            logger.info("[ZerodhaWS] ws2 reconnect reason=%s ok=%s", reason, ok)
            return ok

    def _retire_socket(self, ws) -> None:
        """Detach and remember a replaced socket so late callbacks are ignored.

        force_reconnect_* closes the old socket and connects a new one; the old
        socket's close/error/ticks can fire afterwards (2026-12-18: two WS2
        reconnects 2 minutes apart). Those late callbacks must not touch the
        new socket's state, subscriptions or the tick processor.
        """
        if ws is None:
            return
        for attr in ("on_connect", "on_close", "on_error", "on_ticks",
                     "on_reconnect", "on_noreconnect"):
            try:
                setattr(ws, attr, lambda *a, **k: None)
            except Exception as exc:
                logger.debug("[ZerodhaWS] detach %s failed: %s", attr, exc)
        self._retired_sockets.append(ws)
        if len(self._retired_sockets) > 16:
            self._retired_sockets = self._retired_sockets[-16:]

    def _is_retired_socket(self, ws) -> bool:
        return ws is not None and any(ws is old for old in self._retired_sockets)

    def force_reconnect_both(self, reason="watchdog"):
        with self._ws_lock:
            if self._refresh_in_progress or self._is_reauthing:
                logger.info("[ZerodhaWS] reconnect both skipped while auth refresh runs")
                return False
            return self._reconnect_both_locked(None, drain=False, reason=reason)

    def restart_tick_processor(self):
        with self._ws_lock:
            self.start_tick_processor()
            return bool(self.processor_thread and self.processor_thread.is_alive())

    def socket_health(self):
        now = time.monotonic()

        def snapshot(name, connected, ticker, expected):
            last = self._last_tick_mono[name]
            since = self._connected_since_mono[name]
            reference = max(last, since)
            age = (now - reference) if reference > 0 else None
            subs = 0
            try:
                if ticker:
                    subs = len(ticker.subscribed_tokens)
            except Exception as e:
                logger.debug("[ZerodhaWS] could not read subscriptions: %s", e)
                subs = 0
            return {
                "connected": bool(connected),
                "expected": bool(expected),
                "age_s": age,
                "subs": subs,
                "reconnecting": bool(self._socket_reconnecting[name]),
                "last_tick": self._last_tick_wall[name],
                "ticks": self._tick_totals[name],
                "reconnects": self._ws_reconnect_counts[name],
            }

        return {
            "ws1": snapshot("ws1", self._base_connected, self._kt_base, True),
            "ws2": snapshot(
                "ws2", self._options_connected, self._kt_options,
                self._needs_options_ws(),
            ),
            "processor_alive": bool(
                self.processor_thread and self.processor_thread.is_alive()
            ),
            "queue_depth": self.tick_queue.qsize(),
            "tick_count": self._tick_count,
            "refresh_in_progress": bool(
                self._refresh_in_progress or self._is_reauthing
            ),
            "refresh_finished_mono": self._refresh_finished_mono or None,
            "last_equity_tick": getattr(
                shared.app_ctx, "last_equity_tick_time", 0.0,
            ),
            "last_options_tick": getattr(
                shared.app_ctx, "last_options_tick_time", 0.0,
            ),
        }

    def refresh_enctoken(self, twofa):
        new_enctoken = self.get_new_enctoken(twofa)
        if new_enctoken:
            self.encToken = new_enctoken
            logger.info("Successfully refreshed enctoken.")
            self.is_enctoken_updated = True
            return True
        else:
            logger.error("Failed to get new enctoken.")
            self.is_enctoken_updated = False
            return False

    def get_new_enctoken(self, twofa):
        session = requests.Session()
        response = session.post('https://kite.zerodha.com/api/login', data={
            "user_id": self.username,
            "password": self.password
        })
        response = session.post('https://kite.zerodha.com/api/twofa', data={
            "request_id": response.json()['data']['request_id'],
            "twofa_value": twofa,
            "user_id": response.json()['data']['user_id']
        })
        enctoken = response.cookies.get('enctoken')
        if enctoken:
            return enctoken
        else:
            raise Exception("Enter valid details !!!!")

    # ─── Tick Processing ────────────────────────────────────────────────

    def start_tick_processor(self):
        if self.processor_thread and self.processor_thread.is_alive():
            if not self.stop_processor:
                return
            self.processor_thread.join(timeout=3)
        self.stop_processor = False
        self.processor_thread = threading.Thread(target=self.process_ticks, daemon=True)
        self.processor_thread.start()

    def signal_tick_processor_stop(self):
        self.stop_processor = True

    def stop_tick_processor(self):
        self.stop_processor = True
        if self.processor_thread:
            self.processor_thread.join(timeout=5)

    def process_ticks(self):
        while not self.stop_processor:
            try:
                tick = self.tick_queue.get(timeout=1)
                self._route_tick(tick)
                self._tick_count += 1
                if self._tick_count % 500 == 0:
                    logger.debug(f"[ZerodhaWS] processed {self._tick_count} ticks, queue depth={self.tick_queue.qsize()}")
            except queue.Empty:
                continue
            except Exception as e:
                logger.error(f"Error processing tick: {e}")

    def _route_tick(self, tick):
        token = tick.get("instrument_token")
        if token is None:
            return

        registry = self.token_registry
        if registry is None:
            self._process_equity_tick_legacy(tick, token)
            return

        info = registry.lookup(token)
        if info is None:
            return

        if info.token_type in (TokenType.EQUITY, TokenType.INDEX, TokenType.COMMODITY, TokenType.GLOBAL_INDEX):
            self._process_equity_tick(tick, info)
        elif info.token_type == TokenType.OPTION:
            self._process_option_tick(tick, info)
        elif info.token_type == TokenType.FUTURE:
            self._process_future_tick(tick, info)

    def _get_parent_object(self, info: TokenInfo) -> Stock | None:
        registry = self.token_registry
        parent = registry.get_parent_object(info.parent_symbol)
        if parent:
            return parent

        for d in [shared.app_ctx.stock_token_obj_dict,
                   shared.app_ctx.index_token_obj_dict,
                   shared.app_ctx.commodity_token_obj_dict,
                   shared.app_ctx.global_indices_token_obj_dict]:
            for t, obj in d.items():
                if obj.stock_symbol == info.parent_symbol:
                    registry.set_parent_object(info.parent_symbol, obj)
                    return obj
        return None

    def _process_equity_tick(self, tick, info: TokenInfo):
        parent = self._get_parent_object(info)
        if parent is None:
            if info.token not in self._unknown_tokens:
                self._unknown_tokens.add(info.token)
                logger.warning(f"[ZerodhaWS] No parent object for equity token {info.token} ({info.parent_symbol}) — tick dropped")
            return
        parent.update_zerodha_data(tick)

        if self.live_stock_engine and info.token_type in (TokenType.EQUITY, TokenType.INDEX):
            self.live_stock_engine.on_tick(parent)

        if info.token_type == TokenType.INDEX:
            spot = tick.get("last_price")
            if spot and spot > 0:
                self._check_recentering(info.parent_symbol, spot)

    def _process_equity_tick_legacy(self, tick, token):
        if token in shared.app_ctx.stock_token_obj_dict:
            stock = shared.app_ctx.stock_token_obj_dict[token]
            stock.update_zerodha_data(tick)
        elif token in shared.app_ctx.index_token_obj_dict:
            index = shared.app_ctx.index_token_obj_dict[token]
            index.update_zerodha_data(tick)

    def _process_option_tick(self, tick, info: TokenInfo):
        parent = self._get_parent_object(info)
        if parent is None:
            if info.token not in self._unknown_tokens:
                self._unknown_tokens.add(info.token)
                logger.warning(f"[ZerodhaWS] No parent object for option token {info.token} ({info.parent_symbol} {info.strike} {info.option_type}) — tick dropped")
            return

        parent.update_option_tick(info.strike, info.option_type, tick)

        now = time.time()
        if now - self._last_aggregate_time[info.parent_symbol] >= self.AGGREGATE_INTERVAL:
            spot = parent.zerodha_data.get("last_price") or parent.ltp
            parent.recompute_options_aggregate(spot_price=spot)
            self._last_aggregate_time[info.parent_symbol] = now

            agg = parent.options_aggregate
            logger.debug(
                f"[ZerodhaWS] {info.parent_symbol} aggregate updated — "
                f"strikes={len(parent.options_live)}, spot={spot}, "
                f"pcr={agg.get('live_pcr', 0):.3f}, "
                f"atm_strike={agg.get('atm_strike')}, "
                f"straddle={agg.get('atm_straddle_premium', 0):.1f}"
            )

            if self.live_options_engine and spot:
                self.live_options_engine.on_aggregate_updated(parent, spot)

    def _process_future_tick(self, tick, info: TokenInfo):
        parent = self._get_parent_object(info)
        if parent is None:
            if info.token not in self._unknown_tokens:
                self._unknown_tokens.add(info.token)
                logger.warning(f"[ZerodhaWS] No parent object for futures token {info.token} ({info.parent_symbol}) — tick dropped")
            return

        expiry_key = futures_expiry_key(parent, info.expiry)
        if expiry_key is None:
            logger.debug(
                "[ZerodhaWS] %s futures expiry %s matches neither current nor "
                "next mdata — tick dropped", info.parent_symbol, info.expiry,
            )
            return
        parent.update_futures_tick(expiry_key, tick)

    def _get_current_expiry(self, parent_symbol):
        if shared.app_ctx.stockExpires:
            return shared.app_ctx.stockExpires[0]
        return None

    # ─── Thread-safe WS send helper ───────────────────────────────────

    def _ws_call(self, fn, *args):
        try:
            from twisted.internet import reactor as _reactor
            if _reactor.running:
                _reactor.callFromThread(fn, *args)
            else:
                fn(*args)
        except Exception as e:
            logger.error(f"[ZerodhaWS] _ws_call failed for {fn.__name__}: {e}")

    # ─── Dynamic Re-centering (uses WS2 — options) ─────────────────────

    def _check_recentering(self, parent_symbol: str, spot_price: float):
        registry = self.token_registry
        if registry is None:
            return

        current_atm = registry.round_to_strike(spot_price, parent_symbol)
        last_atm = self._last_atm.get(parent_symbol)

        if last_atm is None:
            self._last_atm[parent_symbol] = current_atm
            return

        strike_gap = registry.get_strike_gap(parent_symbol)
        strikes_moved = abs(current_atm - last_atm) / strike_gap

        if strikes_moved < self.RECENTER_THRESHOLD_STRIKES:
            return

        self._last_atm[parent_symbol] = current_atm
        new_sub, unsub, mode_changes = registry.recenter_and_get_subscription_changes(
            parent_symbol, spot_price
        )

        ws = self._kt_options
        if unsub and ws and ws.is_connected():
            self._ws_call(ws.unsubscribe, unsub)
        if new_sub and ws and ws.is_connected():
            self._ws_call(ws.subscribe, new_sub)
        for ws_mode, tokens in mode_changes.items():
            if tokens and ws and ws.is_connected():
                self._ws_call(ws.set_mode, ws_mode, tokens)

    def subscribe_options_for_symbol(self, parent_symbol: str, spot_price: float):
        import math
        registry = self.token_registry
        if registry is None:
            logger.error("Token registry not initialized")
            return
        if not spot_price or not math.isfinite(spot_price) or spot_price <= 0:
            logger.error(f"Invalid spot price {spot_price} for {parent_symbol}, skipping option subscription")
            return

        subscribe_tokens, mode_map = registry.initial_subscribe_options(parent_symbol, spot_price)
        if not subscribe_tokens:
            logger.warning(f"No option tokens to subscribe for {parent_symbol}")
            return

        ws = self._kt_options
        if ws and ws.is_connected():
            self._ws_call(ws.subscribe, subscribe_tokens)
            for ws_mode, tokens in mode_map.items():
                self._ws_call(ws.set_mode, ws_mode, tokens)
            self._last_atm[parent_symbol] = registry.round_to_strike(spot_price, parent_symbol)
            logger.info(f"Subscribed {len(subscribe_tokens)} option tokens for {parent_symbol} (WS2)")

    # ─── Live Options Subscription ────────────────────────────────────

    def subscribe_live_options(self, wait_for_ticks: bool = True) -> None:
        """Subscribe Zerodha option tokens on WS2."""
        from common.token_registry import TokenType
        from common.constants import LIVE_OPTIONS_INDICES
        from lib.logging_util import get_logger
        logger = get_logger("zerodha")
        from lib.notification.Notification import TELEGRAM_NOTIFICATIONS

        registry = shared.app_ctx.token_registry
        if registry is None:
            logger.warning("[subscribe_live_options] token_registry not initialised, skip")
            return

        if not self._needs_options_ws():
            logger.info("[subscribe_live_options] options WS not needed (OPTIONS_SOURCE != zerodha/both)")
            return

        if wait_for_ticks:
            import time as _time
            _time.sleep(2)

        total_option_tokens = 0
        option_lines = []

        for token, index_obj in shared.app_ctx.index_token_obj_dict.items():
            symbol = index_obj.stock_symbol
            if symbol not in LIVE_OPTIONS_INDICES:
                continue

            option_tokens = registry.get_tokens_by_type(symbol, TokenType.OPTION)
            if not option_tokens:
                logger.warning(f"[subscribe_live_options] no option tokens registered for {symbol}")
                continue

            spot = index_obj.zerodha_data.get("last_price") or index_obj.ltp
            if not spot or spot <= 0:
                logger.warning(f"[subscribe_live_options] no spot price for {symbol}, skipping")
                continue

            self.subscribe_options_for_symbol(symbol, spot)
            logger.info(f"[subscribe_live_options] option subscription initiated for {symbol} at spot {spot:.0f}")

            subscribed_count = sum(
                len(registry.get_option_tokens_by_zone(symbol, zone))
                for zone in OptionZone
            )
            total_option_tokens += subscribed_count
            option_lines.append(f"  {symbol}: {subscribed_count} tokens (spot {spot:.0f})")

        index_count = len(shared.app_ctx.index_token_obj_dict)
        equity_count = len(shared.app_ctx.stock_token_obj_dict)
        base_count = index_count + (0 if self.index_only_mode else equity_count)
        mode_note = "index-only" if self.index_only_mode else f"{equity_count} equity + {index_count} index"

        summary_lines = [
            "Zerodha WS connected (dual)",
            f"WS1 (base): {base_count} ({mode_note})",
            f"WS2 (options): {total_option_tokens}",
        ]
        summary_lines.extend(option_lines)
        summary_lines.append(f"Total: {base_count + total_option_tokens} (split across 2 WS)")

        TELEGRAM_NOTIFICATIONS.send_notification("\n".join(summary_lines))
        logger.info(f"[subscribe_live_options] subscription complete — WS1: {base_count}, WS2: {total_option_tokens}")

    # ─── Notification ──────────────────────────────────────────────────

    def send_notification(self, stock, direction, buy_quantity, sell_quantity):
        message = f"Alert for {stock.stockName} ({stock.stock_symbol}): "
        message += f"High {direction} pressure. "
        message += f"Buy Quantity: {buy_quantity}, Sell Quantity: {sell_quantity}"
        logger.info(message)
        TELEGRAM_NOTIFICATIONS.send_notification(message)

    # ─── Subscribe / Unsubscribe ───────────────────────────────────────

    def unsubscribe(self, instrument_tokens, ws_name="options"):
        ws = self._kt_options if ws_name == "options" else self._kt_base
        if not ws or not ws.is_connected():
            logger.error(f"Kite Ticker ({ws_name}) is not connected. Cannot unsubscribe.")
            return False
        try:
            ws.unsubscribe(instrument_tokens)
            logger.info(f"Unsubscribed {len(instrument_tokens)} tokens from {ws_name}")
            return True
        except Exception as e:
            logger.error(f"Error unsubscribing from {ws_name}: {e}")
            return False

    # ─── WS1 Callbacks (base — equity + index) ─────────────────────────

    def on_connect_base(self, ws, response):
        if self._is_retired_socket(ws):
            logger.debug("[ZerodhaWS] ignoring stale WS1 callback (socket replaced)")
            return
        self._base_connected = True
        self._connected_since_mono["ws1"] = time.monotonic()
        logger.info(f"WS1 (base) connected. Response: {response}")

        index_tokens = list(shared.app_ctx.index_token_obj_dict.keys())
        equity_tokens = [] if self.index_only_mode else list(shared.app_ctx.stock_token_obj_dict.keys())
        # Futures are base instruments, not options: without this they are
        # registered but never subscribed, so futures_live/capture/analysis stay
        # empty (found live on 2026-11-25: no data:futures_live at all).
        futures_tokens = []
        registry = getattr(self, "token_registry", None)
        if registry is not None:
            futures_tokens = registry.get_all_tokens_of_type(TokenType.FUTURE)
        from common.token_registry import cap_subscription
        all_base_tokens, dropped_base = cap_subscription(
            index_tokens + equity_tokens + futures_tokens, label="WS1 base",
        )
        if dropped_base:
            logger.error(
                "WS1 base subscription over budget — dropped %d futures tokens "
                "(registered futures=%d). Fix registration; see docs/ws-capacity-design.md",
                len(dropped_base), len(futures_tokens),
            )

        self.start_tick_processor()

        if all_base_tokens:
            ws.subscribe(all_base_tokens)
            ws.set_mode(ws.MODE_FULL, all_base_tokens)
            mode_label = (
                "indices only" if self.index_only_mode
                else f"{len(equity_tokens)} stocks + {len(index_tokens)} indices "
                     f"+ {len(futures_tokens)} futures"
            )
            logger.info(f"WS1 (base) subscribed to {len(all_base_tokens)} tokens ({mode_label})")

    def on_close_base(self, ws, code, reason):
        if self._is_retired_socket(ws):
            logger.debug("[ZerodhaWS] ignoring stale WS1 callback (socket replaced)")
            return
        self._base_connected = False
        self._connected_since_mono["ws1"] = 0.0
        logger.info(f"WS1 (base) closed. Code: {code}, Reason: {reason}")
        self.signal_tick_processor_stop()

    def on_error_base(self, ws, code, reason):
        if self._is_retired_socket(ws):
            logger.debug("[ZerodhaWS] ignoring stale WS1 callback (socket replaced)")
            return
        logger.error(f"WS1 (base) error. Code: {code}, Reason: {reason}")
        self.signal_tick_processor_stop()
        if "403" in str(reason):
            self._trigger_reauth()

    def on_reconnect_base(self, ws, attempts_count):
        if self._is_retired_socket(ws):
            logger.debug("[ZerodhaWS] ignoring stale WS1 callback (socket replaced)")
            return
        self.reconnect_attempts = attempts_count
        logger.info(f"WS1 (base) reconnected. Attempt: {attempts_count}")

    def on_noreconnect_base(self, ws):
        if self._is_retired_socket(ws):
            logger.debug("[ZerodhaWS] ignoring stale WS1 callback (socket replaced)")
            return
        self._base_connected = False
        logger.error(f"WS1 (base) — all {self.max_retries} reconnect attempts exhausted")
        try:
            TELEGRAM_NOTIFICATIONS.send_notification(
                f"🚨 <b>Zerodha WS1 (base) DEAD</b> — {self.max_retries} reconnect attempts exhausted.\n"
                "Equity/index ticks have stopped. Options WS may still be alive.",
                parse_mode="HTML",
            )
        except Exception as e:
            logger.debug("[ZerodhaWS] Telegram notify fail on WS1 noreconnect: %s", e)

    # ─── WS2 Callbacks (options only) ──────────────────────────────────

    def on_connect_options(self, ws, response):
        if self._is_retired_socket(ws):
            logger.debug("[ZerodhaWS] ignoring stale WS2 callback (socket replaced)")
            return
        self._options_connected = True
        self._connected_since_mono["ws2"] = time.monotonic()
        logger.info(f"WS2 (options) connected. Response: {response}")
        # On initial startup, option subscription is deferred to
        # _subscribe_options_later() in main.py (waits for WS1 index ticks
        # to provide spot prices).  On enctoken-refresh reconnect, that
        # deferred path does NOT re-fire, so we must re-subscribe here.
        # Guard with a flag to skip the very first connect (handled by the
        # deferred thread) but catch all subsequent connects.
        if self._options_subscribed_once:
            if self.live_options_engine is not None:
                threading.Thread(
                    target=self.subscribe_live_options, args=(False,),
                    daemon=True,
                ).start()
        self._options_subscribed_once = True

    def on_close_options(self, ws, code, reason):
        if self._is_retired_socket(ws):
            logger.debug("[ZerodhaWS] ignoring stale WS2 callback (socket replaced)")
            return
        self._options_connected = False
        self._connected_since_mono["ws2"] = 0.0
        logger.info(f"WS2 (options) closed. Code: {code}, Reason: {reason}")

    def on_error_options(self, ws, code, reason):
        if self._is_retired_socket(ws):
            logger.debug("[ZerodhaWS] ignoring stale WS2 callback (socket replaced)")
            return
        logger.error(f"WS2 (options) error. Code: {code}, Reason: {reason}")
        if "403" in str(reason):
            self._trigger_reauth()

    def on_reconnect_options(self, ws, attempts_count):
        if self._is_retired_socket(ws):
            logger.debug("[ZerodhaWS] ignoring stale WS2 callback (socket replaced)")
            return
        logger.info(f"WS2 (options) reconnected. Attempt: {attempts_count}")
        # Re-subscribe options after reconnect
        if self.live_options_engine is not None:
            import threading
            threading.Thread(target=self.subscribe_live_options, args=(False,), daemon=True).start()

    def on_noreconnect_options(self, ws):
        if self._is_retired_socket(ws):
            logger.debug("[ZerodhaWS] ignoring stale WS2 callback (socket replaced)")
            return
        self._options_connected = False
        logger.error(f"WS2 (options) — all {self.max_retries} reconnect attempts exhausted")
        try:
            TELEGRAM_NOTIFICATIONS.send_notification(
                f"🚨 <b>Zerodha WS2 (options) DEAD</b> — {self.max_retries} reconnect attempts exhausted.\n"
                "Live option ticks have stopped. Option analysis may be stale.",
                parse_mode="HTML",
            )
        except Exception as e:
            logger.debug("[ZerodhaWS] Telegram notify fail on WS2 noreconnect: %s", e)

    # ─── Shared Callbacks ──────────────────────────────────────────────

    def on_ticks(self, ws, ticks):
        """Backward-compatible alias for WS1 ticks (tests and external hooks)."""
        self._ingest_ticks("ws1", ticks)

    def on_ticks_ws1(self, ws, ticks):
        if self._is_retired_socket(ws):
            return
        self._ingest_ticks("ws1", ticks)

    def on_ticks_ws2(self, ws, ticks):
        if self._is_retired_socket(ws):
            return
        self._ingest_ticks("ws2", ticks)

    def _ingest_ticks(self, socket, ticks):
        now_mono = time.monotonic()
        now_wall = time.time()
        self._last_tick_mono[socket] = now_mono
        self._last_tick_wall[socket] = now_wall
        self._tick_totals[socket] += len(ticks)
        if socket == "ws1":
            shared.app_ctx.last_equity_tick_time = now_wall
        else:
            shared.app_ctx.last_options_tick_time = now_wall
        logger.debug("Received %d ticks (%s)", len(ticks), socket)
        for tick in ticks:
            try:
                self.tick_queue.put_nowait(tick)
            except queue.Full:
                token = tick.get("instrument_token")
                info = self.token_registry.lookup(token) if self.token_registry else None
                symbol = info.parent_symbol if info else "unknown"
                logger.warning(f"[ZerodhaWS] tick_queue full — dropping tick for token {token} ({symbol})")

    # ─── Re-auth (shared — both WS share the same enctoken) ────────────

    def _trigger_reauth(self):
        """Get a fresh enctoken and reconnect both WS."""
        if not self._reauth_lock.acquire(blocking=False):
            logger.warning("[ZerodhaWS] re-auth already in progress — skipping duplicate")
            return
        self._is_reauthing = True
        try:
            logger.warning("[ZerodhaWS] 403 Forbidden — enctoken expired, re-authing")
            for kt, label in [(self._kt_base, "base"), (self._kt_options, "options")]:
                if kt:
                    try:
                        kt.stop_retry()
                    except Exception as e:
                        logger.debug("[ZerodhaWS] stop_retry failed for %s: %s", label, e)

            TELEGRAM_NOTIFICATIONS.send_notification(
                "⚠️ <b>Zerodha WS 403 — enctoken expired</b>\n"
                "Attempting automatic re-login via auth_login.py…",
                parse_mode="HTML",
            )

            import subprocess
            import sys
            import os
            script = os.path.join(os.path.dirname(os.path.dirname(__file__)), "auth", "auth_login.py")
            result = subprocess.run(
                [sys.executable, script, "--force"],
                capture_output=True, text=True, timeout=60,
            )
            if result.returncode == 0:
                logger.info("[ZerodhaWS] re-auth succeeded — new enctoken written to .env")
                from dotenv import load_dotenv
                load_dotenv(override=True)
                import common.constants as _c
                from urllib.parse import quote as _quote
                new_token = os.getenv(_c.ENV_ZERODHA_ENC_TOKEN, "")
                if new_token:
                    self.update_enctoken(_quote(new_token, safe=""))
                    self.connect()
                    self.subscribe_live_options(wait_for_ticks=True)
            else:
                logger.error(f"[ZerodhaWS] re-auth failed: {result.stderr[:200]}")
                TELEGRAM_NOTIFICATIONS.send_notification(
                    "🚨 <b>Zerodha re-auth FAILED</b> — manual intervention required",
                    parse_mode="HTML",
                )
        except Exception as e:
            logger.error(f"[ZerodhaWS] re-auth exception: {e}")
        finally:
            self._is_reauthing = False
            self._reauth_lock.release()
