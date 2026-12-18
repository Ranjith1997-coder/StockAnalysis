"""I11: futures basis and rollover percentage helpers."""
from __future__ import annotations


def basis_pct(futures_price: float, spot: float) -> float | None:
    try:
        f, s = float(futures_price), float(spot)
    except (TypeError, ValueError):
        return None
    if s <= 0:
        return None
    return (f - s) / s * 100.0


def rollover_pct(curr_oi: float, next_oi: float) -> float | None:
    try:
        c, n = float(curr_oi), float(next_oi)
    except (TypeError, ValueError):
        return None
    total = c + n
    if total <= 0:
        return None
    return n / total * 100.0


def in_rollover_window(days_to_expiry: int | float | None, window_days: int = 5) -> bool:
    if days_to_expiry is None:
        return False
    try:
        d = float(days_to_expiry)
    except (TypeError, ValueError):
        return False
    return 0 <= d <= window_days
