"""UI alerts API + hub job handling."""
from __future__ import annotations

import importlib.util
import sys
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from fastapi.testclient import TestClient

from lib.alerts import AlertStore, process_job
from services.ui.auth import hash_password
from services.ui.main import create_app
from services.ui.settings import Settings
from tests.services.ui_fakes import FakeRedis

IST = ZoneInfo("Asia/Kolkata")
NOW = datetime(2026, 12, 17, 10, 0, tzinfo=IST)
PASSWORD = "test-password"

SPEC = importlib.util.spec_from_file_location(
    "notification_service_main",
    Path(__file__).resolve().parents[2] / "services" / "notification-service" / "main.py",
)
notif_main = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = notif_main
SPEC.loader.exec_module(notif_main)


def _job(message, message_type="general", chat_type="intraday", **extra):
    return {"chat_type": chat_type, "message": message, "parse_mode": "HTML",
            "message_type": message_type, "symbol": extra.pop("symbol", ""),
            "timestamp": "2026-12-17 10:00:00", **extra}


def _make(tmp_path: Path):
    settings = Settings(data_dir=tmp_path / "data", static_dir=tmp_path / "static",
                        password_hash=hash_password(PASSWORD),
                        session_secret="unit-test-session-secret-0123456789abcdef",
                        cookie_secure=False)
    redis = FakeRedis()
    client = TestClient(create_app(settings=settings, redis=redis))
    resp = client.post("/api/v1/auth/login", json={"password": PASSWORD})
    assert resp.status_code == 200
    csrf = resp.json()["csrf"]
    store = AlertStore(Path(settings.data_dir) / "alerts.db")
    return client, redis, settings, csrf, store


def test_alerts_endpoints_list_summary_and_read(tmp_path):
    client, redis, settings, csrf, store = _make(tmp_path)
    process_job(store, _job("<b>FATAL CRASH</b> traceback", message_type="crash",
                            symbol="SYSTEM"), mode="critical", now=NOW)
    process_job(store, _job("RSI alert <b>NIFTY</b>"), mode="critical", now=NOW)
    process_job(store, _job("Paper exit <b>NIFTY</b>", alert_kind="paper",
                            priority="HIGH"), mode="critical", now=NOW)

    anon = TestClient(client.app)
    assert anon.get("/api/v1/alerts").status_code == 401
    listed = client.get("/api/v1/alerts").json()
    assert listed["count"] == 3
    assert client.get("/api/v1/alerts?kind=intraday").json()["count"] == 1
    assert client.get("/api/v1/alerts?escalated=true").json()["count"] == 1
    assert client.get("/api/v1/alerts?kind=bogus").status_code == 422
    summary = client.get("/api/v1/alerts/summary").json()
    assert summary["unread"] == 3 and summary["highest_unread_priority"] == "CRITICAL"
    overview = client.get("/api/v1/overview").json()
    assert overview["alert_summary"]["unread"] == 3
    assert overview["alert_summary"]["latest_id"] == summary["latest_id"]

    first = listed["items"][0]
    headers = {"X-CSRF-Token": csrf}
    assert client.post(f"/api/v1/alerts/{first['id']}/read").status_code == 403
    ok = client.post(f"/api/v1/alerts/{first['id']}/read", headers=headers)
    assert ok.status_code == 200
    assert client.post("/api/v1/alerts/99999/read", headers=headers).status_code == 404
    read_all = client.post("/api/v1/alerts/read-all", headers=headers, json={"kind": "intraday"})
    assert read_all.status_code == 200
    assert client.get("/api/v1/alerts?unread=true").json()["count"] == 1
    ack = client.post("/api/v1/alerts/ack", headers=headers,
                      json={"ids": [listed["items"][2]["id"]]})
    assert ack.json()["updated"] == 1
    assert client.get("/api/v1/alerts/summary").json()["unread"] == 0


def test_alerts_preferences_and_test_escalation(tmp_path):
    client, redis, settings, csrf, _store = _make(tmp_path)
    headers = {"X-CSRF-Token": csrf}
    prefs = client.get("/api/v1/alerts/preferences").json()["preferences"]
    assert prefs["telegram.paper_exits"] == "off"
    put = client.put("/api/v1/alerts/preferences", headers=headers,
                     json={"updates": {"telegram.paper_exits": "on"}})
    assert put.status_code == 200 and put.json()["preferences"]["telegram.paper_exits"] == "on"
    bad = client.put("/api/v1/alerts/preferences", headers=headers,
                     json={"updates": {"telegram.paper_exits": "maybe"}})
    assert bad.status_code == 422
    assert client.post("/api/v1/alerts/test-escalation").status_code == 403
    test_esc = client.post("/api/v1/alerts/test-escalation", headers=headers)
    assert test_esc.status_code == 200 and test_esc.json()["queued"] is True
    stream = [f for s, f in redis.streams if s == "notification:jobs"]
    assert stream and stream[-1]["priority"] == "CRITICAL"
    assert stream[-1]["alert_kind"] == "system" and stream[-1]["action_required"] == "1"


def test_hub_handle_job_routes_by_mode(tmp_path):
    store = AlertStore(tmp_path / "alerts.db")
    sent = []

    def fake_notify(alert, job):
        sent.append((alert["id"], alert["kind"], alert["priority"]))
        return True, "alerts"

    class _Rc:
        def __init__(self):
            self.published = []
        def publish(self, channel, payload):
            self.published.append((channel, payload))

    rc = _Rc()
    routine = notif_main.handle_job(rc, store, _job("RSI signal <b>NIFTY</b>"), "critical", fake_notify)
    assert routine["telegram_forward"] is False
    assert sent == []
    crash = notif_main.handle_job(rc, store, _job("<b>FATAL CRASH</b> boom", message_type="crash"),
                                  "critical", fake_notify)
    assert crash["telegram_forward"] is True and crash["_telegram_ok"] is True
    assert sent == [(crash["id"], "system", "CRITICAL")]
    paper = notif_main.handle_job(rc, store, _job("Paper exit STOP_LOSS",
                                                  alert_kind="paper", priority="HIGH"),
                                  "critical", fake_notify)
    assert paper["telegram_forward"] is False and len(sent) == 1
    # mode=all (AL-1 validation): routine alerts are forwarded as well
    t2 = notif_main.handle_job(rc, store, _job("RSI signal 2 <b>NIFTY</b>"), "all", fake_notify)
    assert t2["telegram_forward"] is True and len(sent) == 2
    # failed escalation is recorded on the alert
    fail = notif_main.handle_job(rc, store, _job("<b>FATAL CRASH</b> again", message_type="crash"),
                                 "critical", lambda a, j: (False, "alerts"))
    assert fail["_telegram_ok"] is False
    from lib.alerts import alerts_summary
    assert alerts_summary(store.path)["escalation_failed"] == 1
    assert len(rc.published) == 5 and rc.published[0][0] == "alerts:new"
