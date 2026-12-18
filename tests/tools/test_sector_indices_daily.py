"""Tests for 20:00 automated sector-index EOD capture."""
from __future__ import annotations

import json
import threading
from datetime import date

from tools.eod_warehouse.daily import recent_weekdays, update_sector_indices
from tools.eod_warehouse.parsers import parse_sector_indices
from tools.eod_warehouse.store import has_day, load_dataset, write_dataset

HEADER = ("Index Name,Index Date,Open Index Value,High Index Value,Low Index Value,"
          "Closing Index Value,Points Change,Change(%),Volume,Turnover (Rs. Cr.),P/E,P/B,Div Yield")


def _csv_for(day: date, bump: float = 0.0) -> str:
    dmy = day.strftime("%d-%m-%Y")
    return "\n".join([
        HEADER,
        f"Nifty 50,{dmy},100,101,99,{100 + bump},0.5,0.5,0,0,20,3,1.2",
        f"Nifty Auto,{dmy},200,202,198,{200 + bump},1,0.5,0,0,25,4,1.0",
        f"Nifty IT,{dmy},300,303,297,{300 + bump},2,0.6,0,0,30,6,1.5",
    ])


def test_writes_missing_day_and_is_idempotent(tmp_path):
    target = date(2026, 12, 17)
    calls = []
    res = update_sector_indices(
        days_back=1, today=target, retries=(0,), root=tmp_path,
        trading_day_fn=lambda d: True,
        fetch=lambda d: calls.append(d) or _csv_for(d),
        sleep_fn=lambda s: None,
    )
    assert res["written"] == ["2026-12-17"] and res["failed"] == []
    assert calls == [target]
    assert has_day("sector_indices", "2026-12-17", tmp_path)
    df = load_dataset("sector_indices", tmp_path)
    assert set(df["symbol"]) == {"NIFTY", "AUTO", "IT"}
    # second run skips existing day without fetching
    calls.clear()
    again = update_sector_indices(
        days_back=1, today=target, retries=(0,), root=tmp_path,
        trading_day_fn=lambda d: True,
        fetch=lambda d: calls.append(d) or _csv_for(d),
        sleep_fn=lambda s: None,
    )
    assert again["skipped"] == ["2026-12-17"] and calls == []


def test_holidays_are_skipped(tmp_path):
    target = date(2026, 12, 17)
    res = update_sector_indices(
        days_back=3, today=target, retries=(0,), root=tmp_path,
        trading_day_fn=lambda d: d == target,
        fetch=lambda d: _csv_for(d),
        sleep_fn=lambda s: None,
    )
    assert res["holidays"] == ["2026-12-15", "2026-12-16"]
    assert res["written"] == ["2026-12-17"]


def test_rejects_wrong_date_and_retries(tmp_path):
    target = date(2026, 12, 17)
    other = date(2026, 12, 16)
    responses = [_csv_for(other), _csv_for(target)]
    sleeps = []
    res = update_sector_indices(
        days_back=1, today=target, retries=(0, 5), root=tmp_path,
        trading_day_fn=lambda d: True,
        fetch=lambda d: responses.pop(0),
        sleep_fn=lambda s: sleeps.append(s),
    )
    assert res["written"] == ["2026-12-17"] and res["attempts"] == 2
    assert sleeps == [5]
    assert not has_day("sector_indices", "2026-12-16", tmp_path)


def test_all_attempts_missing_records_failure_without_raising(tmp_path):
    target = date(2026, 12, 17)
    sleeps = []
    res = update_sector_indices(
        days_back=1, today=target, retries=(0, 2, 4), root=tmp_path,
        trading_day_fn=lambda d: True,
        fetch=lambda d: None,
        sleep_fn=lambda s: sleeps.append(s),
    )
    assert res["failed"] == ["2026-12-17"] and res["written"] == []
    assert res["attempts"] == 3 and sleeps == [2, 4]


def test_catch_up_fills_missing_recent_days(tmp_path):
    write_dataset("sector_indices", "2026-12-15", parse_sector_indices(_csv_for(date(2026, 12, 15))), tmp_path)
    target = date(2026, 12, 17)
    res = update_sector_indices(
        days_back=3, today=target, retries=(0,), root=tmp_path,
        trading_day_fn=lambda d: True,
        fetch=lambda d: _csv_for(d),
        sleep_fn=lambda s: None,
    )
    assert res["skipped"] == ["2026-12-15"]
    assert res["written"] == ["2026-12-16", "2026-12-17"]
    assert recent_weekdays(date(2026, 12, 17), 3) == [date(2026, 12, 15), date(2026, 12, 16), date(2026, 12, 17)]


def test_writer_error_never_raises(tmp_path):
    def bad_writer(*args, **kwargs):
        raise OSError("disk full")

    res = update_sector_indices(
        days_back=1, today=date(2026, 12, 17), retries=(0,), root=tmp_path,
        trading_day_fn=lambda d: True, fetch=lambda d: _csv_for(d),
        writer=bad_writer, sleep_fn=lambda s: None,
    )
    assert res["failed"] == ["2026-12-17"] and res["written"] == []


def test_daily_cli_invokes_updater(tmp_path, monkeypatch, capsys):
    from tools.eod_warehouse import __main__ as cli
    from tools.eod_warehouse import daily as daily_mod
    captured = {}

    def fake_update(**kwargs):
        captured.update(kwargs)
        return {"date": "2026-12-17", "written": [], "skipped": [], "holidays": [], "failed": [], "attempts": 0}

    monkeypatch.setattr(daily_mod, "update_sector_indices", fake_update)
    rc = cli.main(["daily", "--days-back", "3", "--no-retry", "--root", str(tmp_path)])
    assert rc == 0
    out = json.loads(capsys.readouterr().out)
    assert out["date"] == "2026-12-17"
    assert captured["days_back"] == 3 and captured["retries"] == (0,) and captured["root"] == str(tmp_path)


def test_orchestrator_triggers_background_update_single_flight(monkeypatch):
    import services.orchestrator.main as om
    import tools.eod_warehouse.daily as daily_mod

    called = []
    started = threading.Event()
    release = threading.Event()

    def fake_update(**kwargs):
        called.append(kwargs)
        started.set()
        release.wait(timeout=5)
        return {"written": ["2026-12-17"], "failed": []}

    monkeypatch.setattr(daily_mod, "update_sector_indices", fake_update)
    monkeypatch.setattr(om, "_sector_update_running", False)
    monkeypatch.delenv("ENABLE_SECTOR_INDICES_UPDATE", raising=False)
    t1 = om._start_sector_indices_update()
    try:
        assert started.wait(timeout=2)
        t2 = om._start_sector_indices_update()
        assert t2 is None    # single-flight guard while running
        release.set()
        t1.join(timeout=3)
        assert len(called) == 1 and called[0]["days_back"] == 5
        assert om._sector_update_running is False
    finally:
        release.set()
        if t1 is not None:
            t1.join(timeout=2)

    monkeypatch.setenv("ENABLE_SECTOR_INDICES_UPDATE", "0")
    assert om._start_sector_indices_update() is None
