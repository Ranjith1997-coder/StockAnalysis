from __future__ import annotations

from datetime import datetime, timedelta, time

import pandas as pd

from lib.atomic_write import atomic_write_parquet
from tools.options_backtest.loader import Snapshot
from tools.shadow.session_health import check_snapshots
from tools.shadow.s_a_runner import quote_telemetry
from tools.strategy_lab.book import DayBook, Quote


def _snap(ts, *, bid=100.0, ask=101.0, ltp=100.5, spot=20000.0, expiry="2026-12-24"):
    frame = pd.DataFrame([
        {"strike": 20000.0, "side": "CE", "ltp": ltp, "bid": bid, "ask": ask, "oi": 1000},
        {"strike": 20000.0, "side": "PE", "ltp": ltp, "bid": bid, "ask": ask, "oi": 1000},
    ])
    return Snapshot(
        snapshot_id=ts.isoformat(), ts=ts, spot=spot, frame=frame,
        ctx={"atm_strike": 20000.0, "expiry": expiry},
    )


def _session(end=time(14, 5), step_s=60):
    start = datetime(2026, 12, 18, 9, 15)
    end_dt = datetime.combine(start.date(), end)
    out = []
    t = start
    while t <= end_dt:
        out.append(_snap(t))
        t += timedelta(seconds=step_s)
    return out


def test_clean_session_health_passes():
    h = check_snapshots(_session())
    assert h.ok is True
    assert h.reasons == ()
    assert h.entry_quote_ok and h.exit_quote_ok
    assert h.max_gap_s is not None and h.max_gap_s <= 90


def test_stalled_gap_is_quarantined():
    snaps = [s for s in _session() if not (time(10, 20) <= s.ts.time() <= time(10, 30))]
    h = check_snapshots(snaps)
    assert h.ok is False
    assert "snapshot_gap_gt_max" in h.reasons


def test_bad_entry_quotes_are_quarantined():
    snaps = _session()
    snaps = [
        _snap(s.ts, bid=0.0, ask=101.0) if s.ts.time() == time(9, 45) else s
        for s in snaps
    ]
    h = check_snapshots(snaps)
    assert h.ok is False
    assert "entry_quotes_not_two_sided" in h.reasons


def test_truncated_capture_missing_exit_is_quarantined():
    snaps = [s for s in _session() if s.ts.time() < time(10, 50)]
    h = check_snapshots(snaps)
    assert h.ok is False
    assert "missing_exit_snapshot" in h.reasons


def test_missing_expiry_is_quarantined():
    snaps = _session()
    snaps = [
        _snap(s.ts, expiry="") if s.ts.time() == time(9, 45) else s
        for s in snaps
    ]
    h = check_snapshots(snaps)
    assert h.ok is False
    assert "missing_expiry" in h.reasons


def test_quote_telemetry_records_l1_spread_oi_and_i15():
    quotes = [{
        (26000.0, "CE"): Quote(ltp=100.0, bid=99.0, ask=101.0, oi=1000.0),
        (26500.0, "CE"): Quote(ltp=50.0, bid=49.75, ask=50.25, oi=500.0),
    }]
    book = DayBook(
        symbol="BANKNIFTY", date="2026-12-18", expiry="2026-12-24", lot_size=15,
        times=[datetime(2026, 12, 18, 9, 45)], spots=[26000.0],
        straddles=[250.0], quotes=quotes,
    )
    tele = quote_telemetry(book, 0, 26000.0, 26500.0)
    assert tele["i15_pass"] is True
    assert tele["leg_short_bid"] == 99.0 and tele["leg_short_ask"] == 101.0
    assert tele["leg_short_oi"] == 1000.0
    assert tele["leg_short_spread_pct"] > 0
    bad_book = DayBook(
        symbol="BANKNIFTY", date="2026-12-18", expiry="2026-12-24", lot_size=15,
        times=[datetime(2026, 12, 18, 9, 45)], spots=[26000.0],
        straddles=[250.0],
        quotes=[{(26000.0, "CE"): Quote(ltp=100.0, bid=90.0, ask=100.0, oi=1000.0),
                 (26500.0, "CE"): Quote(ltp=50.0, bid=49.75, ask=50.25, oi=500.0)}],
    )
    assert quote_telemetry(bad_book, 0, 26000.0, 26500.0)["i15_pass"] is False


def test_atomic_write_parquet_roundtrip(tmp_path):
    path = tmp_path / "ledger.parquet"
    frame = pd.DataFrame({"a": [1, 2], "b": ["x", "y"]})
    atomic_write_parquet(frame, path)
    assert not path.with_name(path.name + ".tmp").exists()
    assert pd.read_parquet(path).to_dict("list") == {"a": [1, 2], "b": ["x", "y"]}
