"""Sector rotation / Relative Rotation Graph (RRG) engine.

Reads daily closes from the EOD warehouse `sector_indices` dataset (NSE
ind_close_all: curated Nifty sector indices + NIFTY benchmarks) and computes
normalized RS-Ratio (Trend) and RS-Momentum for daily or weekly periods.
"""
from __future__ import annotations

import os
import threading
import time
from pathlib import Path

import pandas as pd

from lib.logging_util import get_logger

logger = get_logger("sector-rrg")

DEFAULT_BENCHMARK = "NIFTY"
TIMEFRAMES = ("daily", "weekly")
QUADRANTS = ("Leading", "Weakening", "Lagging", "Improving")
SECTOR_COLORS = [
    "#38bdf8", "#f59e0b", "#22c55e", "#f43f5e", "#a78bfa", "#14b8a6",
    "#e879f9", "#facc15", "#fb923c", "#60a5fa", "#34d399", "#f472b6",
    "#c084fc", "#2dd4bf", "#fbbf24", "#fb7185", "#818cf8", "#4ade80",
    "#fdba74", "#67e8f9", "#d946ef", "#84cc16", "#f97316", "#06b6d4",
    "#eab308", "#ec4899", "#3b82f6", "#10b981", "#f59e0b", "#8b5cf6",
    "#ef4444", "#0ea5e9", "#d97706", "#059669", "#7c3aed", "#be123c",
]

_WAREHOUSE_CACHE: dict[str, tuple[tuple, pd.DataFrame]] = {}
_RESULT_CACHE: dict[tuple, tuple[float, dict]] = {}
_CACHE_LOCK = threading.Lock()
_DATA_CACHE_TTL = 300.0
_RESULT_CACHE_TTL = 300.0
_RESULT_CACHE_MAX = 256


def _warehouse_root(root: str | Path | None = None) -> Path:
    if root is not None:
        return Path(root)
    return Path(os.environ.get("EOD_WAREHOUSE_ROOT", "data/eod_warehouse"))


def _signature(folder: Path) -> tuple:
    if not folder.exists():
        return (0, "", 0.0)
    files = sorted(folder.glob("*.parquet"))
    if not files:
        return (0, "", 0.0)
    last = files[-1]
    return (len(files), last.name, last.stat().st_mtime)


def load_sector_warehouse(root: str | Path | None = None) -> pd.DataFrame:
    """Load and cache the sector_indices dataset (one parquet per trading day)."""
    base = _warehouse_root(root)
    folder = base / "sector_indices"
    sig = _signature(folder)
    key = str(folder)
    if sig[0] == 0:
        return pd.DataFrame()
    with _CACHE_LOCK:
        cached = _WAREHOUSE_CACHE.get(key)
        if cached and cached[0] == sig:
            return cached[1]
    files = sorted(folder.glob("*.parquet"))
    frames = []
    for file in files:
        try:
            frames.append(pd.read_parquet(file))
        except Exception as exc:
            logger.debug("[sector-rrg] unreadable %s: %s", file, exc)
    if not frames:
        return pd.DataFrame()
    df = pd.concat(frames, ignore_index=True)
    if "date" in df.columns:
        df["date"] = df["date"].astype(str)
    for col in ("close", "change_pct", "open", "high", "low"):
        if col in df.columns:
            df[col] = pd.to_numeric(df[col], errors="coerce")
    df = df.dropna(subset=["date", "symbol", "close"])
    df = df.sort_values(["date", "symbol"]).drop_duplicates(["date", "symbol"], keep="last")
    with _CACHE_LOCK:
        _WAREHOUSE_CACHE[key] = (sig, df)
    return df


def _quadrant(x: float, y: float) -> str:
    if x >= 100 and y >= 100:
        return "Leading"
    if x >= 100 and y < 100:
        return "Weakening"
    if x < 100 and y < 100:
        return "Lagging"
    return "Improving"


def _period_index(close: pd.DataFrame, timeframe: str) -> pd.DataFrame:
    if timeframe == "weekly":
        idx = pd.to_datetime(close.index)
        frame = close.copy()
        frame.index = idx
        out = frame.resample("W-FRI").last().dropna(how="all")
        last_dates = pd.Series(frame.index, index=frame.index).resample("W-FRI").max()
        last_dates = last_dates.reindex(out.index).dropna()
        out = out.reindex(last_dates.index)
        out.index = pd.to_datetime(last_dates).dt.strftime("%Y-%m-%d")
        return out
    return close


def _period_dates_all(dates: list[str], timeframe: str) -> list[str]:
    if timeframe != "weekly":
        return sorted(str(d) for d in dates)
    if not dates:
        return []
    idx = pd.to_datetime(sorted(str(d) for d in dates))
    series = pd.Series(idx, index=idx)
    last = series.groupby(pd.Grouper(freq="W-FRI")).max().dropna()
    return last.dt.strftime("%Y-%m-%d").tolist()


def _pct_return(series: pd.Series, periods: int) -> float | None:
    if len(series) <= periods:
        return None
    prev = float(series.iloc[-1 - periods])
    last = float(series.iloc[-1])
    if prev == 0 or pd.isna(prev) or pd.isna(last):
        return None
    return round((last / prev - 1.0) * 100.0, 2)


def _interval_return(series: pd.Series, from_iso: str | None, as_of: str) -> float | None:
    if not from_iso:
        return None
    upto_end = series[series.index <= as_of]
    upto_start = series[series.index <= from_iso]
    if upto_end.empty or upto_start.empty:
        return None
    start = float(upto_start.iloc[-1])
    end = float(upto_end.iloc[-1])
    if start == 0 or pd.isna(start) or pd.isna(end):
        return None
    return round((end / start - 1.0) * 100.0, 2)


def compute_rrg(root: str | Path | None = None, *, date_str: str | None = None,
                from_date: str | None = None,
                benchmark: str = DEFAULT_BENCHMARK, timeframe: str = "daily",
                tail: int = 6, lookback: int = 20, momentum_window: int = 5) -> dict:
    """Compute the RRG snapshot for a date (defaults to the latest available)."""
    benchmark = str(benchmark or DEFAULT_BENCHMARK).strip().upper()
    timeframe = str(timeframe or "daily").strip().lower()
    if timeframe not in TIMEFRAMES:
        raise ValueError(f"unknown timeframe {timeframe!r}")
    tail = max(1, min(int(tail), 12))
    lookback = max(5, min(int(lookback), 120))
    momentum_window = max(2, min(int(momentum_window), 30))
    df = load_sector_warehouse(root)
    if df.empty:
        return {
            "schema_version": 1, "as_of": None, "generated_at": pd.Timestamp.now().isoformat(timespec="seconds"),
            "source": "NSE ind_close_all (eod_warehouse)", "benchmark": None,
            "benchmarks": [], "timeframe": timeframe, "tail": tail, "lookback": lookback,
            "available_dates": [], "period_dates": [], "range": None,
            "date_range": None, "summary": {}, "sectors": [],
            "insufficient": [{"symbol": "", "name": "", "reason": "no sector index data"}],
        }
    dates = sorted(df["date"].unique().tolist())
    available_dates = list(reversed(dates))
    as_of = dates[-1]
    if date_str:
        eligible = [d for d in dates if d <= str(date_str)]
        if not eligible:
            return {
                "schema_version": 1, "as_of": None, "generated_at": pd.Timestamp.now().isoformat(timespec="seconds"),
                "source": "NSE ind_close_all (eod_warehouse)", "benchmark": None,
                "benchmarks": [], "timeframe": timeframe, "tail": tail, "lookback": lookback,
                "available_dates": available_dates, "period_dates": [], "range": None,
                "date_range": None, "summary": {}, "sectors": [],
                "insufficient": [{"symbol": "", "name": "", "reason": "no data for requested date or earlier"}],
            }
        as_of = eligible[-1]
    from_resolved = None
    if from_date:
        if str(from_date) > as_of:
            raise ValueError(f"from date {from_date} is after as-of date {as_of}")
        eligible_from = [d for d in dates if d <= str(from_date)]
        from_resolved = eligible_from[-1] if eligible_from else dates[0]
    period_dates_all = _period_dates_all(dates, timeframe)
    data = df[df["date"] <= as_of].copy()
    bench_rows = data[data["category"] == "benchmark"][["symbol", "name"]].drop_duplicates("symbol").sort_values("name")
    benchmarks = [{"symbol": str(r.symbol), "name": str(r.name)} for r in bench_rows.itertuples()]
    bench_symbols = {b["symbol"] for b in benchmarks}
    if benchmark not in bench_symbols:
        benchmark = DEFAULT_BENCHMARK if DEFAULT_BENCHMARK in bench_symbols else (benchmarks[0]["symbol"] if benchmarks else "")

    sig = _signature(_warehouse_root(root) / "sector_indices")
    cache_key = (str(_warehouse_root(root)), as_of, from_resolved, benchmark, timeframe, tail, lookback, momentum_window, sig)
    now = time.time()
    with _CACHE_LOCK:
        cached = _RESULT_CACHE.get(cache_key)
        if cached and now - cached[0] < _RESULT_CACHE_TTL:
            return cached[1]

    daily_close = data.pivot_table(index="date", columns="symbol", values="close", aggfunc="last").sort_index()
    if benchmark not in daily_close.columns:
        daily_close[benchmark] = pd.NA
    daily_close = daily_close.dropna(subset=[benchmark])
    if daily_close.empty:
        return {"schema_version": 1, "as_of": as_of, "generated_at": pd.Timestamp.now().isoformat(timespec="seconds"),
                "source": "NSE ind_close_all (eod_warehouse)", "benchmark": None,
                "benchmarks": benchmarks, "timeframe": timeframe, "tail": tail, "lookback": lookback,
                "available_dates": available_dates, "period_dates": [], "range": None,
                "date_range": None, "summary": {}, "sectors": [], "insufficient": []}

    sector_meta = (data[data["category"] == "sector"][["symbol", "name", "index_name"]]
                   .drop_duplicates("symbol").set_index("symbol").to_dict("index"))
    close_period = _period_index(daily_close, timeframe)
    period_dates_current = [str(d) for d in close_period.index]
    bench_period = close_period[benchmark]
    bench_daily_series = daily_close[benchmark]
    bench_since_from = _interval_return(bench_daily_series, from_resolved, as_of)
    range_dates = [d for d in period_dates_all if from_resolved and from_resolved <= d <= as_of] if from_resolved else []
    sector_symbols = sorted(s for s in close_period.columns if s != benchmark and s in sector_meta)
    color_map = {sym: SECTOR_COLORS[i % len(SECTOR_COLORS)] for i, sym in enumerate(sector_symbols)}

    sectors = []
    insufficient = []
    for sym in sector_symbols:
        meta = sector_meta.get(sym, {})
        name = str(meta.get("name") or sym)
        close = close_period[sym].reindex(close_period.index)
        if close.empty or int(close.notna().sum()) < lookback + momentum_window:
            insufficient.append({"symbol": sym, "name": name, "reason": "insufficient history"})
            continue
        aligned_bench = bench_period.reindex(close_period.index)
        rs = close / aligned_bench
        ratio = 100.0 * rs / rs.rolling(lookback, min_periods=lookback).mean()
        momentum = 100.0 * ratio / ratio.rolling(momentum_window, min_periods=momentum_window).mean()
        valid = pd.DataFrame({"x": ratio, "y": momentum, "close": close}).dropna()
        if valid.empty:
            insufficient.append({"symbol": sym, "name": name, "reason": "insufficient history"})
            continue
        tail_df = valid.tail(tail)
        tail_points = [
            {"date": str(idx), "x": round(float(row.x), 2), "y": round(float(row.y), 2),
             "close": round(float(row.close), 2)}
            for idx, row in tail_df.iterrows()
        ]
        current = tail_points[-1]
        quadrant = _quadrant(current["x"], current["y"])
        daily_sym = daily_close[sym].dropna()
        latest_change = None
        last_rows = data[(data["symbol"] == sym) & (data["date"] == as_of)]
        if not last_rows.empty and pd.notna(last_rows.iloc[0].get("change_pct")):
            latest_change = round(float(last_rows.iloc[0]["change_pct"]), 2)
        elif len(daily_sym) >= 2:
            latest_change = round((float(daily_sym.iloc[-1]) / float(daily_sym.iloc[-2]) - 1) * 100, 2)
        since_from = _interval_return(daily_sym, from_resolved, as_of)
        relative_since_from = (
            round(since_from - bench_since_from, 2)
            if since_from is not None and bench_since_from is not None else None
        )
        ret = {
            "d1": _pct_return(daily_sym, 1) if latest_change is None else latest_change,
            "w1": _pct_return(daily_sym, 5),
            "m1": _pct_return(daily_sym, 21),
            "m3": _pct_return(daily_sym, 63),
            "since_from": since_from,
            "relative_since_from": relative_since_from,
        }
        sectors.append({
            "symbol": sym,
            "name": name,
            "index_name": str(meta.get("index_name") or ""),
            "color": color_map[sym],
            "current": {**current, "quadrant": quadrant},
            "tail": tail_points,
            "returns": ret,
            "change_pct": latest_change,
            "close": current["close"],
            "since_from": since_from,
            "relative_since_from": relative_since_from,
        })

    sectors.sort(key=lambda s: (-s["current"]["y"], s["name"]))
    counts = {q: 0 for q in QUADRANTS}
    for sec in sectors:
        counts[sec["current"]["quadrant"]] += 1
    advancing = sum(1 for sec in sectors if (sec.get("change_pct") or 0) > 0)
    declining = sum(1 for sec in sectors if (sec.get("change_pct") or 0) < 0)
    unchanged = len(sectors) - advancing - declining
    bench_latest_rows = data[(data["symbol"] == benchmark) & (data["date"] == as_of)]
    bench_close = float(daily_close[benchmark].iloc[-1])
    bench_chg = None
    if not bench_latest_rows.empty and pd.notna(bench_latest_rows.iloc[0].get("change_pct")):
        bench_chg = round(float(bench_latest_rows.iloc[0]["change_pct"]), 2)
    elif len(daily_close[benchmark]) >= 2:
        bench_chg = round((float(daily_close[benchmark].iloc[-1]) / float(daily_close[benchmark].iloc[-2]) - 1) * 100, 2)
    leaders = sorted(sectors, key=lambda s: s["current"]["x"], reverse=True)
    laggards = sorted(sectors, key=lambda s: s["current"]["x"])
    range_start = period_dates_current[-tail] if len(period_dates_current) >= tail else (period_dates_current[0] if period_dates_current else as_of)
    result = {
        "schema_version": 1,
        "as_of": as_of,
        "generated_at": pd.Timestamp.now().isoformat(timespec="seconds"),
        "source": "NSE ind_close_all (eod_warehouse)",
        "benchmark": {"symbol": benchmark, "name": next((b["name"] for b in benchmarks if b["symbol"] == benchmark), benchmark),
                      "close": round(bench_close, 2), "change_pct": bench_chg,
                      "since_from": bench_since_from},
        "benchmarks": benchmarks,
        "timeframe": timeframe,
        "tail": tail,
        "lookback": lookback,
        "momentum_window": momentum_window,
        "available_dates": available_dates,
        "period_dates": period_dates_all,
        "range": ({"from": range_dates[0] if range_dates else from_resolved, "to": as_of,
                   "periods": len(range_dates), "requested_from": from_resolved}
                  if from_resolved else None),
        "date_range": {"start": range_start, "end": as_of},
        "summary": {
            **counts,
            "total": len(sectors),
            "advancing": advancing,
            "declining": declining,
            "unchanged": unchanged,
            "top_leader": {"symbol": leaders[0]["symbol"], "name": leaders[0]["name"], "x": leaders[0]["current"]["x"]} if leaders else None,
            "top_laggard": {"symbol": laggards[0]["symbol"], "name": laggards[0]["name"], "x": laggards[0]["current"]["x"]} if laggards else None,
        },
        "sectors": sectors,
        "insufficient": insufficient,
    }
    with _CACHE_LOCK:
        _RESULT_CACHE[cache_key] = (time.time(), result)
        if len(_RESULT_CACHE) > _RESULT_CACHE_MAX:
            oldest = sorted(_RESULT_CACHE.items(), key=lambda kv: kv[1][0])[: len(_RESULT_CACHE) - _RESULT_CACHE_MAX]
            for key, _ in oldest:
                _RESULT_CACHE.pop(key, None)
    return result


def reset_caches() -> None:
    with _CACHE_LOCK:
        _WAREHOUSE_CACHE.clear()
        _RESULT_CACHE.clear()
