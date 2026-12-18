"""CLI maintenance for alerts.db (backfill structured payloads, clear text, retention)."""
from __future__ import annotations

import json
import subprocess
import sys
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from lib.alerts import AlertStore, connect

IST = ZoneInfo("Asia/Kolkata")
NOW = datetime(2026, 12, 17, 10, 0, tzinfo=IST)


def test_alert_maintenance_cli(tmp_path):
    db = tmp_path / "alerts.db"
    AlertStore(db)
    old_ts = (NOW - timedelta(days=200)).isoformat(timespec="seconds")
    with connect(db) as conn:
        conn.execute(
            "INSERT INTO alerts (ts, kind, priority, source, symbol, title, body_text, "
            "payload_json, dedupe_hash, dup_count, read, action_required) "
            "VALUES (?,?,?,?,?,?,?,?,?,1,0,0)",
            (old_ts, "intraday", "MEDIUM", "general", "NIFTY", "Old alert",
             "Score: 90.0 | BEARISH (70.0%)\n\n🔴 BEARISH:\n  PCR Bias: Bearish [STRONG]",
             json.dumps({"chat_type": "intraday"}), "h-old"),
        )
        conn.execute(
            "INSERT INTO alerts (ts, kind, priority, source, symbol, title, body_text, "
            "payload_json, dedupe_hash, dup_count, read, action_required) "
            "VALUES (?,?,?,?,?,?,?,?,?,1,0,0)",
            (NOW.isoformat(timespec="seconds"), "intraday", "HIGH", "general", "SENSEX",
             "New alert", "", json.dumps({"schema_version": 2, "structured": {
                 "is_analysis": True, "symbol": "SENSEX", "factors": {},
             }}), "h-new"),
        )
        conn.commit()

    script = Path(__file__).resolve().parents[2] / "scripts" / "alert_maintenance.py"
    proc = subprocess.run(
        [sys.executable, str(script), "--db", str(db), "--backfill", "--clear-text",
         "--purge", "--retention-days", "90", "--system-retention-days", "180", "--vacuum"],
        capture_output=True, text=True, check=False,
    )
    assert proc.returncode == 0, proc.stderr
    out = json.loads(proc.stdout)
    assert out["backfilled"] == 1 and out["text_cleared"] == 1 and out["purged"] == 1
    assert out["rows"] == 1
    with connect(db) as conn:
        row = conn.execute("SELECT body_text, body_html, payload_json FROM alerts").fetchone()
    assert row["body_text"] == "" and row["body_html"] is None
    payload = json.loads(row["payload_json"])
    assert payload["schema_version"] == 2 and payload["structured"]["is_analysis"] is True
