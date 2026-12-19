from __future__ import annotations

import logging
import time as _time
from datetime import date, datetime
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest

from lib.market.closes import ClosingIndexProvider
from services.paper_trading import engine
import services.paper_trading.main as pt
from tests.services.test_contract_roller import _setup as roller_setup

IST = ZoneInfo("Asia/Kolkata")


def _dt(hh, mm, ss=0, day=16, month=12, year=2026):
    return datetime(year, month, day, hh, mm, ss, tzinfo=IST)


def test_provider_rejects_pre_cutoff_cache_and_stale_payload(tmp_path, monkeypatch):
    monkeypatch.delenv("CAS_SESSION_ENABLED", raising=False)
    monkeypatch.setenv("CAS_SETTLEMENT_VALIDATION", "true")
    calls = []
    def fetch(symbol):
        calls.append(symbol)
        return 24100.0, {"row": {"last": 24100.0}}
    p = ClosingIndexProvider(root=tmp_path, fetch=fetch, ttl_s=999)
    key = ("NIFTY", "2026-12-16")
    p._cache[key] = (_time.monotonic(), 24000.0, _dt(15, 29, 45))
    assert p.get("NIFTY", "2026-12-16", now=_dt(15, 30, 5)) is None
    assert calls == []
    # legacy validation cutoff is 15:31 => still rejected at 15:30:05
    assert p.get("NIFTY", "2026-12-16", now=_dt(15, 30, 59)) is None
    # after cutoff, stale cache entry invalidated and fresh fetch accepted
    assert p.get("NIFTY", "2026-12-16", now=_dt(15, 31, 1)) == 24100.0
    assert calls == ["NIFTY"]

    # payload date mismatch rejected
    p2 = ClosingIndexProvider(root=tmp_path, fetch=lambda s: (24100.0, {"row": {"tradedDate": "15-Dec-2026"}}), ttl_s=0)
    assert p2.get("NIFTY", "2026-12-16", now=_dt(15, 40)) is None
    # matching payload date accepted; expiryDate is not a quote-publication date
    p3 = ClosingIndexProvider(root=tmp_path, fetch=lambda s: (24100.0, {"row": {"tradedDate": "16-Dec-2026", "expiryDate": "2027-01-28"}}), ttl_s=0)
    assert p3.get("NIFTY", "2026-12-16", now=_dt(15, 40)) == 24100.0
    # nonpositive/NaN rejected
    p4 = ClosingIndexProvider(root=tmp_path, fetch=lambda s: (-1.0, {}), ttl_s=0)
    assert p4.get("NIFTY", "2026-12-16", now=_dt(15, 40)) is None


def test_provider_cas_expiry_cutoff_1535(tmp_path, monkeypatch):
    monkeypatch.setenv("CAS_SESSION_ENABLED", "true")
    monkeypatch.setenv("CAS_SETTLEMENT_VALIDATION", "true")
    calls = []
    p = ClosingIndexProvider(root=tmp_path, fetch=lambda s: (calls.append(s) or (24100.0, {"row": {}})), ttl_s=999)
    assert p.get("NIFTY", "2026-12-16", now=_dt(15, 30, 5)) is None
    assert calls == []
    assert p.get("NIFTY", "2026-12-16", now=_dt(15, 35, 1)) == 24100.0
    assert calls == ["NIFTY"]


def _pos(expiry="2026-12-16", symbol="NIFTY", pid="p1"):
    return SimpleNamespace(position_id=pid, symbol=symbol, expiry=expiry, status="OPEN")


def test_settlement_retry_backoff_state_and_idempotency(tmp_path, monkeypatch):
    state_path = tmp_path / "settlement_state.json"
    monkeypatch.setenv("PAPER_SETTLEMENT_STATE_PATH", str(state_path))
    position = _pos()
    monkeypatch.setattr(pt, "load_open_positions", lambda redis: [position])
    monkeypatch.setattr(pt.engine, "is_past_expiry", lambda pos, now: True)
    evals = []
    closed_calls = []
    def fake_eval(pos, redis, now=None):
        evals.append(now)
        if len(evals) < 5:
            return None
        return SimpleNamespace(status="CLOSED", settlement_source="OFFICIAL_CLOSE",
                               settlement_value=23800.0, settlement_asof_ist=now.isoformat())
    monkeypatch.setattr(pt.engine, "evaluate_position", fake_eval)
    monkeypatch.setattr(pt, "apply_mtm_result", lambda redis, res: (closed_calls.append(res) or True))

    t0 = _dt(15, 30, 5)
    pt.settle_expired_positions(None, t0)
    st = __import__("json").loads(state_path.read_text())
    key = "2026-12-16:NIFTY:2026-12-16"
    assert st[key]["attempts"] == 1 and st[key]["settled"] is False
    assert st[key]["next_retry_epoch"] == pytest.approx(t0.timestamp() + 30)
    # inside backoff -> skipped, no evaluate
    pt.settle_expired_positions(None, _dt(15, 30, 10))
    assert len(evals) == 1
    # 30s elapsed -> second attempt, next delay 60
    pt.settle_expired_positions(None, _dt(15, 30, 36))
    st = __import__("json").loads(state_path.read_text())
    assert st[key]["attempts"] == 2 and st[key]["next_retry_epoch"] == pytest.approx(_dt(15, 30, 36).timestamp() + 60)
    # 60s elapsed -> third, next delay 120
    pt.settle_expired_positions(None, _dt(15, 31, 37))
    st = __import__("json").loads(state_path.read_text())
    assert st[key]["attempts"] == 3 and st[key]["next_retry_epoch"] == pytest.approx(_dt(15, 31, 37).timestamp() + 120)
    # 120s elapsed -> fourth, next delay 300
    pt.settle_expired_positions(None, _dt(15, 33, 38))
    st = __import__("json").loads(state_path.read_text())
    assert st[key]["attempts"] == 4 and st[key]["next_retry_epoch"] == pytest.approx(_dt(15, 33, 38).timestamp() + 300)
    # 300s elapsed -> fifth attempt succeeds
    pt.settle_expired_positions(None, _dt(15, 38, 39))
    st = __import__("json").loads(state_path.read_text())
    assert st[key]["settled"] is True and st[key]["attempts"] == 5
    assert st[key]["settlement_source"] == "OFFICIAL_CLOSE" and st[key]["is_fallback"] is False
    assert len(closed_calls) == 1
    # idempotent: further calls do not re-evaluate
    pt.settle_expired_positions(None, _dt(15, 45, 0))
    assert len(evals) == 5


def test_settlement_fallback_single_alert(tmp_path, monkeypatch, caplog):
    state_path = tmp_path / "settlement_state.json"
    monkeypatch.setenv("PAPER_SETTLEMENT_STATE_PATH", str(state_path))
    position = _pos()
    monkeypatch.setattr(pt, "load_open_positions", lambda redis: [position])
    monkeypatch.setattr(pt.engine, "is_past_expiry", lambda pos, now: True)
    monkeypatch.setattr(pt.engine, "evaluate_position", lambda pos, redis, now=None: SimpleNamespace(
        status="CLOSED", settlement_source="LAST_TICK", settlement_value=23950.0))
    monkeypatch.setattr(pt, "apply_mtm_result", lambda redis, res: True)
    warnings = []
    orig_warn = pt.logger.warning
    pt.logger.warning = lambda msg, *a, **k: (warnings.append(msg % a if a else msg), orig_warn(msg, *a, **k))
    try:
        pt.settle_expired_positions(None, _dt(16, 45, 0))
        pt.settle_expired_positions(None, _dt(16, 46, 0))
    finally:
        pt.logger.warning = orig_warn
    key = "2026-12-16:NIFTY:2026-12-16"
    st = __import__("json").loads(state_path.read_text())
    assert st[key]["is_fallback"] is True and st[key]["settled"] is True and st[key]["alerted"] is True
    assert sum("LAST_TICK fallback" in m for m in warnings) == 1


def test_mtm_cas_flag_and_expiring_filter(monkeypatch):
    monkeypatch.setenv("CAS_SESSION_ENABLED", "true")
    expiring = _pos(expiry="2026-12-22", pid="e")
    nonexp = _pos(expiry="2026-12-24", pid="n")
    monkeypatch.setattr(pt, "load_open_positions", lambda redis: [expiring, nonexp])
    settle_calls, invalid_calls, square_calls = [], [], []
    monkeypatch.setattr(pt, "settle_expired_positions", lambda redis, now: settle_calls.append(now))
    monkeypatch.setattr(pt, "close_invalid_structures", lambda redis, now: invalid_calls.append(now))
    monkeypatch.setattr(pt, "square_off_stale_intraday", lambda redis, now: square_calls.append(now))
    evaluated = []
    monkeypatch.setattr(pt.engine, "evaluate_position", lambda pos, redis, now=None, **kw: (evaluated.append(pos.position_id) or SimpleNamespace(status="CLOSED", position_id=pos.position_id)))
    monkeypatch.setattr(pt, "apply_mtm_result", lambda redis, res: True)
    monkeypatch.setattr(pt, "get_account", lambda redis: SimpleNamespace(unrealized_pnl=0.0))
    monkeypatch.setattr(pt, "save_account", lambda redis, account: None)
    monkeypatch.setattr(pt.engine, "read_spot", lambda redis, symbol: 100.0)
    class Tracker:
        def update(self, *a): pass
        def move_pct(self, *a): return 0.0
    monkeypatch.setenv("CAS_MTM_EXTENDED", "false")
    now = _dt(15, 35, day=22)
    assert pt.mtm_once(None, now, Tracker()) == 0
    assert evaluated == [] and invalid_calls == [] and len(settle_calls) == 1
    monkeypatch.setenv("CAS_MTM_EXTENDED", "true")
    assert pt.mtm_once(None, now, Tracker()) == 1
    assert evaluated == ["n"]
    assert invalid_calls == []


def test_engine_cas_stale_leg_skips_exit(monkeypatch):
    monkeypatch.setenv("CAS_SESSION_ENABLED", "true")
    legs = [
        SimpleNamespace(strike=24000.0, option_type="PE", side="SELL", lots=1,
                        current_premium=10.0, current_source="stale"),
        SimpleNamespace(strike=23900.0, option_type="PE", side="BUY", lots=1,
                        current_premium=5.0, current_source="mid"),
    ]
    position = SimpleNamespace(position_id="p", symbol="NIFTY", expiry="2026-12-24",
                               legs=legs, entry_credit=100.0, mode="positional")
    now = _dt(15, 35, day=21)
    agg = {"expiry": "2026-12-24", "last_updated": str(now.timestamp())}
    class R:
        def hgetall(self, key):
            if key.startswith("data:options_agg"):
                return agg
            return {}
    monkeypatch.setattr(engine, "update_leg_premiums", lambda position, ol, now=None, policy=None: True)
    monkeypatch.setattr(engine, "is_agg_data_stale", lambda agg, now=None: False)
    monkeypatch.setattr("services.common.redis_keys.load_options_live", lambda redis, sym, exp: {"x": 1})
    monkeypatch.setattr(engine, "mark_policy", lambda: "mid")
    out = engine.evaluate_position(position, R(), now=now)
    assert out is position and getattr(position, "status", "OPEN") != "CLOSED"


def test_contract_roller_defers_expiry_pre_roll_under_cas(monkeypatch):
    monkeypatch.setenv("CAS_SESSION_ENABLED", "true")
    roller, manager, registry, _, stock = roller_setup(today=date(2026, 12, 15), nxt=date(2026, 12, 22))
    stock._tick_store.set_options_expiry("2026-12-15")
    manager.reset_mock()
    assert roller.tick_once(datetime(2026, 12, 15, 15, 40)) == []
    manager.unsubscribe.assert_not_called()
    assert roller.tick_once(datetime(2026, 12, 15, 15, 46)) == ["NIFTY"]
    assert stock._tick_store.options_aggregate["expiry"] == "2026-12-22"
