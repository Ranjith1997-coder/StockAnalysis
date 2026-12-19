from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from lib.market.session import get_schedule
from services.market_data.chain_recorder import ChainRecorder
from tests.services.ui_fakes import FakeRedis
from tools.market.cas_probe import (
    append_jsonl, collect_close_sample, collect_tick_sample,
)

IST = ZoneInfo("Asia/Kolkata")


def test_probe_tracks_tick_movement_and_expiry_flag(tmp_path):
    r = FakeRedis()
    r.hset("data:tick:NIFTY", mapping={"last_price": "25800", "timestamp": "15:29:00", "tick_count": "10"})
    r.hset("data:futures_live:NIFTY", mapping={"current_ltp": "25850", "current_oi": "1000", "next_ltp": "25900"})
    r.hset("data:options_agg:NIFTY", mapping={"expiry": "2026-12-22"})
    r.hset("data:options_live:NIFTY:2026-12-22", mapping={
        "25800_CE": json.dumps({"ltp": 100, "recv_ts": 1000}),
        "25800_PE": json.dumps({"ltp": 90, "recv_ts": 1001}),
    })
    t1 = datetime(2026, 12, 22, 15, 29, tzinfo=IST)
    row1, state1 = collect_tick_sample(r, t1, "2026-12-22", prev_state=None, symbols=("NIFTY",))
    n = row1["symbols"]["NIFTY"]
    assert n["options"]["is_expiring"] is True and n["options"]["row_count"] == 2
    assert n["spot"]["last_price"] == 25800.0 and n["options"]["last_recv_ts"] == 1001.0
    assert row1["changes"] == {"spot": [], "futures": [], "options": []}

    r.hset("data:tick:NIFTY", mapping={"last_price": "25810", "timestamp": "15:35:00", "tick_count": "11"})
    r.delete("data:options_live:NIFTY:2026-12-22")
    r.hset("data:options_live:NIFTY:2026-12-22", mapping={
        "25800_CE": json.dumps({"ltp": 95, "recv_ts": 1200}),
    })
    t2 = datetime(2026, 12, 22, 15, 35, tzinfo=IST)
    row2, _ = collect_tick_sample(r, t2, "2026-12-22", prev_state=state1, symbols=("NIFTY",))
    assert "NIFTY" in row2["changes"]["spot"]
    assert "NIFTY" in row2["changes"]["options"]
    assert row2["symbols"]["NIFTY"]["options"]["row_count"] == 1
    out = tmp_path / "probe.jsonl"
    append_jsonl(out, row1); append_jsonl(out, row2)
    lines = out.read_text().strip().splitlines()
    assert len(lines) == 2 and json.loads(lines[0])["kind"] == "ticks"


def test_probe_close_sample_readonly():
    class P:
        def get(self, sym, date_str, now=None):
            return {"NIFTY": 25750.0, "BANKNIFTY": None}.get(sym)
    row = collect_close_sample(P(), "2026-12-22", datetime(2026, 12, 22, 15, 40, tzinfo=IST),
                               symbols=("NIFTY", "BANKNIFTY"))
    assert row["kind"] == "close"
    assert row["symbols"]["NIFTY"] == {"value": 25750.0, "available": True}
    assert row["symbols"]["BANKNIFTY"]["available"] is False


def test_empty_override_days_file_resolves_normal_schedule(tmp_path):
    p = tmp_path / "session_overrides.yaml"
    p.write_text("version: 1\ndays: {}\n")
    sched = get_schedule(datetime(2026, 12, 21, 10, 0, tzinfo=IST), overrides_path=p,
                         trading_day=True)
    assert sched.phase.value == "OPEN"


def test_market_data_publishes_ticks_outside_chain_recorder_window(tmp_path, monkeypatch):
    """Snapshot publisher has no 15:30 gate; chain recorder stops at 15:30 by default."""
    src = Path("services/market_data/snapshot_publisher.py").read_text()
    assert "15, 30" not in src and "15:30" not in src
    monkeypatch.delenv("CAS_SESSION_ENABLED", raising=False)
    monkeypatch.delenv("CAS_CAPTURE_EXTENDED", raising=False)
    import services.market_data.chain_recorder as cr
    monkeypatch.setattr(cr, "is_trading_day", lambda d=None: True)
    rec = ChainRecorder([], root=tmp_path)
    assert rec._capture_window(datetime(2026, 12, 21, 15, 35)) is None
