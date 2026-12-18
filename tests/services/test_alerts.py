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
    backfill_structured_payloads,
    classify_alert,
    clear_legacy_text,
    connect,
    decide_telegram_forward,
    get_preferences,
    html_to_text,
    list_alerts,
    mark_all_read,
    mark_read,
    process_job,
    purge_old_alerts,
    set_preferences,
    vacuum_db,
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
    assert "FATAL CRASH" in a["title"]
    assert a["body_text"] == "" and a["body_html"] is None
    payload = json.loads(a["payload_json"])
    assert payload["schema_version"] == 2
    assert payload["structured"]["is_analysis"] is False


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


def test_routing_policy_matrix(monkeypatch):
    monkeypatch.delenv("TELEGRAM_OPS_ENABLED", raising=False)
    # Ops-only: system CRITICAL/HIGH or ops action_required escalate
    assert decide_telegram_forward("system", "CRITICAL", True, "ops_only") is True
    assert decide_telegram_forward("system", "CRITICAL", False, "ops_only") is True
    assert decide_telegram_forward("system", "HIGH", False, "ops_only") is True
    assert decide_telegram_forward("system", "INFO", True, "ops_only") is True
    assert decide_telegram_forward("system", "INFO", False, "ops_only") is False
    assert decide_telegram_forward("system", "CRITICAL", True, "off") is False
    # Trading/signal/paper/session alerts never go to Telegram, any mode/prefs
    for kind in ("intraday", "positional", "live_options", "paper", "session"):
        assert decide_telegram_forward(kind, "CRITICAL", True, "ops_only") is False
        assert decide_telegram_forward(kind, "HIGH", True, "all") is False
        assert decide_telegram_forward(kind, "MEDIUM", False, "critical") is False
    assert decide_telegram_forward("paper", "HIGH", False, "all",
                                   {"telegram.paper_exits": "on"}) is False
    monkeypatch.setenv("TELEGRAM_OPS_ENABLED", "false")
    assert decide_telegram_forward("system", "CRITICAL", True, "ops_only") is False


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
    assert "telegram.paper_exits" not in get_preferences(db)
    prefs = set_preferences(db, {"dup_window_min": 5, "sound": "on"})
    assert prefs["dup_window_min"] == "5" and prefs["sound"] == "on"
    with pytest.raises(ValueError):
        set_preferences(db, {"telegram.paper_exits": "on"})
    with pytest.raises(ValueError):
        set_preferences(db, {"sound": "maybe"})
    with pytest.raises(ValueError):
        set_preferences(db, {"dup_window_min": 500})
    with pytest.raises(ValueError):
        set_preferences(db, {"unknown": "x"})
    # paper exits are dashboard-only (no Telegram preference anymore)
    store = AlertStore(db)
    job = {"chat_type": "intraday", "message": "Paper exit STOP_LOSS", "parse_mode": "HTML",
           "message_type": "general", "alert_kind": "paper", "priority": "HIGH",
           "timestamp": "2026-12-17 10:00:00"}
    rec = process_job(store, job, mode="ops_only", now=NOW)
    assert rec["telegram_forward"] is False


def test_record_telegram_updates_flag_and_error(tmp_path):
    store = AlertStore(tmp_path / "alerts.db")
    rec = process_job(store, _job(), mode="ops_only", now=NOW)
    store.record_telegram(rec["id"], ok=False, chat_type="ops", error="timeout")
    s = alerts_summary(store.path)
    assert s["escalation_failed"] == 1
    store.record_telegram(rec["id"], ok=True, chat_type="ops")
    assert alerts_summary(store.path)["escalation_failed"] == 0
    items = list_alerts(store.path)["items"]
    assert items[0]["telegram_sent"] is True


ANALYSIS_MSG = """🔥 [HIGH] NIFTYNXT50: 72679.25 🔴 (-0.16%)
Score: 122.0 | BEARISH (75.0%)

🟢 BULLISH:
  PCR Extreme: EXTREME_LOW PCR=0.138 ✓confirmed - Excessive call buying - potential reversal up

🔴 BEARISH:
  PCR Bias: Bearish - More calls than puts PCR=0.138 [STRONG/STRENGTHENING]
  OI S/R: Range=72000 - 73000 | S=73000 R=72000

⚪ NEUTRAL:
  IV Rank Extreme: 2026-12-29 IVP=99.6 ATM IV=80.6% (VERY_HIGH)"""


def test_classify_analysis_alert_stores_structured_payload_without_text(tmp_path):
    store = AlertStore(tmp_path / "alerts.db")
    job = {"chat_type": "intraday", "parse_mode": "HTML", "message": ANALYSIS_MSG,
           "message_type": "general", "alert_kind": "intraday",
           "symbol": "NIFTYNXT50", "timestamp": "2026-12-17 10:00:00"}
    rec = process_job(store, job, mode="ops_only", now=NOW)
    assert rec["telegram_forward"] is False
    with connect(store.path) as conn:
        row = conn.execute("SELECT body_text, body_html, payload_json FROM alerts WHERE id = ?",
                           (rec["id"],)).fetchone()
    assert row["body_text"] == "" and row["body_html"] is None
    payload = json.loads(row["payload_json"])
    structured = payload["structured"]
    assert payload["schema_version"] == 2 and structured["is_analysis"] is True
    assert structured["score"] == 122.0 and structured["direction"] == "BEARISH"
    assert structured["conviction_pct"] == 75.0
    assert [f["label"] for f in structured["factors"]["BEARISH"]] == ["PCR Bias"]
    assert structured["levels"]["range"] == "72,000–73,000"
    # search works through structured payload (no body_text)
    assert list_alerts(store.path, q="PCR Bias")["count"] == 1
    item = list_alerts(store.path)["items"][0]
    assert item["body_text"] is None and item["payload"]["structured"]["is_analysis"] is True


def test_composite_setup_payload_parsed(tmp_path):
    store = AlertStore(tmp_path / "alerts.db")
    msg = """🔥 [HIGH] SENSEX: 83180.97 🔴 (-0.49%)
  🎯 RANGE PREMIUM — Iron Condor  [5/6]
  📦 Box: 81500 ←──→ 84000  (3.1% wide)
  ❌ IV overpriced — not confirmed
  ✅ OI walls — Put floor 81500 / Call ceiling 84000
  ✅ Neutral momentum — no volume breakout, no RSI divergence
  ✅ No institutional push — no futures buildup / breakout
  ✅ Max pain magnet — 0.4% below max pain 83500
  ✅ GEX positive regime — POSITIVE MODERATE (+559 Cr)
  ⏱ Mode: 0DTE / Weekly Theta scalp"""
    rec = process_job(store, {"chat_type": "intraday", "message": msg,
                              "alert_kind": "intraday", "priority": "HIGH",
                              "timestamp": "2026-12-17 10:00:00"},
                      mode="ops_only", now=NOW)
    assert rec["kind"] == "intraday" and rec["setup"] == "RANGE_BOUND_SETUP"
    assert rec["direction"] == "NEUTRAL" and rec["score"] is None
    payload = json.loads(rec["payload_json"])["structured"]
    setup = payload["setup_data"]
    assert setup["type"] == "RANGE_BOUND_SETUP" and setup["conditions_met"] == 5
    assert setup["box"]["floor"] == 81500 and setup["box"]["ceiling"] == 84000
    assert setup["mode"] == "0DTE / Weekly Theta scalp"
    assert rec["telegram_forward"] is False


def test_maintenance_backfill_clear_and_purge(tmp_path):
    db = tmp_path / "alerts.db"
    AlertStore(db)
    legacy_ts = (NOW - timedelta(days=200)).isoformat(timespec="seconds")
    recent_ts = NOW.isoformat(timespec="seconds")
    with connect(db) as conn:
        conn.execute(
            "INSERT INTO alerts (ts, kind, priority, source, symbol, title, body_text, body_html, "
            "payload_json, dedupe_hash, dup_count, read, action_required) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,1,0,0)",
            (legacy_ts, "intraday", "MEDIUM", "general", "NIFTYNXT50", "Legacy alert",
             ANALYSIS_MSG, "<b>legacy html</b>", json.dumps({"chat_type": "intraday"}), "h1"),
        )
        conn.execute(
            "INSERT INTO alerts (ts, kind, priority, source, symbol, title, body_text, body_html, "
            "payload_json, dedupe_hash, dup_count, read, action_required) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,1,0,0)",
            (recent_ts, "system", "HIGH", "stale_data", "", "Stale data", "stale", None,
             json.dumps({"schema_version": 2, "structured": {"is_analysis": False}}), "h2"),
        )
        conn.commit()
    assert backfill_structured_payloads(db) == 1
    with connect(db) as conn:
        row = conn.execute("SELECT payload_json FROM alerts WHERE dedupe_hash='h1'").fetchone()
    structured = json.loads(row["payload_json"])["structured"]
    assert structured["is_analysis"] is True and structured["levels"]["range"] == "72,000–73,000"
    assert clear_legacy_text(db) == 2
    with connect(db) as conn:
        legacy = conn.execute("SELECT body_text, body_html FROM alerts WHERE dedupe_hash='h1'").fetchone()
    assert legacy["body_text"] == "" and legacy["body_html"] is None
    assert purge_old_alerts(db, retention_days=90, system_retention_days=180, now=NOW, dry_run=True) == 1
    assert purge_old_alerts(db, retention_days=90, system_retention_days=180, now=NOW) == 1
    vacuum_db(db)
    assert list_alerts(db)["count"] == 1
