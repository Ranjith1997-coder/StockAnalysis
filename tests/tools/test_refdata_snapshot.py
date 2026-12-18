"""DAT-1 reference-data snapshot: filter, per-expiry lots, meta."""
from __future__ import annotations

import json


import pandas as pd

from scripts.refdata_snapshot import build_snapshot, main


def _rows():
    return [
        {"instrument_token": 1, "tradingsymbol": "NIFTY26DEC25000CE", "name": "NIFTY",
         "expiry": "2026-12-22", "strike": 25000.0, "instrument_type": "CE",
         "lot_size": 65, "tick_size": 0.05, "segment": "NFO-OPT", "exchange": "NFO"},
        {"instrument_token": 2, "tradingsymbol": "SENSEXA", "name": "SENSEX",
         "expiry": "2026-12-24", "strike": 83000.0, "instrument_type": "CE",
         "lot_size": 20, "tick_size": 0.05, "segment": "BFO-OPT", "exchange": "BFO"},
        {"instrument_token": 3, "tradingsymbol": "SENSEXB", "name": "SENSEX",
         "expiry": "2026-12-31", "strike": 83000.0, "instrument_type": "CE",
         "lot_size": 25, "tick_size": 0.05, "segment": "BFO-OPT", "exchange": "BFO"},
        {"instrument_token": 4, "tradingsymbol": "BANKNIFTY26DECFUT", "name": "BANKNIFTY",
         "expiry": "2026-12-29", "strike": 0, "instrument_type": "FUT",
         "lot_size": 30, "tick_size": 0.05, "segment": "NFO-FUT", "exchange": "NFO"},
        {"instrument_token": 5, "tradingsymbol": "INFY", "name": "INFY",
         "expiry": "", "strike": 0, "instrument_type": "", "lot_size": 0,
         "tick_size": 0.05, "segment": "NSE", "exchange": "NSE"},
    ]


def test_snapshot_keeps_fo_rows_with_per_expiry_lots(tmp_path):
    path, meta = build_snapshot(_rows(), "2026-12-18", tmp_path)
    df = pd.read_parquet(path)
    assert len(df) == 4                       # equity row filtered out
    assert "INFY" not in set(df["name"])
    assert set(df["segment"]) == {"NFO-OPT", "BFO-OPT", "NFO-FUT"}
    sensex = df[df["name"] == "SENSEX"].set_index("expiry")["lot_size"].to_dict()
    assert sensex == {"2026-12-24": 20, "2026-12-31": 25}   # per-expiry, not per-symbol
    assert df[df["name"] == "NIFTY"]["lot_size"].iloc[0] == 65
    saved = json.loads((tmp_path / "2026-12-18.meta.json").read_text())
    assert saved == meta and meta["rows"] == 4
    assert "NIFTY" in meta["symbols"] and "SENSEX" in meta["symbols"]


def test_empty_dump_raises(tmp_path):
    import pytest
    with pytest.raises(ValueError):
        build_snapshot([], "2026-12-18", tmp_path)


def test_main_writes_snapshot(tmp_path, monkeypatch):
    monkeypatch.setattr("scripts.refdata_snapshot.fetch_fo_rows", lambda: _rows())
    assert main(["--out-root", str(tmp_path), "--date", "2026-12-18"]) == 0
    assert (tmp_path / "2026-12-18.parquet").exists()
