"""Days that must not enter hit-rate statistics.

A day is listed here when its *live* ledger or its capture is known to be
unusable, even if the replay itself runs. The backtester refuses such dates
unless explicitly allowed for debugging.
"""
from __future__ import annotations

from datetime import date, datetime, time as dtime
from zoneinfo import ZoneInfo

from lib.market.session import get_schedule

IST = ZoneInfo("Asia/Kolkata")
EXPECTED_SNAPSHOTS_PER_SYMBOL = 748      # 09:15-15:30 at 30 s
CAS_EXTENDED_SNAPSHOTS_PER_SYMBOL = 30

CONTAMINATED_DAYS: dict[str, str] = {
    "2026-12-14": (
        "WebSocket silent stall: ticks stopped at ~10:22 while both sockets "
        "still reported connected; capture frozen at 10:49, entries blocked by "
        "stale_options_agg. No WS liveness watchdog exists yet"
    ),
    "2026-12-04": (
        "83-minute platform outage 10:24-11:47 IST (abrupt power loss; battery "
        "0%/not charging, no UPS). Capture, analysis and paper stopped; open_oi "
        "baseline reset on the 11:41 restart"
    ),
    "2026-11-30": (
        "phantom BANKNIFTY credit spread from stale-LTP fills "
        "(credit 754 vs 200-pt max payoff); capture partial after OOM restarts"
    ),
}


def expected_snapshots_per_symbol(trade_date=None, *, expiry=None, env=None) -> int:
    if trade_date is None:
        return EXPECTED_SNAPSHOTS_PER_SYMBOL
    day = date.fromisoformat(str(trade_date)[:10])
    sched = get_schedule(datetime.combine(day, dtime(10, 0), tzinfo=IST),
                         expiry=expiry, env=env, trading_day=True)
    return int(sched.expected_chain_snapshots)


def coverage(snapshot_counts: dict[str, int], *, trade_date=None,
             expiry=None, env=None) -> dict:
    """Capture completeness per symbol, relative to the CTS/CAS expected count."""
    expected = expected_snapshots_per_symbol(trade_date, expiry=expiry, env=env)
    if expected <= 0:
        expected = EXPECTED_SNAPSHOTS_PER_SYMBOL
    per_symbol = {
        symbol: round(count / expected, 3)
        for symbol, count in snapshot_counts.items()
    }
    worst = min(per_symbol.values()) if per_symbol else 0.0
    return {
        "per_symbol": per_symbol,
        "expected_per_symbol": expected,
        "worst": worst,
        "partial": worst < 0.99,
    }
