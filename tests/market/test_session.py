from __future__ import annotations

from datetime import datetime, time as dtime, timezone
from zoneinfo import ZoneInfo

import pytest
import yaml

from lib.market.session import (
    BASE_EXPECTED_SNAPSHOTS_PER_SYMBOL,
    SessionPhase,
    get_schedule,
    phase,
)

IST = ZoneInfo("Asia/Kolkata")


def _dt(hh, mm, day=21):
    return datetime(2026, 12, day, hh, mm, tzinfo=IST)


@pytest.fixture
def cas_on(monkeypatch):
    monkeypatch.setenv("CAS_SESSION_ENABLED", "true")
    monkeypatch.delenv("CAS_CAPTURE_EXTENDED", raising=False)


def test_cas_phase_boundaries_non_expiry(cas_on):
    expected = {
        (9, 14): SessionPhase.PRE_OPEN,
        (9, 15): SessionPhase.OPEN,
        (15, 29): SessionPhase.OPEN,
        (15, 30): SessionPhase.CAS_REFERENCE,
        (15, 31): SessionPhase.CAS_ENTRY,
        (15, 35): SessionPhase.CAS_ENTRY,
        (15, 36): SessionPhase.CAS_MATCH,
        (15, 39): SessionPhase.CAS_MATCH,
        (15, 40): SessionPhase.FNO_EXTENDED,
        (15, 44): SessionPhase.FNO_EXTENDED,
        (15, 45): SessionPhase.POST_CLOSE,
        (15, 46): SessionPhase.POST_CLOSE,
    }
    for (hh, mm), want in expected.items():
        sched = get_schedule(_dt(hh, mm), symbol="NIFTY", expiry="2026-12-24",
                             trading_day=True)
        assert sched.phase is want, (hh, mm)
        assert sched.regime == "CAS_2026_12_07"
        assert str(sched.cash_cas_end) == "15:40:00"
        assert str(sched.fno_close) == "15:45:00"
        assert sched.contract_close == dtime(15, 45)
        assert sched.index_close_publish_after == dtime(15, 46)
        assert sched.expected_chain_snapshots == BASE_EXPECTED_SNAPSHOTS_PER_SYMBOL


def test_cas_expiry_vs_nonexpiring_contract_close(cas_on):
    expiring = get_schedule(_dt(15, 29, 22), symbol="NIFTY", expiry="2026-12-22",
                            trading_day=True)
    assert expiring.is_expiry_day is True
    assert expiring.phase is SessionPhase.OPEN
    assert expiring.contract_close == dtime(15, 30)
    assert expiring.fno_close == dtime(15, 45)
    assert expiring.index_close_publish_after == dtime(15, 35)
    assert expiring.regime == "CAS_2026_12_07"

    next_exp = get_schedule(_dt(15, 29, 22), symbol="NIFTY", expiry="2026-12-29",
                            trading_day=True)
    assert next_exp.is_expiry_day is False
    assert next_exp.contract_close == dtime(15, 45)
    assert next_exp.phase is SessionPhase.OPEN
    assert expiring.expected_chain_snapshots == BASE_EXPECTED_SNAPSHOTS_PER_SYMBOL
    assert next_exp.expected_chain_snapshots == BASE_EXPECTED_SNAPSHOTS_PER_SYMBOL


def test_cas_capture_extended_flag_changes_expected_snapshots(cas_on, monkeypatch):
    base = get_schedule(_dt(10, 0), trading_day=True)
    assert base.expected_chain_snapshots == BASE_EXPECTED_SNAPSHOTS_PER_SYMBOL
    monkeypatch.setenv("CAS_CAPTURE_EXTENDED", "true")
    ext = get_schedule(_dt(10, 0), trading_day=True)
    assert ext.expected_chain_snapshots == BASE_EXPECTED_SNAPSHOTS_PER_SYMBOL + 30
    exp = get_schedule(_dt(10, 0, 22), expiry="2026-12-22", trading_day=True)
    assert exp.expected_chain_snapshots == BASE_EXPECTED_SNAPSHOTS_PER_SYMBOL
    nxt = get_schedule(_dt(10, 0, 22), expiry="2026-12-29", trading_day=True)
    assert nxt.expected_chain_snapshots == BASE_EXPECTED_SNAPSHOTS_PER_SYMBOL + 30


def test_legacy_flag_off_and_pre_effective_date(monkeypatch):
    monkeypatch.delenv("CAS_SESSION_ENABLED", raising=False)
    monkeypatch.delenv("CAS_CAPTURE_EXTENDED", raising=False)
    off = get_schedule(_dt(15, 31), trading_day=True)
    assert off.phase is SessionPhase.POST_CLOSE
    assert off.regime == "PRE_CAS_2026_12_07"
    assert off.cash_cas_end == dtime(15, 30)
    assert off.fno_close == dtime(15, 30)
    assert off.source == "default_legacy"

    monkeypatch.setenv("CAS_SESSION_ENABLED", "true")
    pre = get_schedule(_dt(15, 31, 4), trading_day=True)
    assert pre.phase is SessionPhase.POST_CLOSE
    assert pre.regime == "PRE_CAS_2026_12_07"


def test_weekend_and_holiday_override_closed(tmp_path):
    weekend = get_schedule(datetime(2026, 12, 19, 10, 0, tzinfo=IST),
                           trading_day=False)
    assert weekend.phase is SessionPhase.CLOSED
    assert weekend.is_trading_day is False
    assert weekend.fno_close is None

    p = tmp_path / "overrides.yaml"
    p.write_text(yaml.safe_dump({"days": {"2026-12-24": {"closed": True, "reason": "holiday"}}}))
    hol = get_schedule(datetime(2026, 12, 24, 10, 0, tzinfo=IST), overrides_path=p)
    assert hol.phase is SessionPhase.CLOSED
    assert hol.source == "override_closed"


def test_override_early_close_and_expiry_day(tmp_path, cas_on):
    p = tmp_path / "overrides.yaml"
    p.write_text(yaml.safe_dump({"days": {
        "2026-12-21": {"cas": False, "fno_close": "14:00", "expiry_day": True},
    }}))
    sched = get_schedule(_dt(13, 59), overrides_path=p, trading_day=True)
    assert sched.phase is SessionPhase.OPEN
    assert sched.is_expiry_day is True
    assert sched.contract_close == dtime(15, 30)  # expiry_close default unless overridden
    assert sched.fno_close == dtime(14, 0)
    assert sched.source == "override"
    assert get_schedule(_dt(14, 0), overrides_path=p, trading_day=True).phase is SessionPhase.OPEN
    assert get_schedule(_dt(14, 1), overrides_path=p, trading_day=True).phase is SessionPhase.POST_CLOSE


def test_malformed_overrides_fail_closed_unknown(tmp_path, cas_on):
    bad = tmp_path / "bad.yaml"
    bad.write_text("days: [not-a-map]\n")
    sched = get_schedule(_dt(10, 0), overrides_path=bad, trading_day=True)
    assert sched.phase is SessionPhase.UNKNOWN
    assert sched.is_trading_day is False
    assert sched.source == "malformed_overrides"

    bad_time = tmp_path / "badt.yaml"
    bad_time.write_text(yaml.safe_dump({"days": {"2026-12-21": {"fno_close": "25:99"}}}))
    s2 = get_schedule(_dt(10, 0), overrides_path=bad_time, trading_day=True)
    assert s2.phase is SessionPhase.UNKNOWN
    assert s2.source == "malformed_override_time"

    disorder = tmp_path / "disorder.yaml"
    disorder.write_text(yaml.safe_dump({"days": {"2026-12-21": {
        "cas": True, "cash_cas_end": "15:50", "fno_close": "15:45",
    }}}))
    s3 = get_schedule(_dt(10, 0), overrides_path=disorder, trading_day=True)
    assert s3.phase is SessionPhase.UNKNOWN
    assert s3.source == "ambiguous_override_times"


def test_unknown_inputs_fail_closed(cas_on):
    assert get_schedule("not-a-datetime").phase is SessionPhase.UNKNOWN
    assert get_schedule(_dt(10, 0), expiry="not-a-date", trading_day=True).phase is SessionPhase.UNKNOWN
    bad_tz = get_schedule(datetime(2026, 12, 21, 10, 0, tzinfo=timezone.utc), trading_day=True)
    assert bad_tz.phase is SessionPhase.CAS_REFERENCE


def test_utc_input_converted_to_ist(cas_on):
    sched = get_schedule(datetime(2026, 12, 21, 10, 0, tzinfo=timezone.utc), trading_day=True)
    assert sched.phase is SessionPhase.CAS_REFERENCE


def test_phase_helper_and_sample_dict(cas_on, monkeypatch):
    sched = get_schedule(_dt(15, 35), symbol="NIFTY", expiry="2026-12-24", trading_day=True)
    d = sched.as_dict()
    assert d["phase"] == "CAS_ENTRY"
    assert d["trade_date"] == "2026-12-21"
    assert d["fno_close"] == "15:45"
    assert d["contract_close"] == "15:45"
    assert d["cash_cas_end"] == "15:40"
    assert d["index_close_publish_after"] == "15:46"
    assert d["expected_chain_snapshots"] == 748
    monkeypatch.setattr("lib.market.session._calendar_trading_day", lambda day: True)
    assert phase(_dt(15, 44)) is SessionPhase.FNO_EXTENDED
