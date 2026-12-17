"""Alert hub core: HTML->text, classifier, routing policy, SQLite store, queries."""
from __future__ import annotations

import json
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from lib.alerts import (
    AlertStore,
    ack_alerts,
    alerts_summary,
    classify_alert,
    decide_telegram_forward,
    get_preferences,
    html_to_text,
    list_alerts,
    mark_all_read,
    mark_read,
    process_job,
    set_preferences,
)

IST = ZoneInfo("Asia/Kolkata")
NOW = datetime(2026, 12, 17, 10, 0, tzinfo=IST)


def test_html_to_text_strips_tags_keeps_lines_and_entities():
    html = "<b>🚨 FATAL CRASH</b><br><code>A &amp; B</code><p>line two</p><div>line three</div>"
    text = html_to_text(html)
    assert "FATAL CRASH" in text
    assert "A & B" in text
    assert "line two\n" in text and "line three" in text
    assert "<" not in text


def test_classify_crash_is_system_critical_action_required():
    a = classify_alert({"chat_type": "intraday", "message": "<b>FATAL CRASH</b> boom",
                        "message_type": "crash"}, now=NOW)
    assert a["kind"] == "system" and a["priority"] == "CRITICAL"
    assert a["action_required"] == 1
    assert a["title"] == "🚨 FATAL CRASH" or "FATAL CRASH" in a["title"]
    assert "FATAL CRASH" in a["body_text"]


def test_classify_stale_data_is_system_high():
    a = classify_alert({"chat_type": "intraday", "message": "STALE DATA NIFTY",
                        "message_type": "stale_data", "symbol": "NIFTY"}, now=NOW)
    assert (a["kind"], a["priority"], a["action_required"]) == ("system", "HIGH", 1)


def test_classify_untagged_watchdog_text_upgrades_to_system_critical():
    a = classify_alert({"chat_type": "intraday", "parse_mode": "HTML",
                        "message": "WS watchdog reconnect (ws2_stall)"}, now=NOW)
    assert a["kind"] == "system" and a["priority"] == "CRITICAL"


def test_classify_explicit_tags_win_over_inference():
    a = classify_alert({"chat_type": "intraday", "message": "hi",
                        "alert_kind": "paper", "priority": "LOW",
                        "action_required": "0", "alert_title": "Custom",
                        "link_json": json.dumps({"page": "positions"}),
                        "timestamp": "2026-12-17 09:15:00"}, now=NOW)
    assert a["kind"] == "paper" and a["priority"] == "LOW"
    assert a["action_required"] == 0 and a["title"] == "Custom"
    assert json.loads(a["link_json"]) == {"page": "positions"}
    assert a["ts"] == "2026-12-17T09:15:00+05:30"


def test_classify_routine_channels():
    li = classify_alert({"chat_type": "live_options", "message": "live"}, now=NOW)
    assert (li["kind"], li["priority"], li["action_required"]) == ("live_options", "MEDIUM", 0)
    pos = classify_alert({"chat_type": "positional", "message": "report"}, now=NOW)
    assert (pos["kind"], pos["priority"]) == ("positional", "MEDIUM")
    intra = classify_alert({"chat_type": "intraday", "message": "RSI signal"}, now=NOW)
    assert (intra["kind"], intra["priority"]) == ("intraday", "MEDIUM")
    paper_entry = classify_alert({"message": "Paper entry NIFTY 4 lots", "chat_type": "intraday"}, now=NOW)
    assert paper_entry["kind"] == "paper" and paper_entry["priority"] == "MEDIUM"
    paper_exit = classify_alert({"message": "Paper exit STOP_LOSS NIFTY", "chat_type": "intraday"}, now=NOW)
    assert paper_exit["kind"] == "paper" and paper_exit["priority"] == "HIGH"


def test_routing_policy_matrix():
    assert decide_telegram_forward("system", "CRITICAL", True, "all") is True
    assert decide_telegram_forward("intraday", "MEDIUM", False, "all") is True
    assert decide_telegram_forward("system", "CRITICAL", True, "off") is False
    # critical mode: only system critical/high, action_required, or paper exits toggle
    assert decide_telegram_forward("system", "CRITICAL", True, "critical") is True
    assert decide_telegram_forward("system", "HIGH", False, "critical") is True
    assert decide_telegram_forward("intraday", "HIGH", False, "critical") is False
    assert decide_telegram_forward("positional", "MEDIUM", False, "critical") is False
    assert decide_telegram_forward("live_options", "MEDIUM", False, "critical") is False
    assert decide_telegram_forward("paper", "MEDIUM", False, "critical") is False
    assert decide_telegram_forward("paper", "HIGH", False, "critical") is False
    assert decide_telegram_forward("paper", "HIGH", False, "critical",
                                   {"telegram.paper_exits": "on"}) is True
    assert decide_telegram_forward("system", "INFO", False, "critical") is False
    # unknown mode fails safe to critical-only
    assert decide_telegram_forward("intraday", "MEDIUM", False, "weird") is False
    assert decide_telegram_forward("system", "CRITICAL", True, "weird") is True


def _job(message="FATAL CRASH x", message_type="crash", chat_type="intraday", **extra):
    return {"chat_type": chat_type, "message": message, "parse_mode": "HTML",
            "message_type": message_type, "symbol": extra.pop("symbol", ""),
            "timestamp": "2026-12-17 10:00:00", **extra}


def test_store_process_dedupe_and_summary(tmp_path):
    store = AlertStore(tmp_path / "alerts.db")
    first = process_job(store, _job(), mode="critical", now=NOW)
    assert first["telegram_forward"] is True and first["duplicate"] is False
    assert first["kind"] == "system" and first["priority"] == "CRITICAL"

    routine = process_job(store, _job(message="RSI alert NIFTY", message_type="general",
                                      chat_type="intraday"), mode="critical", now=NOW)
    assert routine["kind"] == "intraday" and routine["telegram_forward"] is False

    # routine duplicate inside window collapses (dup_count), critical bypasses dedupe
    dup = process_job(store, _job(message="RSI alert NIFTY", message_type="general",
                                  chat_type="intraday"), mode="critical",
                      now=NOW + timedelta(minutes=1))
    assert dup["duplicate"] is True and dup["dup_count"] == 2 and dup["id"] == routine["id"]
    crit2 = process_job(store, _job(), mode="critical", now=NOW + timedelta(minutes=1))
    assert crit2["duplicate"] is False and crit2["id"] != first["id"]

    summary = alerts_summary(store.path)
    assert summary["total"] == 3 and summary["unread"] == 3
    assert summary["by_kind"] == {"system": 2, "intraday": 1}
    assert summary["highest_unread_priority"] == "CRITICAL"
    assert summary["latest_id"] == crit2["id"]


def test_list_filters_pagination_and_read(tmp_path):
    store = AlertStore(tmp_path / "alerts.db")
    for i in range(3):
        process_job(store, _job(message=f"crash {i}", symbol="NIFTY"), mode="critical",
                    now=NOW + timedelta(minutes=i))
    process_job(store, _job(message="RSI alert", message_type="general"), mode="critical", now=NOW)
    page = list_alerts(store.path, limit=2)
    assert page["count"] == 2 and page["has_more"] is True
    page2 = list_alerts(store.path, limit=2, before_id=page["items"][-1]["id"])
    assert page2["count"] == 2 and page2["has_more"] is False
    assert list_alerts(store.path, kind="intraday")["count"] == 1
    assert list_alerts(store.path, escalated=True)["count"] == 3
    assert list_alerts(store.path, symbol="NIFTY")["count"] == 3
    assert list_alerts(store.path, q="crash 1")["count"] == 1
    assert list_alerts(store.path, unread=True)["count"] == 4
    with pytest.raises(ValueError):
        list_alerts(store.path, kind="bogus")

    target_id = page["items"][1]["id"]                    # newest system alert
    assert mark_read(store.path, target_id) is True
    assert alerts_summary(store.path)["unread"] == 3
    assert mark_read(store.path, 9999) is False
    assert mark_all_read(store.path, kind="intraday") == 1
    assert ack_alerts(store.path, [target_id]) == 0       # already read
    assert ack_alerts(store.path, [page2["items"][0]["id"]]) == 1
    assert alerts_summary(store.path)["unread"] == 1


def test_preferences_roundtrip_and_validation(tmp_path):
    db = tmp_path / "alerts.db"
    assert get_preferences(db)["telegram.paper_exits"] == "off"
    prefs = set_preferences(db, {"telegram.paper_exits": "on", "dup_window_min": 5, "sound": "on"})
    assert prefs["telegram.paper_exits"] == "on" and prefs["dup_window_min"] == "5"
    with pytest.raises(ValueError):
        set_preferences(db, {"telegram.paper_exits": "maybe"})
    with pytest.raises(ValueError):
        set_preferences(db, {"dup_window_min": 500})
    with pytest.raises(ValueError):
        set_preferences(db, {"unknown": "x"})
    # paper exit routing follows preference
    store = AlertStore(db)
    job = {"chat_type": "intraday", "message": "Paper exit STOP_LOSS", "parse_mode": "HTML",
           "message_type": "general", "alert_kind": "paper", "priority": "HIGH",
           "timestamp": "2026-12-17 10:00:00"}
    rec = process_job(store, job, mode="critical", now=NOW)
    assert rec["telegram_forward"] is True


def test_record_telegram_updates_flag_and_error(tmp_path):
    store = AlertStore(tmp_path / "alerts.db")
    rec = process_job(store, _job(), mode="critical", now=NOW)
    store.record_telegram(rec["id"], ok=False, chat_type="intraday", error="timeout")
    s = alerts_summary(store.path)
    assert s["escalation_failed"] == 1
    store.record_telegram(rec["id"], ok=True, chat_type="intraday")
    assert alerts_summary(store.path)["escalation_failed"] == 0
    items = list_alerts(store.path)["items"]
    assert items[0]["telegram_sent"] is True
