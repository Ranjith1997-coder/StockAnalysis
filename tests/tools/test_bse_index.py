"""SENSEX OHLC normalisation and merge into the daily indices store."""
from __future__ import annotations

import pandas as pd

from tools.eod_warehouse.bse_index import normalise_yf_ohlc, upsert_index_rows
from tools.eod_warehouse.store import load_dataset, write_dataset


def _yf_frame():
    idx = pd.to_datetime(["2026-12-16", "2026-12-17"])
    cols = pd.MultiIndex.from_product([["Open", "High", "Low", "Close"], ["^BSESN"]])
    data = [[83500.0, 83800.0, 83300.0, 83586.5],
            [83600.0, 84000.0, 83500.0, 83700.0]]
    return pd.DataFrame(data, index=idx, columns=cols)


def test_normalise_yf_ohlc_flattens_multiindex():
    df = normalise_yf_ohlc(_yf_frame())
    assert list(df["date"]) == ["2026-12-16", "2026-12-17"]
    assert set(df["symbol"]) == {"SENSEX"}
    assert df.iloc[0]["close"] == 83586.5
    assert df.iloc[1]["points_change"] == 83700.0 - 83586.5


def test_upsert_merges_into_existing_indices_day(tmp_path):
    nifty = pd.DataFrame([{
        "date": "2026-12-17", "symbol": "NIFTY", "index_name": "Nifty 50",
        "open": 25500.0, "high": 25700.0, "low": 25400.0, "close": 25660.0,
        "points_change": 100.0, "change_pct": 0.4, "pe": 22.0, "pb": 3.5, "div_yield": 1.2,
    }])
    write_dataset("indices", "2026-12-17", nifty, tmp_path)
    rows = normalise_yf_ohlc(_yf_frame())
    assert upsert_index_rows(rows, tmp_path) == 2
    day = load_dataset("indices", tmp_path, start="2026-12-17", end="2026-12-17")
    assert set(day["symbol"]) == {"NIFTY", "SENSEX"}
    # idempotent re-run replaces SENSEX, does not duplicate
    upsert_index_rows(rows, tmp_path)
    day = load_dataset("indices", tmp_path, start="2026-12-17", end="2026-12-17")
    assert len(day[day["symbol"] == "SENSEX"]) == 1
