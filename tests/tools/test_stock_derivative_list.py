"""Universe refresh: live option-supported stocks, path, atomic write, preservation."""
from __future__ import annotations

import json

import pytest

from scripts import stock_derivative_list as sdl


def _instruments():
    return [
        {"segment": "NSE", "tradingsymbol": "RELIANCE", "name": "Reliance Industries Limited", "instrument_token": 2885},
        {"segment": "NSE", "tradingsymbol": "NEWCO", "name": "Newco Limited", "instrument_token": 9001},
        {"segment": "NSE", "tradingsymbol": "OLDCO", "name": "Oldco Limited", "instrument_token": 9002},
        {"segment": "NSE", "tradingsymbol": "FUTONLY", "name": "Futures Only Limited", "instrument_token": 9003},
        {"segment": "NFO-OPT", "tradingsymbol": "RELIANCE26JAN3000CE", "name": "RELIANCE", "instrument_token": 1},
        {"segment": "NFO-OPT", "tradingsymbol": "NEWCO26JAN100CE", "name": "NEWCO", "instrument_token": 2},
        {"segment": "NFO-OPT", "tradingsymbol": "NOSYM26JAN100CE", "name": "NOSYM", "instrument_token": 3},
        {"segment": "NFO-FUT", "tradingsymbol": "FUTONLY26JANFUT", "name": "FUTONLY", "instrument_token": 4},
        {"segment": "NFO-OPT", "tradingsymbol": "NIFTY26JAN25000CE", "name": "NIFTY", "instrument_token": 5},
        {"segment": "INDICES", "tradingsymbol": "NIFTY 50", "name": "NIFTY 50", "instrument_token": 256265},
        {"segment": "INDICES", "tradingsymbol": "NIFTY BANK", "name": "NIFTY BANK", "instrument_token": 260105},
    ]


def test_default_path_is_repo_data_file():
    assert sdl.DEFAULT_LIST_PATH == sdl.REPO_ROOT / "data" / "final_derivatives_list.json"


def test_build_list_keeps_only_option_supported_stocks():
    stocks, report = sdl.build_stock_list(_instruments(), previous_symbols=["OLDCO", "RELIANCE"])
    assert [s["tradingsymbol"] for s in stocks] == ["NEWCO", "RELIANCE"]
    assert stocks[1] == {"tradingsymbol": "RELIANCE", "name": "Reliance Industries Limited",
                         "instrument_token": 2885}
    assert report["count"] == 2
    assert report["added"] == ["NEWCO"] and report["removed"] == ["OLDCO"]
    assert "FUTONLY" not in {s["tradingsymbol"] for s in stocks}     # futures-only dropped
    assert "NOSYM" in report["skipped_no_equity"]                     # option without NSE equity
    assert "NIFTY" in report["skipped_no_equity"]                     # index, not a stock


def test_update_index_tokens_maps_and_warns():
    idx = [{"tradingsymbol": "NIFTY", "instrument_token": 1},
           {"tradingsymbol": "BANKNIFTY", "instrument_token": 2},
           {"tradingsymbol": "SENSEX", "instrument_token": 3}]
    msgs = sdl.update_index_tokens(idx, _instruments())
    assert idx[0]["instrument_token"] == 256265
    assert idx[1]["instrument_token"] == 260105
    assert idx[2]["instrument_token"] == 3
    assert any("SENSEX" in m for m in msgs)          # SENSEX not in fake INDICES rows


def test_refresh_updates_file_preserving_other_lists(tmp_path):
    path = tmp_path / "final_derivatives_list.json"
    path.write_text(json.dumps({"data": {
        "UnderlyingList": [{"tradingsymbol": "OLDCO", "name": "Oldco Limited", "instrument_token": 9002}],
        "IndexList": [{"tradingsymbol": "NIFTY", "instrument_token": 1}],
        "MacroList": [{"tradingsymbol": "US10Y"}],
        "CommodityList": [], "GlobalIndicesList": [],
    }}))
    report = sdl.refresh(path, fetch_instruments=_instruments)
    saved = json.loads(path.read_text())
    assert [e["tradingsymbol"] for e in saved["data"]["UnderlyingList"]] == ["NEWCO", "RELIANCE"]
    assert saved["data"]["MacroList"] == [{"tradingsymbol": "US10Y"}]
    assert saved["data"]["IndexList"][0]["instrument_token"] == 256265
    assert report["added"] == ["NEWCO", "RELIANCE"] and report["removed"] == ["OLDCO"]
    assert not path.with_suffix(".json.tmp").exists()


def test_refresh_failure_leaves_file_untouched(tmp_path):
    path = tmp_path / "final_derivatives_list.json"
    original = json.dumps({"data": {"UnderlyingList": [{"tradingsymbol": "OLDCO"}]}})
    path.write_text(original)

    def boom():
        raise RuntimeError("network down")

    with pytest.raises(RuntimeError):
        sdl.refresh(path, fetch_instruments=boom)
    assert path.read_text() == original


def test_refresh_refuses_empty_instruments(tmp_path):
    path = tmp_path / "final_derivatives_list.json"
    path.write_text(json.dumps({"data": {"UnderlyingList": [{"tradingsymbol": "OLDCO"}]}}))
    with pytest.raises(ValueError):
        sdl.refresh(path, fetch_instruments=lambda: [])
