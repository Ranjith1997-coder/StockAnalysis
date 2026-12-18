"""Sector rotation RRG engine + API tests."""
from __future__ import annotations

from pathlib import Path

import pandas as pd
from fastapi.testclient import TestClient

from lib.sector_rrg import _quadrant, compute_rrg, reset_caches
from services.ui.auth import hash_password
from services.ui.main import create_app
from services.ui.read_models import get_sector_rotation_rrg
from services.ui.settings import Settings
from tests.services.ui_fakes import FakeRedis


def _write_sector_parquet(root: Path, rows: list[dict]) -> None:
    folder = root / "sector_indices"
    folder.mkdir(parents=True, exist_ok=True)
    pd.DataFrame(rows).to_parquet(folder / "synthetic.parquet", index=False)


def _rows():
    dates = pd.bdate_range("2026-12-01", periods=12).strftime("%Y-%m-%d").tolist()
    metal_close = [100.0, 99.0, 97.0, 94.0, 90.0, 85.0, 79.0, 72.0, 64.0, 55.0, 45.0, 34.0]
    auto_close = [100.0, 102.0, 105.0, 109.0, 114.0, 120.0, 127.0, 135.0, 144.0, 154.0, 165.0, 177.0]
    rows = []
    for i, day in enumerate(dates):
        rows.append({"date": day, "symbol": "NIFTY", "name": "Nifty 50", "index_name": "Nifty 50",
                     "category": "benchmark", "close": 100.0 + i * 0.1, "change_pct": 0.1})
        rows.append({"date": day, "symbol": "AUTO", "name": "Auto", "index_name": "Nifty Auto",
                     "category": "sector", "close": auto_close[i],
                     "change_pct": round((auto_close[i] / auto_close[i - 1] - 1) * 100, 2) if i else 0.0})
        rows.append({"date": day, "symbol": "METAL", "name": "Metal", "index_name": "Nifty Metal",
                     "category": "sector", "close": metal_close[i],
                     "change_pct": round((metal_close[i] / metal_close[i - 1] - 1) * 100, 2) if i else 0.0})
        # IT: only 3 days of history -> insufficient for lookback=5
        if i >= len(dates) - 3:
            rows.append({"date": day, "symbol": "IT", "name": "IT", "index_name": "Nifty IT",
                         "category": "sector", "close": 200.0, "change_pct": 0.0})
    return rows


def test_rrg_daily_quadrants_tails_and_insufficient(tmp_path):
    reset_caches()
    _write_sector_parquet(tmp_path, _rows())
    result = compute_rrg(tmp_path, timeframe="daily", tail=3, lookback=5, momentum_window=2)
    assert result["as_of"] == "2026-12-16"
    assert result["benchmark"]["symbol"] == "NIFTY"
    assert [b["symbol"] for b in result["benchmarks"]] == ["NIFTY"]
    sectors = {s["symbol"]: s for s in result["sectors"]}
    assert sectors["AUTO"]["current"]["quadrant"] == "Leading"
    assert sectors["METAL"]["current"]["quadrant"] == "Lagging"
    assert len(sectors["AUTO"]["tail"]) == 3
    assert sectors["AUTO"]["current"]["x"] > 100 and sectors["AUTO"]["current"]["y"] > 100
    assert sectors["METAL"]["current"]["x"] < 100 and sectors["METAL"]["current"]["y"] < 100
    assert sectors["AUTO"]["returns"]["d1"] == 7.27 and sectors["AUTO"]["returns"]["w1"] is not None
    assert result["summary"]["Leading"] == 1 and result["summary"]["Lagging"] == 1
    assert result["summary"]["advancing"] == 1 and result["summary"]["declining"] == 1
    assert result["insufficient"][0]["symbol"] == "IT"
    assert result["date_range"]["end"] == "2026-12-16"


def test_rrg_period_dates_interval_returns_and_from_validation(tmp_path):
    reset_caches()
    _write_sector_parquet(tmp_path, _rows())
    result = compute_rrg(tmp_path, date_str="2026-12-16", from_date="2026-12-08",
                         timeframe="daily", tail=3, lookback=5, momentum_window=2)
    dates = pd.bdate_range("2026-12-01", periods=12).strftime("%Y-%m-%d").tolist()
    assert result["period_dates"] == dates
    assert result["available_dates"] == list(reversed(dates))
    assert result["range"]["from"] == "2026-12-08"
    assert result["range"]["to"] == "2026-12-16" and result["range"]["periods"] == 7
    sectors = {s["symbol"]: s for s in result["sectors"]}
    assert sectors["AUTO"]["returns"]["since_from"] == 47.5
    assert sectors["AUTO"]["returns"]["relative_since_from"] == 46.9
    assert sectors["AUTO"]["since_from"] == 47.5
    assert result["benchmark"]["since_from"] == 0.6
    # non-trading from-date snaps to previous trading day
    sunday = compute_rrg(tmp_path, date_str="2026-12-16", from_date="2026-12-13",
                         timeframe="daily", tail=3, lookback=5, momentum_window=2)
    assert sunday["range"]["requested_from"] == "2026-12-11"
    # period_dates always exposes full history even for a historical as-of date (seeker range)
    earlier = compute_rrg(tmp_path, date_str="2026-12-09", timeframe="daily",
                          tail=3, lookback=5, momentum_window=2)
    assert earlier["as_of"] == "2026-12-09"
    assert earlier["period_dates"] == dates
    assert earlier["date_range"]["end"] == "2026-12-09"
    assert len(earlier["sectors"]) == 2
    # from after as-of is rejected
    try:
        compute_rrg(tmp_path, date_str="2026-12-16", from_date="2026-12-20",
                    timeframe="daily", tail=3, lookback=5, momentum_window=2)
        assert False, "expected ValueError"
    except ValueError:
        pass


def test_rrg_weekly_resample_date_filter_and_caching(tmp_path):
    reset_caches()
    _write_sector_parquet(tmp_path, _rows())
    weekly = compute_rrg(tmp_path, timeframe="weekly", tail=2, lookback=5, momentum_window=2)
    # 12 business days span ~3 weekly periods -> insufficient history at weekly lookback
    assert weekly["sectors"] == [] and len(weekly["insufficient"]) >= 2
    filtered = compute_rrg(tmp_path, date_str="2026-12-08", timeframe="daily",
                           tail=3, lookback=5, momentum_window=2)
    assert filtered["as_of"] == "2026-12-08"
    assert filtered["date_range"]["end"] == "2026-12-08"
    # benchmark fallback and invalid timeframe
    try:
        compute_rrg(tmp_path, timeframe="monthly")
        assert False, "expected ValueError"
    except ValueError:
        pass
    fallback = compute_rrg(tmp_path, benchmark="UNKNOWN", timeframe="daily",
                           tail=3, lookback=5, momentum_window=2)
    assert fallback["benchmark"]["symbol"] == "NIFTY"


def test_rrg_empty_warehouse(tmp_path):
    reset_caches()
    result = compute_rrg(tmp_path, timeframe="daily")
    assert result["sectors"] == [] and result["as_of"] is None
    assert result["insufficient"][0]["reason"] == "no sector index data"


def test_quadrant_classification():
    assert _quadrant(101, 101) == "Leading"
    assert _quadrant(101, 99) == "Weakening"
    assert _quadrant(99, 99) == "Lagging"
    assert _quadrant(99, 101) == "Improving"


def test_sector_rotation_api(tmp_path):
    reset_caches()
    data_dir = tmp_path / "data"
    _write_sector_parquet(data_dir / "eod_warehouse", _rows())
    settings = Settings(data_dir=data_dir, static_dir=tmp_path / "static",
                        password_hash=hash_password("pw"),
                        session_secret="s" * 32, cookie_secure=False)
    (tmp_path / "static").mkdir()
    client = TestClient(create_app(settings=settings, redis=FakeRedis()))
    assert client.post("/api/v1/auth/login", json={"password": "pw"}).status_code == 200
    resp = client.get("/api/v1/sector-rotation/rrg?timeframe=daily&tail=3&lookback=5&momentum_window=2")
    assert resp.status_code == 200
    body = resp.json()
    assert body["as_of"] == "2026-12-16" and body["summary"]["total"] == 2
    assert any(s["symbol"] == "AUTO" for s in body["sectors"])
    assert client.get("/api/v1/sector-rotation/rrg?timeframe=monthly").status_code == 422
    assert client.get("/api/v1/sector-rotation/rrg?date=bad").status_code == 422
    assert client.get("/api/v1/sector-rotation/rrg?from=bad").status_code == 422
    assert client.get("/api/v1/sector-rotation/rrg?date=2026-12-16&from=2026-12-20").status_code == 422
    with_from = client.get(
        "/api/v1/sector-rotation/rrg?date=2026-12-16&from=2026-12-08&tail=3&lookback=5&momentum_window=2")
    assert with_from.status_code == 200
    wb = with_from.json()
    assert wb["range"]["from"] == "2026-12-08" and wb["range"]["periods"] == 7
    assert any(s["returns"]["since_from"] is not None for s in wb["sectors"])
    assert len(wb["period_dates"]) == 12
    direct = get_sector_rotation_rrg(settings, timeframe="daily", tail=3, lookback=5, momentum_window=2)
    assert direct["as_of"] == "2026-12-16"
