import re
import requests
import json
import os
import time
import datetime
from common.constants import (
    TELEGRAM_INTRADAY_CHAT_ID,
    TELEGRAM_INTRADAY_TOKEN,
    TELEGRAM_POSITIONAL_CHAT_ID,
    TELEGRAM_POSITIONAL_TOKEN,
    TELEGRAM_LIVE_OPTIONS_TOKEN,
    TELEGRAM_LIVE_OPTIONS_CHAT_ID,
    TELEGRAM_URL,
    NOTIFICATION_CHANNEL,
    DISCORD_INTRADAY_WEBHOOK_URL,
    DISCORD_POSITIONAL_WEBHOOK_URL,
    DISCORD_LIVE_OPTIONS_WEBHOOK_URL,
)
from lib.logging_util import get_logger
logger = get_logger("notification")
from services.common.metrics import incr_stock, incr_system, incr_daily


def _html_to_discord(text: str) -> str:
    text = re.sub(r"<b>(.*?)</b>", r"**\1**", text, flags=re.DOTALL)
    text = re.sub(r"<i>(.*?)</i>", r"*\1*", text, flags=re.DOTALL)
    text = re.sub(r"<code>(.*?)</code>", r"`\1`", text, flags=re.DOTALL)
    text = re.sub(r"<pre>(.*?)</pre>", r"```\1```", text, flags=re.DOTALL)
    text = re.sub(r"<[^>]+>", "", text)
    return text


_TELEGRAM_SAFE_TAGS = {"b", "strong", "i", "em", "u", "ins", "s", "strike",
                        "del", "code", "pre", "a", "tg-spoiler", "blockquote"}


def _sanitize_html(text: str) -> str:
    """Sanitize HTML for Telegram's strict parser — removes empty/unsupported tags."""
    text = re.sub(r"<(\w+)>\s*</\1>", "", text)
    text = re.sub(r"&(?!(amp|lt|gt|quot|apos|#\d+);)", "&amp;", text)

    def _replace_tag(m):
        full = m.group(0)
        tag_name = m.group(1).lower()
        if tag_name in _TELEGRAM_SAFE_TAGS:
            return full
        return ""

    text = re.sub(r"</?([a-zA-Z][a-zA-Z0-9-]*)(?:\s[^>]*)?>", _replace_tag, text)
    text = re.sub(r"<(\w+)>\s*</\1>", "", text)
    return text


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

        # When selective Telegram routing is on, routine alerts must never leak
        # to Telegram through the direct-HTTP fallback during a Redis outage.
        mode = os.environ.get("ALERT_TELEGRAM_MODE", "all").strip().lower()
        if mode in ("critical", "off"):
            if not action_required:
                logger.warning("[Notification] Redis unavailable — routine alert not sent directly to Telegram (mode=%s)", mode)
                return False
            alerts_token = os.environ.get("TELEGRAM_ALERTS_TOKEN", "")
            alerts_chat = os.environ.get("TELEGRAM_ALERTS_CHAT_ID", "")
            if alerts_token and alerts_chat:
                payload = {"chat_id": alerts_chat, "text": ("🚨 " + message) if priority == "CRITICAL" else message}
                if parse_mode:
                    if parse_mode.upper() == "HTML":
                        payload["text"] = _sanitize_html(payload["text"])
                    payload["parse_mode"] = parse_mode
                try:
                    resp = requests.post(TELEGRAM_URL + alerts_token + "/sendMessage",
                                         json=payload, timeout=15)
                    return resp.status_code == 200
                except Exception as exc:
                    logger.error("[Notification] critical fallback Telegram failed: %s", exc)
                    return False

        # Fallback: direct HTTP
        channel = NOTIFICATION_CHANNEL.lower()

        if channel in ("discord", "both"):
            webhook = (
                DISCORD_INTRADAY_WEBHOOK_URL
                if cls.is_intraday
                else DISCORD_POSITIONAL_WEBHOOK_URL
            )
            _send_discord(webhook, message, parse_mode)

        if channel in ("telegram", "both"):
            chat_id = TELEGRAM_INTRADAY_CHAT_ID if cls.is_intraday else TELEGRAM_POSITIONAL_CHAT_ID
            token = TELEGRAM_INTRADAY_TOKEN if cls.is_intraday else TELEGRAM_POSITIONAL_TOKEN
            if parse_mode and parse_mode.upper() == "HTML":
                message = _sanitize_html(message)
            payload = {"chat_id": chat_id, "text": message}
            if parse_mode:
                payload["parse_mode"] = parse_mode
            for attempt in range(1, 4):
                try:
                    resp = requests.post(
                        TELEGRAM_URL + token + "/sendMessage",
                        json=payload,
                        timeout=15,
                    )
                    if resp.status_code == 200:
                        logger.info("Message sent directly (Redis fallback)")
                        return True
                    logger.error("Telegram send failed (attempt %d): %d", attempt, resp.status_code)
                    if attempt < 3:
                        from time import sleep as _sleep
                        _sleep(2 ** attempt)
                except (requests.Timeout, requests.ConnectionError) as e:
                    logger.error("Telegram %s (attempt %d)", type(e).__name__, attempt)
                    if attempt < 3:
                        from time import sleep as _sleep
                        _sleep(2 ** attempt)
                except Exception as e:
                    logger.error("Telegram send failed: %s", e, exc_info=True)
                    return False
            return False
        return True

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
        # Primary: Redis stream
        if _notify_via_redis("live_options", message, parse_mode,
                             message_type="live_options", symbol=symbol, extra=extra):
            return

        mode = os.environ.get("ALERT_TELEGRAM_MODE", "all").strip().lower()
        if mode in ("critical", "off"):
            logger.warning("[Notification] Redis unavailable — live-options alert not sent directly to Telegram (mode=%s)", mode)
            return False

        # Fallback: direct HTTP
        channel = NOTIFICATION_CHANNEL.lower()
        if channel in ("discord", "both"):
            _send_discord(DISCORD_LIVE_OPTIONS_WEBHOOK_URL, message, parse_mode)
        if channel in ("telegram", "both"):
            if not TELEGRAM_LIVE_OPTIONS_TOKEN or not TELEGRAM_LIVE_OPTIONS_CHAT_ID:
                logger.debug("Live options Telegram not configured")
                return False
            else:
                try:
                    if parse_mode and parse_mode.upper() == "HTML":
                        message = _sanitize_html(message)
                    resp = requests.post(
                        TELEGRAM_URL + TELEGRAM_LIVE_OPTIONS_TOKEN + "/sendMessage",
                        json={"chat_id": TELEGRAM_LIVE_OPTIONS_CHAT_ID, "text": message, "parse_mode": parse_mode},
                        timeout=10,
                    )
                    if resp.status_code != 200:
                        logger.error(f"Live options send failed: {resp.status_code}: {resp.text}")
                        return False
                    return True
                except Exception as e:
                    logger.error(f"Live options send failed: {e}")
                    return False
        return True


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
    if not action_required:
        logger.warning("[Notification] Redis unavailable — routine alert dropped (%s/%s)", kind, priority)
        return False
    # Critical fallback: direct Telegram to the alerts chat (or chat_type target)
    token = os.environ.get("TELEGRAM_ALERTS_TOKEN", "")
    chat_id = os.environ.get("TELEGRAM_ALERTS_CHAT_ID", "")
    if not (token and chat_id):
        if chat_type == "positional":
            token, chat_id = TELEGRAM_POSITIONAL_TOKEN, TELEGRAM_POSITIONAL_CHAT_ID
        elif chat_type == "live_options":
            token, chat_id = TELEGRAM_LIVE_OPTIONS_TOKEN, TELEGRAM_LIVE_OPTIONS_CHAT_ID
        else:
            token, chat_id = TELEGRAM_INTRADAY_TOKEN, TELEGRAM_INTRADAY_CHAT_ID
    if not (token and chat_id):
        logger.error("[Notification] Redis unavailable and no Telegram target for critical alert")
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
