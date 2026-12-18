"""Compact daily score index + registry updates."""
from __future__ import annotations

import json
from pathlib import Path

import pandas as pd

from lib.score_index import (
    build_daily_index,
    get_compact_sparks,
    get_symbol_series,
    history_dates,
    index_path,
    load_daily_scores,
    rebuild_all,
    spark_from_series,
    update_after_flush,
)

DAY = "2026-12-17"


def _write_parquet(path: Path, rows: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    pd.DataFrame(rows).to_parquet(path, index=False)


def _row(ts: str, score: float, priority: str = "MEDIUM") -> dict:
    return {"ts": ts, "symbol": "NIFTY", "result": "SUCCESS",
            "score_result_json": json.dumps({"total_score": score, "priority": priority}),
            "analysis_json": "{}"}


def test_build_index_and_compact_sparks(tmp_path):
    root = tmp_path / "analysis_history"
    _write_parquet(root / "NIFTY" / DAY / "0920.parquet", [
        _row("2026-12-17T09:20:00", 95.0),
        _row("2026-12-17T09:25:00", 100.0, "HIGH"),
    ])
    _write_parquet(root / "NIFTY" / DAY / "1020.parquet", [
        _row("2026-12-17T10:20:00", 122.0, "HIGH"),
    ])
    _write_parquet(root / "SENSEX" / DAY / "0920.parquet", [_row("2026-12-17T09:20:00", 80.0)])
    assert index_path(root, DAY).exists() is False
    daily = load_daily_scores(root, DAY)
    assert index_path(root, DAY).exists() is True
    assert [p["score"] for p in daily["NIFTY"]] == [95.0, 100.0, 122.0]
    assert [p["score"] for p in daily["SENSEX"]] == [80.0]
    assert get_symbol_series(root, "nifty", DAY)[-1]["score"] == 122.0
    assert get_compact_sparks(root, DAY)["NIFTY"] == [95.0, 100.0, 122.0]
    assert history_dates(root) == [DAY]


def test_update_after_flush_appends_points(tmp_path):
    root = tmp_path / "analysis_history"
    _write_parquet(root / "NIFTY" / DAY / "0920.parquet", [_row("2026-12-17T09:20:00", 95.0)])
    build_daily_index(root, DAY)
    update_after_flush(root, {DAY: [
        {"symbol": "NIFTY", "ts": "2026-12-17T10:30:00", "result": "SUCCESS",
         "score_result_json": json.dumps({"total_score": 130.0, "priority": "HIGH"})},
        {"symbol": "SENSEX", "ts": "2026-12-17T10:30:00", "result": "SUCCESS",
         "score_result_json": json.dumps({"total_score": 70.0, "priority": "MEDIUM"})},
    ]})
    daily = load_daily_scores(root, DAY)
    assert [p["score"] for p in daily["NIFTY"]] == [95.0, 130.0]
    assert [p["score"] for p in daily["SENSEX"]] == [70.0]


def test_update_after_flush_builds_missing_index_from_parquet(tmp_path):
    root = tmp_path / "analysis_history"
    _write_parquet(root / "NIFTY" / DAY / "0920.parquet", [_row("2026-12-17T09:20:00", 95.0)])
    update_after_flush(root, {DAY: [_row("2026-12-17T09:25:00", 99.0)]})
    daily = load_daily_scores(root, DAY)
    assert [p["score"] for p in daily["NIFTY"]] == [95.0]


def test_downsample_spark_and_rebuild_all(tmp_path):
    root = tmp_path / "analysis_history"
    rows = [_row(f"2026-12-17T09:{i:02d}:00", float(i)) for i in range(10, 70)]
    _write_parquet(root / "NIFTY" / DAY / "0920.parquet", rows)
    series = get_symbol_series(root, "NIFTY", DAY, max_points=10)
    assert len(series) == 10 and series[0]["score"] == 10.0
    spark = spark_from_series([{"score": float(i)} for i in range(100)], max_points=24)
    assert len(spark) == 24 and spark[0] == 0.0
    summary = rebuild_all(root)
    assert summary["dates"][DAY]["symbols"] == 1
    assert summary["dates"][DAY]["points"] == 60


def test_result_recorder_flush_updates_score_index(tmp_path):
    from services.analysis_engine.result_recorder import ResultRecorder

    root = tmp_path / "analysis_history"
    rec = ResultRecorder(root=str(root), flush_interval=3600)
    try:
        rec.record({"symbol": "NIFTY", "timestamp": pd.Timestamp("2026-12-18T10:00:00").timestamp(),
                    "result": "SUCCESS",
                    "score_result_json": json.dumps({"total_score": 110.0, "priority": "HIGH"}),
                    "mode": "intraday"})
        written = rec.flush()
        assert written == 1
    finally:
        rec.stop()
    dates = history_dates(root)
    assert dates
    daily = load_daily_scores(root, dates[0])
    assert daily["NIFTY"][-1]["score"] == 110.0
