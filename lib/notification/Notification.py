import requests
import json
import os
import time
import datetime
from common.constants import TELEGRAM_URL
from lib.logging_util import get_logger
logger = get_logger("notification")
from services.common.metrics import incr_stock, incr_system, incr_daily


from lib.notification.text import (  # noqa: E402
    html_to_discord as _html_to_discord,
    sanitize_html as _sanitize_html,
)


def _send_discord(webhook_url: str, message: str, parse_mode: str | None = None) -> bool:
    if not webhook_url:
        return False
    content = _html_to_discord(message) if parse_mode and parse_mode.upper() == "HTML" else message
    if len(content) > 2000:
        content = content[:1997] + "..."
    try:
        resp = requests.post(
            webhook_url,
            json={"content": content},
            timeout=(5, 10),
        )
        if resp.status_code not in (200, 204):
            logger.error("Discord webhook failed: %s: %s", resp.status_code, resp.text)
            return False
        return True
    except Exception as e:
        logger.error("Discord webhook error: %s", e, exc_info=True)
        return False


# ═══════════════════════════════════════════════════════════════════════════
# Redis dispatch — primary notification path.
# All notifications are written to Redis stream "notification:jobs" and
# the notification-service (separate process) reads and sends them.
# Direct HTTP is the fallback when Redis is unavailable.
# ═══════════════════════════════════════════════════════════════════════════

_REDIS_CLIENT = None
_REDIS_AVAILABLE = None  # None=not checked, True/False after first attempt

def _get_redis():
    global _REDIS_CLIENT, _REDIS_AVAILABLE
    if _REDIS_AVAILABLE is False:
        return None
    if _REDIS_CLIENT is None:
        redis_url = os.environ.get("REDIS_URL", "redis://localhost:6379")
        try:
            import redis as _sync_redis
            _REDIS_CLIENT = _sync_redis.from_url(redis_url, decode_responses=True)
            _REDIS_CLIENT.ping()
            _REDIS_AVAILABLE = True
            logger.info(f"[Notification] Redis dispatch active at {redis_url}")
        except Exception as e:
            logger.warning(f"[Notification] Redis unavailable: {e}. Using direct HTTP.")
            _REDIS_AVAILABLE = False
            return None
    return _REDIS_CLIENT

def _notify_via_redis(chat_type: str, message: str, parse_mode=None, message_type="general",
                      symbol=None, extra: dict | None = None) -> bool:
    rc = _get_redis()
    if not rc:
        return False
    try:
        fields = {
            "chat_type": chat_type,
            "message": message,
            "parse_mode": parse_mode or "",
            "message_type": message_type,
            "symbol": symbol or "",
            "timestamp": str(datetime.datetime.now()),
        }
        for key, value in (extra or {}).items():
            if value is None:
                continue
            fields[key] = json.dumps(value) if isinstance(value, (dict, list)) else str(value)
        rc.xadd("notification:jobs", fields, maxlen=1000)
        # Producer-side alert counters
        if symbol:
            incr_stock(symbol, "alerts_attempted")
        incr_system("alerts_attempted")
        incr_daily("alerts_attempted")
        return True
    except Exception as e:
        logger.error("[Notification] Redis dispatch failed: %s", e, exc_info=True)
        return False


class TELEGRAM_NOTIFICATIONS:
    is_production = 0
    is_intraday = True
    dev_notify = False

    @classmethod
    def send_notification(cls, message, parse_mode=None, symbol=None, *,
                          alert_kind=None, priority=None, action_required=False,
                          title=None, link=None, message_type="general", meta=None):
        if not cls.is_production and not cls.dev_notify:
            return

        # Primary: Redis stream → notification-service
        chat_type = "intraday" if cls.is_intraday else "positional"
        extra = None
        if alert_kind or priority or action_required or title or link or meta:
            extra = {"alert_kind": alert_kind, "priority": priority,
                     "action_required": "1" if action_required else "0",
                     "alert_title": title, "link_json": link, "meta_json": meta}
        if _notify_via_redis(chat_type, message, parse_mode, message_type=message_type,
                             symbol=symbol, extra=extra):
            return True

        # Redis unavailable: Telegram is ops-only. Never leak trading/signal/paper
        # alerts to Telegram through the direct-HTTP fallback.
        ops_kind = str(alert_kind or "").strip().lower()
        prio = str(priority or "").strip().upper()
        if not (ops_kind == "system" and (prio in ("CRITICAL", "HIGH") or action_required)):
            logger.warning("[Notification] Redis unavailable — alert not sent to Telegram (ops-only, kind=%s)", ops_kind or "unknown")
            return False
        ops_token = os.environ.get("TELEGRAM_OPS_TOKEN", "") or os.environ.get("TELEGRAM_ALERTS_TOKEN", "")
        ops_chat = os.environ.get("TELEGRAM_OPS_CHAT_ID", "") or os.environ.get("TELEGRAM_ALERTS_CHAT_ID", "")
        if not (ops_token and ops_chat):
            logger.error("[Notification] Redis unavailable and no ops Telegram target configured")
            return False
        payload = {"chat_id": ops_chat, "text": ("🚨 " + message) if prio == "CRITICAL" else message}
        if parse_mode:
            if parse_mode.upper() == "HTML":
                payload["text"] = _sanitize_html(payload["text"])
            payload["parse_mode"] = parse_mode
        for attempt in range(1, 4):
            try:
                resp = requests.post(TELEGRAM_URL + ops_token + "/sendMessage", json=payload, timeout=15)
                if resp.status_code == 200:
                    return True
                logger.error("[Notification] ops fallback Telegram failed (%d): %s", attempt, resp.status_code)
            except Exception as exc:
                logger.error("[Notification] ops fallback Telegram error (%d): %s", attempt, exc)
            if attempt < 3:
                time.sleep(2 ** attempt)
        return False

    @classmethod
    def send_live_options_notification(cls, message, parse_mode="HTML", symbol=None,
                                       alert_kind=None, priority=None,
                                       action_required=False, title=None, link=None,
                                       meta=None):
        if not cls.is_production and not cls.dev_notify:
            return

        extra = None
        if alert_kind or priority or action_required or title or link or meta:
            extra = {"alert_kind": alert_kind, "priority": priority,
                     "action_required": "1" if action_required else "0",
                     "alert_title": title, "link_json": link, "meta_json": meta}
        # Primary: Redis stream → dashboard alert inbox (no Telegram for live options)
        if _notify_via_redis("live_options", message, parse_mode,
                             message_type="live_options", symbol=symbol, extra=extra):
            return True
        logger.warning("[Notification] Redis unavailable — live-options alert dropped (dashboard-only)")
        return False


def notify_alert(message, *, kind="intraday", priority="MEDIUM", symbol=None,
                 action_required=False, title=None, link=None,
                 message_type="general", parse_mode="HTML", chat_type=None,
                 meta=None) -> bool:
    """Structured alert helper: writes extra routing fields to notification:jobs.

    The alert hub (notification-service) classifies/persists and forwards to
    Telegram only when routing says escalate. If Redis is unavailable, only
    action-required alerts fall back to a direct Telegram send (to the alerts
    chat when configured); routine alerts are dropped with a log.
    """
    if chat_type is None:
        chat_type = ("positional" if kind == "positional"
                     else "live_options" if kind == "live_options" else "intraday")
    extra = {
        "alert_kind": kind,
        "priority": priority,
        "action_required": "1" if action_required else "0",
        "alert_title": title,
        "link_json": link,
        "meta_json": meta,
    }
    if _notify_via_redis(chat_type, message, parse_mode, message_type=message_type,
                         symbol=symbol, extra=extra):
        return True
    prio = str(priority or "").strip().upper()
    if not (str(kind).strip().lower() == "system" and (prio in ("CRITICAL", "HIGH") or action_required)):
        logger.warning("[Notification] Redis unavailable — alert dropped (ops-only Telegram, %s/%s)", kind, priority)
        return False
    # Critical ops fallback: direct Telegram to the dedicated ops chat only.
    token = os.environ.get("TELEGRAM_OPS_TOKEN", "") or os.environ.get("TELEGRAM_ALERTS_TOKEN", "")
    chat_id = os.environ.get("TELEGRAM_OPS_CHAT_ID", "") or os.environ.get("TELEGRAM_ALERTS_CHAT_ID", "")
    if not (token and chat_id):
        logger.error("[Notification] Redis unavailable and no ops Telegram target for critical notification")
        return False
    payload = {"chat_id": chat_id, "text": ("🚨 " + message) if priority == "CRITICAL" else message}
    if parse_mode:
        if parse_mode.upper() == "HTML":
            payload["text"] = _sanitize_html(payload["text"])
        payload["parse_mode"] = parse_mode
    for attempt in range(1, 3):
        try:
            resp = requests.post(TELEGRAM_URL + token + "/sendMessage", json=payload, timeout=15)
            if resp.status_code == 200:
                return True
            logger.error("[Notification] critical fallback Telegram failed (%d): %s", attempt, resp.status_code)
        except Exception as exc:
            logger.error("[Notification] critical fallback Telegram error (%d): %s", attempt, exc)
        time.sleep(2 ** attempt)
    return False
