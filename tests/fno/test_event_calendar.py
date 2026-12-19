import csv

from lib.fno.event_calendar import get_event_status

FIELDS = ["event_date", "event_ts_ist", "event_name", "region", "tier",
          "stand_down_intraday", "is_tentative", "known_since", "consensus", "actual"]


def _write(tmp_path, rows):
    p = tmp_path / "events.csv"
    with open(p, "w", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=FIELDS)
        w.writeheader()
        for r in rows:
            w.writerow(r)
    return p


def test_tier1_confirmed_stand_down(tmp_path):
    p = _write(tmp_path, [{
        "event_date": "2027-02-01", "event_ts_ist": "2027-02-01 11:00",
        "event_name": "Union Budget", "region": "India", "tier": "1",
        "stand_down_intraday": "true", "is_tentative": "false",
        "known_since": "2026-12-19", "consensus": "", "actual": "",
    }])
    st = get_event_status("2027-02-01", p)
    assert st["tier"] == "1"
    assert st["stand_down_intraday"] is True
    assert st["has_tentative"] is False
    assert len(st["events"]) == 1


def test_tier1_tentative_does_not_stand_down(tmp_path):
    p = _write(tmp_path, [{
        "event_date": "2027-04-07", "event_ts_ist": "2027-04-07 10:00",
        "event_name": "RBI MPC (tentative)", "region": "India", "tier": "1",
        "stand_down_intraday": "true", "is_tentative": "true",
        "known_since": "2026-12-19", "consensus": "", "actual": "",
    }])
    st = get_event_status("2027-04-07", p)
    assert st["tier"] == "1"
    assert st["stand_down_intraday"] is False
    assert st["has_tentative"] is True


def test_tier2_and_normal_day(tmp_path):
    p = _write(tmp_path, [{
        "event_date": "2027-01-14", "event_ts_ist": "2027-01-13 18:30",
        "event_name": "US CPI (tentative)", "region": "US", "tier": "2",
        "stand_down_intraday": "false", "is_tentative": "true",
        "known_since": "2026-12-19", "consensus": "", "actual": "",
    }])
    st = get_event_status("2027-01-14", p)
    assert st["tier"] == "2"
    assert st["stand_down_intraday"] is False
    assert st["has_tentative"] is True
    none = get_event_status("2027-01-15", p)
    assert none == {"date": "2027-01-15", "tier": "NONE",
                    "stand_down_intraday": False, "has_tentative": False, "events": []}


def test_missing_or_malformed_file_degrades(tmp_path):
    st = get_event_status("2027-02-01", tmp_path / "missing.csv")
    assert st["tier"] == "NONE" and st["events"] == [] and st["stand_down_intraday"] is False
    bad = tmp_path / "bad.csv"
    bad.write_text("not,a,valid,header\n1,2,3,4\n")
    st2 = get_event_status("2027-02-01", bad)
    assert st2["tier"] == "NONE" and st2["events"] == []


def test_repo_events_2027_real_rows():
    st = get_event_status("2027-01-28")
    assert st["tier"] == "1" and st["stand_down_intraday"] is True
    budget = get_event_status("2027-02-01")
    assert budget["tier"] == "1" and budget["stand_down_intraday"] is True
    tentative = get_event_status("2027-04-07")
    assert tentative["tier"] == "1" and tentative["has_tentative"] is True
    assert tentative["stand_down_intraday"] is False


def test_upcoming_events_window_sort_cap_and_fallback(tmp_path):
    from lib.fno.event_calendar import get_upcoming_events
    rows = [
        {"event_date": "2027-01-02", "event_ts_ist": "2027-01-02 10:00", "event_name": "B",
         "region": "India", "tier": "2", "stand_down_intraday": "false",
         "is_tentative": "true", "known_since": "2026-12-19", "consensus": "", "actual": ""},
        {"event_date": "2027-01-01", "event_ts_ist": "2027-01-01 09:00", "event_name": "A",
         "region": "US", "tier": "1", "stand_down_intraday": "true",
         "is_tentative": "false", "known_since": "2026-12-19", "consensus": "", "actual": ""},
        {"event_date": "2027-01-20", "event_ts_ist": "2027-01-20 10:00", "event_name": "Far",
         "region": "US", "tier": "2", "stand_down_intraday": "false",
         "is_tentative": "false", "known_since": "2026-12-19", "consensus": "", "actual": ""},
    ]
    p = _write(tmp_path, rows)
    out = get_upcoming_events("2026-12-31", 2, p)
    assert [e["event_name"] for e in out] == ["A", "B"]
    assert out[0]["tier"] == "1" and out[0]["stand_down_intraday"] is True
    assert get_upcoming_events("2026-12-31", 0, p) == []
    assert get_upcoming_events("2026-12-31", 2, tmp_path / "missing.csv") == []
    hol = get_upcoming_events("2026-12-19", 14)
    assert any(e["event_date"] == "2026-12-25" and "Holiday" in e["event_name"] for e in hol)
