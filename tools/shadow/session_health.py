"""Session-integrity checks for shadow evaluation on captured chains."""
from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import time

from tools.options_backtest.loader import DayData, Snapshot

ENTRY_TIME = time(9, 45)
EXIT_TIME = time(14, 0)
WINDOW_START = time(9, 15)
WINDOW_END = time(14, 5)
MAX_GAP_S = 90.0
ENTRY_TOL_S = 60.0
EXIT_TOL_S = 120.0


@dataclass(frozen=True)
class SessionHealth:
    ok: bool
    reasons: tuple[str, ...]
    snapshot_count: int
    max_gap_s: float | None
    entry_quote_ok: bool
    exit_quote_ok: bool

    def record(self, date: str, symbol: str) -> dict:
        return {
            "date": date,
            "symbol": symbol,
            "status": "OK" if self.ok else "SKIPPED",
            "reasons": ";".join(self.reasons),
            "snapshot_count": self.snapshot_count,
            "max_gap_s": self.max_gap_s,
            "entry_quote_ok": self.entry_quote_ok,
            "exit_quote_ok": self.exit_quote_ok,
        }


def _seconds(t) -> float:
    return t.hour * 3600 + t.minute * 60 + t.second + t.microsecond / 1_000_000.0


def _num(value) -> float | None:
    try:
        if value is None:
            return None
        f = float(value)
        return f if math.isfinite(f) else None
    except (TypeError, ValueError):
        return None


def _quote_ok(snapshot: Snapshot) -> bool:
    if not snapshot.spot or snapshot.spot <= 0:
        return False
    frame = snapshot.frame
    if frame is None or len(frame) == 0:
        return False
    atm = snapshot.atm_strike
    if atm is None:
        strikes = []
        for value in frame["strike"].tolist():
            f = _num(value)
            if f is not None:
                strikes.append(f)
        if not strikes:
            return False
        atm = min(strikes, key=lambda k: abs(k - snapshot.spot))
    for side in ("CE", "PE"):
        rows = frame[(frame["strike"].astype(float) == float(atm)) & (frame["side"] == side)]
        if rows.empty:
            return False
        row = rows.iloc[0]
        bid, ask, ltp = _num(row.get("bid")), _num(row.get("ask")), _num(row.get("ltp"))
        if bid is None or ask is None or ltp is None:
            return False
        if bid <= 0 or ask <= bid or ltp <= 0:
            return False
    return True


def _nearest(snapshots: list[Snapshot], target: time, tol_s: float) -> Snapshot | None:
    target_s = _seconds(target)
    best = None
    best_diff = None
    for snap in snapshots:
        try:
            ts = snap.ts.time() if hasattr(snap.ts, "time") else snap.ts
            diff = abs(_seconds(ts) - target_s)
        except (AttributeError, TypeError, ValueError):
            continue
        if best_diff is None or diff < best_diff:
            best, best_diff = snap, diff
    if best is None or best_diff is None or best_diff > tol_s:
        return None
    return best


def check_snapshots(
    snapshots: list[Snapshot],
    *,
    entry_time: time = ENTRY_TIME,
    exit_time: time = EXIT_TIME,
    window_start: time = WINDOW_START,
    window_end: time = WINDOW_END,
    max_gap_s: float = MAX_GAP_S,
    entry_tol_s: float = ENTRY_TOL_S,
    exit_tol_s: float = EXIT_TOL_S,
) -> SessionHealth:
    reasons: list[str] = []
    ordered = sorted(snapshots, key=lambda s: s.ts)
    window = []
    for snap in ordered:
        try:
            ts = snap.ts.time() if hasattr(snap.ts, "time") else snap.ts
            if window_start <= ts <= window_end:
                window.append(snap)
        except (AttributeError, TypeError, ValueError):
            continue
    max_gap = None
    if len(window) < 2:
        reasons.append("insufficient_snapshots")
    else:
        gaps = []
        for a, b in zip(window, window[1:]):
            gaps.append(_seconds(b.ts.time()) - _seconds(a.ts.time()))
        max_gap = round(max(gaps), 1) if gaps else None
        if max_gap is not None and max_gap > max_gap_s:
            reasons.append("snapshot_gap_gt_max")
    entry = _nearest(ordered, entry_time, entry_tol_s)
    exit_snap = _nearest(ordered, exit_time, exit_tol_s)
    if entry is None:
        reasons.append("missing_entry_snapshot")
    else:
        if not str(entry.expiry or "").strip():
            reasons.append("missing_expiry")
        if not entry.spot or entry.spot <= 0:
            reasons.append("zero_entry_spot")
        elif not _quote_ok(entry):
            reasons.append("entry_quotes_not_two_sided")
    if exit_snap is None:
        reasons.append("missing_exit_snapshot")
    else:
        if not exit_snap.spot or exit_snap.spot <= 0:
            reasons.append("zero_exit_spot")
        elif not _quote_ok(exit_snap):
            reasons.append("exit_quotes_not_two_sided")
    entry_ok = entry is not None and bool(entry.spot and entry.spot > 0) and _quote_ok(entry)
    exit_ok = exit_snap is not None and bool(exit_snap.spot and exit_snap.spot > 0) and _quote_ok(exit_snap)
    return SessionHealth(
        ok=not reasons, reasons=tuple(reasons),
        snapshot_count=len(window), max_gap_s=max_gap,
        entry_quote_ok=entry_ok, exit_quote_ok=exit_ok,
    )


def check_session(day: DayData) -> SessionHealth:
    return check_snapshots(day.snapshots())
