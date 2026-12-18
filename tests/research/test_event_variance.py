"""Event variance NNLS: synthetic recovery of a scheduled-event variance gap."""
from __future__ import annotations

import pytest

from tools.research.event_variance import event_var_decomp, strip_event_var


def test_recovers_event_gap_variance():
    # trading days Mon-Fri inside 2025-01-06..2025-02-28
    import pandas as pd
    td = [d.strftime("%Y-%m-%d") for d in pd.bdate_range("2025-01-06", "2025-02-28")]
    t = "2025-01-06"
    # expiries: 7d, 14d, 28d after t; one event in 2025-01-20 (inside 2nd gap)
    from datetime import date, timedelta
    e1 = (date.fromisoformat(t) + timedelta(days=7)).isoformat()
    e2 = (date.fromisoformat(t) + timedelta(days=21)).isoformat()
    e3 = (date.fromisoformat(t) + timedelta(days=35)).isoformat()
    event_day = (date.fromisoformat(t) + timedelta(days=14)).isoformat()
    reaction = {event_day}
    v0 = 0.04 / 252.0   # daily diffusive variance (annualised 4% vol -> daily ~0.04/252? treat as trading variance units)
    v_ev = 0.0006
    slices = []
    for e in (e1, e2, e3):
        nj = sum(1 for d in td if t < d <= e)
        ev = sum(1 for d in td if t < d <= e and d in reaction)
        w = (nj - ev) * v0 + (v_ev if ev else 0.0)
        Tdays = (date.fromisoformat(e) - date.fromisoformat(t)).days
        slices.append((e, w / (Tdays / 365.0 * 252.0)))
    dec = event_var_decomp(slices, td, t, reaction)
    assert dec["valid"] and len(dec["gap_vars"]) == 1
    assert dec["gap_vars"][0] == pytest.approx(0.0006, rel=1e-3)
    clean = strip_event_var(dec, slices[-1][1], t, e3, reaction, td)
    assert clean < slices[-1][1]
