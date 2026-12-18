"""Unit tests for ops-only Telegram fallback in notification/Notification.py."""
from __future__ import annotations

from unittest.mock import MagicMock, patch

import pytest
import requests as req_lib

from lib.notification.Notification import TELEGRAM_NOTIFICATIONS


@pytest.fixture(autouse=True)
def reset_production():
    TELEGRAM_NOTIFICATIONS.is_production = 0
    yield
    TELEGRAM_NOTIFICATIONS.is_production = 0


@pytest.fixture(autouse=True)
def mock_redis_dispatch():
    with patch("lib.notification.Notification._notify_via_redis", return_value=False):
        yield


@pytest.fixture
def ops_env(monkeypatch):
    monkeypatch.setenv("TELEGRAM_OPS_TOKEN", "ops-token")
    monkeypatch.setenv("TELEGRAM_OPS_CHAT_ID", "ops-chat")


def _set_production(value: int):
    TELEGRAM_NOTIFICATIONS.is_production = value


class TestSendNotificationOpsFallback:
    def test_no_op_when_not_in_production(self):
        _set_production(0)
        with patch("lib.notification.Notification.requests.post") as mock_post:
            result = TELEGRAM_NOTIFICATIONS.send_notification("hello")
        mock_post.assert_not_called()
        assert result is None

    def test_non_ops_alert_never_falls_back_to_telegram(self, ops_env):
        _set_production(1)
        with patch("lib.notification.Notification.requests.post") as mock_post:
            result = TELEGRAM_NOTIFICATIONS.send_notification(
                "RSI signal", alert_kind="intraday", priority="HIGH", action_required=True)
        mock_post.assert_not_called()
        assert result is False

    def test_ops_critical_sends_to_ops_chat(self, ops_env, monkeypatch):
        _set_production(1)
        ok_resp = MagicMock(status_code=200)
        with patch("lib.notification.Notification.requests.post", return_value=ok_resp) as mock_post:
            result = TELEGRAM_NOTIFICATIONS.send_notification(
                "FATAL CRASH", parse_mode="HTML", alert_kind="system", priority="CRITICAL",
                action_required=True)
        assert result is True
        _, kwargs = mock_post.call_args
        assert kwargs["json"]["chat_id"] == "ops-chat"
        assert kwargs["json"]["parse_mode"] == "HTML"
        assert "ops-token" in mock_post.call_args[0][0]

    def test_ops_retries_on_non_200_and_succeeds(self, ops_env):
        _set_production(1)
        fail_resp = MagicMock(status_code=500, text="Server Error")
        ok_resp = MagicMock(status_code=200)
        with patch("lib.notification.Notification.requests.post",
                   side_effect=[fail_resp, ok_resp]) as mock_post, patch("time.sleep"):
            result = TELEGRAM_NOTIFICATIONS.send_notification(
                "ops", alert_kind="system", priority="HIGH")
        assert result is True and mock_post.call_count == 2

    def test_ops_returns_false_after_all_retries(self, ops_env):
        _set_production(1)
        fail_resp = MagicMock(status_code=500, text="Server Error")
        with patch("lib.notification.Notification.requests.post", return_value=fail_resp), \
             patch("time.sleep"):
            result = TELEGRAM_NOTIFICATIONS.send_notification(
                "ops", alert_kind="system", priority="CRITICAL")
        assert result is False

    def test_ops_retries_on_timeout(self, ops_env):
        _set_production(1)
        ok_resp = MagicMock(status_code=200)
        with patch("lib.notification.Notification.requests.post",
                   side_effect=[req_lib.Timeout, req_lib.Timeout, ok_resp]), patch("time.sleep"):
            result = TELEGRAM_NOTIFICATIONS.send_notification(
                "ops", alert_kind="system", priority="HIGH")
        assert result is True

    def test_ops_no_target_returns_false(self, monkeypatch):
        monkeypatch.delenv("TELEGRAM_OPS_TOKEN", raising=False)
        monkeypatch.delenv("TELEGRAM_ALERTS_TOKEN", raising=False)
        _set_production(1)
        with patch("lib.notification.Notification.requests.post") as mock_post:
            result = TELEGRAM_NOTIFICATIONS.send_notification(
                "ops", alert_kind="system", priority="CRITICAL")
        mock_post.assert_not_called()
        assert result is False


class TestLiveOptionsNotification:
    def test_no_op_when_not_in_production(self):
        _set_production(0)
        with patch("lib.notification.Notification.requests.post") as mock_post:
            result = TELEGRAM_NOTIFICATIONS.send_live_options_notification("alert")
        mock_post.assert_not_called()
        assert result is None

    def test_redis_success_returns_true(self):
        _set_production(1)
        with patch("lib.notification.Notification._notify_via_redis", return_value=True):
            assert TELEGRAM_NOTIFICATIONS.send_live_options_notification("alert") is True

    def test_redis_failure_is_dashboard_only_no_http(self):
        _set_production(1)
        with patch("lib.notification.Notification.requests.post") as mock_post:
            result = TELEGRAM_NOTIFICATIONS.send_live_options_notification("alert")
        mock_post.assert_not_called()
        assert result is False


class TestNotifyAlertOpsFallback:
    def test_paper_exit_never_falls_back(self, ops_env):
        from lib.notification.Notification import notify_alert
        with patch("lib.notification.Notification.requests.post") as mock_post:
            result = notify_alert("Paper exit", kind="paper", priority="HIGH", action_required=True)
        mock_post.assert_not_called()
        assert result is False

    def test_system_critical_falls_back_to_ops_chat(self, ops_env):
        ok_resp = MagicMock(status_code=200)
        from lib.notification.Notification import notify_alert
        with patch("lib.notification.Notification.requests.post", return_value=ok_resp) as mock_post, \
             patch("time.sleep"):
            result = notify_alert("FATAL CRASH", kind="system", priority="CRITICAL", action_required=True)
        assert result is True
        assert mock_post.call_args[1]["json"]["chat_id"] == "ops-chat"
