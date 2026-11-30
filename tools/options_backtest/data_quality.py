"""Days that must not enter hit-rate statistics.

A day is listed here when its *live* ledger or its capture is known to be
unusable, even if the replay itself runs. The backtester refuses such dates
unless explicitly allowed for debugging.
"""
from __future__ import annotations

EXPECTED_SNAPSHOTS_PER_SYMBOL = 748      # 09:15-15:30 at 30 s

CONTAMINATED_DAYS: dict[str, str] = {
    "2026-11-30": (
        "phantom BANKNIFTY credit spread from stale-LTP fills "
        "(credit 754 vs 200-pt max payoff); capture partial after OOM restarts"
    ),
}


def coverage(snapshot_counts: dict[str, int]) -> dict:
    """Capture completeness per symbol, relative to a full 30 s session."""
    per_symbol = {
        symbol: round(count / EXPECTED_SNAPSHOTS_PER_SYMBOL, 3)
        for symbol, count in snapshot_counts.items()
    }
    worst = min(per_symbol.values()) if per_symbol else 0.0
    return {
        "per_symbol": per_symbol,
        "worst": worst,
        "partial": worst < 0.99,
    }
