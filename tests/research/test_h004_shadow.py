"""H-004 shadow: watermark, non-overlap spacing and existing-entry exclusion."""
from __future__ import annotations

from tools.research.h004_shadow import select_forward_dates


def _dates(n=30):
    return [f"2026-11-{d:02d}" for d in range(1, n + 1)]


def test_forward_dates_respect_watermark_and_spacing():
    dates = _dates(30)
    signals = [dates[i] for i in (3, 4, 8, 12, 20, 25)]
    chosen = select_forward_dates(signals, dates, [], after="2026-11-10")
    # after = index 9; first allowed signal is index 12 (>=10 and > watermark), then 20 (gap 8 no), 25? 25-12=13 no
    assert chosen == [dates[12]]
    chosen2 = select_forward_dates(signals, dates, [], after="2026-11-01", horizon=5)
    assert chosen2 == [dates[3], dates[8], dates[20], dates[25]]   # gaps >=5 (20->25)


def test_existing_entries_are_never_reopened():
    dates = _dates(30)
    signals = [dates[i] for i in (5, 10, 20)]
    chosen = select_forward_dates(signals, dates, [dates[5]], after="2026-11-01", horizon=10)
    assert dates[5] not in chosen
    assert chosen == [dates[20]]        # 10 - 5 = 5 < 10 rejected, 20 - 5 = 15 accepted
