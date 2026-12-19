"""Passive Monday CAS probe: samples existing Redis ticks (no new Kite WS).

Run around 15:29-15:50 IST. Writes JSONL rows to data/ops/cas_probe_YYYY-MM-DD.jsonl.
Does not change strategy/paper state; ClosingIndexProvider checks are read-only.
"""
from __future__ import annotations

import argparse
import json
import math
import os
import time
from datetime import date, datetime, time as dtime
from pathlib import Path
from zoneinfo import ZoneInfo

IST = ZoneInfo("Asia/Kolkata")
DEFAULT_SYMBOLS = ("NIFTY", "BANKNIFTY", "SENSEX", "INDIA_VIX", "GIFTNIFTY")


def _f(value):
    try:
        f = float(value)
        return f if math.isfinite(f) else None
    except (TypeError, ValueError):
        return None


def _tick_json(raw):
    try:
        return json.loads(raw) if isinstance(raw, (str, bytes)) else (raw if isinstance(raw, dict) else {})
    except (ValueError, TypeError):
        return {}


def _max_numeric(values):
    vals = [v for v in (_f(x) for x in values) if v is not None]
    return max(vals) if vals else None


def collect_tick_sample(redis, now_ist: datetime, date_str: str, prev_state=None,
                        symbols=DEFAULT_SYMBOLS):
    local = now_ist.astimezone(IST) if now_ist.tzinfo else now_ist.replace(tzinfo=IST)
    symbols = tuple(symbols or DEFAULT_SYMBOLS)
    prev_state = dict(prev_state or {})
    state = {}
    row = {
        "ts_ist": local.isoformat(timespec="seconds"),
        "date": date_str,
        "kind": "ticks",
        "symbols": {},
    }
    changes = {"spot": [], "futures": [], "options": []}
    for sym in symbols:
        tick = redis.hgetall(f"data:tick:{sym}") or {}
        spot = {
            "last_price": _f(tick.get("last_price")),
            "timestamp": str(tick.get("timestamp") or ""),
            "tick_count": _f(tick.get("tick_count")),
        }
        ft = redis.hgetall(f"data:futures_live:{sym}") or {}
        futures = {
            "current_ltp": _f(ft.get("current_ltp")),
            "current_oi": _f(ft.get("current_oi")),
            "next_ltp": _f(ft.get("next_ltp")),
        }
        agg = redis.hgetall(f"data:options_agg:{sym}") or {}
        expiry = str(agg.get("expiry") or "")[:10]
        live = redis.hgetall(f"data:options_live:{sym}:{expiry}") if expiry else {}
        recv_ts = []
        trade_ts = []
        for raw in (live or {}).values():
            t = _tick_json(raw)
            if t.get("recv_ts") is not None:
                recv_ts.append(t.get("recv_ts"))
            if t.get("last_trade_time") is not None:
                trade_ts.append(t.get("last_trade_time"))
            elif t.get("timestamp") is not None:
                trade_ts.append(t.get("timestamp"))
        options = {
            "expiry": expiry,
            "row_count": len(live or {}),
            "last_recv_ts": _max_numeric(recv_ts),
            "last_trade_ts": _max_numeric(trade_ts),
            "is_expiring": bool(expiry and expiry == date_str),
        }
        row["symbols"][sym] = {"spot": spot, "futures": futures, "options": options}
        state[sym] = {"spot": spot, "futures": futures, "options": options}
    for sym, cur in state.items():
        old = prev_state.get(sym) or {}
        if old:
            if cur["spot"] != old.get("spot"):
                changes["spot"].append(sym)
            if cur["futures"] != old.get("futures"):
                changes["futures"].append(sym)
            if cur["options"] != old.get("options"):
                changes["options"].append(sym)
    row["changes"] = changes
    return row, state


def collect_close_sample(provider, date_str: str, now_ist: datetime, symbols=DEFAULT_SYMBOLS):
    local = now_ist.astimezone(IST) if now_ist.tzinfo else now_ist.replace(tzinfo=IST)
    index_symbols = [s for s in (symbols or DEFAULT_SYMBOLS) if s in ("NIFTY", "BANKNIFTY", "SENSEX")]
    out = {"ts_ist": local.isoformat(timespec="seconds"), "date": date_str,
           "kind": "close", "symbols": {}}
    for sym in index_symbols:
        try:
            value = provider.get(sym, date_str, now=local)
        except Exception as exc:  # probe must never fail the run
            out["symbols"][sym] = {"value": None, "available": False, "error": str(exc)[:120]}
            continue
        out["symbols"][sym] = {"value": value, "available": value is not None}
    return out


def append_jsonl(path: Path, row: dict) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "a", encoding="utf-8") as fh:
        fh.write(json.dumps(row, default=str) + "\n")
        fh.flush()
        os.fsync(fh.fileno())


def _parse_hms(value: str, fallback: dtime) -> dtime:
    try:
        parts = [int(x) for x in str(value).split(":")]
        while len(parts) < 3:
            parts.append(0)
        return dtime(parts[0], parts[1], parts[2])
    except (TypeError, ValueError):
        return fallback


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--date", default=None, help="YYYY-MM-DD (default today IST)")
    ap.add_argument("--start", default="15:29:00")
    ap.add_argument("--end", default="15:46:30")
    ap.add_argument("--interval", type=float, default=5.0)
    ap.add_argument("--close-check-from", default="15:35:00")
    ap.add_argument("--close-check-until", default="15:50:00")
    ap.add_argument("--close-check-interval", type=float, default=90.0)
    ap.add_argument("--no-close-check", action="store_true")
    ap.add_argument("--out", default=None)
    ap.add_argument("--redis-url", default=os.getenv("REDIS_URL", "redis://localhost:6379/0"))
    args = ap.parse_args(argv)

    now = datetime.now(IST)
    date_str = args.date or now.date().isoformat()
    out = Path(args.out or f"data/ops/cas_probe_{date_str}.jsonl")
    day = date.fromisoformat(date_str)
    start_dt = datetime.combine(day, _parse_hms(args.start, dtime(15, 29)), tzinfo=IST)
    end_dt = datetime.combine(day, _parse_hms(args.end, dtime(15, 46, 30)), tzinfo=IST)
    close_from = datetime.combine(day, _parse_hms(args.close_check_from, dtime(15, 35)), tzinfo=IST)
    close_until = datetime.combine(day, _parse_hms(args.close_check_until, dtime(15, 50)), tzinfo=IST)

    import redis as redis_lib
    redis = redis_lib.Redis.from_url(args.redis_url, decode_responses=True)
    provider = None
    if not args.no_close_check:
        from lib.market.closes import ClosingIndexProvider
        provider = ClosingIndexProvider(root=None)

    while datetime.now(IST) < start_dt:
        time.sleep(min(15.0, max(0.5, (start_dt - datetime.now(IST)).total_seconds())))

    state = {}
    next_close = close_from
    while True:
        now = datetime.now(IST)
        if now > max(end_dt, close_until if provider else end_dt):
            break
        if now <= end_dt:
            row, state = collect_tick_sample(redis, now, date_str, prev_state=state)
            append_jsonl(out, row)
        if provider is not None and close_from <= now <= close_until and now >= next_close:
            append_jsonl(out, collect_close_sample(provider, date_str, now))
            next_close = now + __import__("datetime").timedelta(seconds=args.close_check_interval)
        time.sleep(max(1.0, args.interval))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
