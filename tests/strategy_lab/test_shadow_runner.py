"""STR-0 runner: frozen config, dedupe append."""
from __future__ import annotations

from pathlib import Path

from tools.shadow.s_a_runner import FROZEN, append_rows


def test_frozen_rule_matches_findings():
    assert FROZEN.family == "call_spread"
    assert (FROZEN.short_f, FROZEN.wing_f) == (0.5, 0.25)
    assert (FROZEN.entry_label, FROZEN.target, FROZEN.stop_mult, FROZEN.trend) == (
        "09:45", 0.65, 1.0, "fade",
    )


def test_append_rows_is_idempotent(tmp_path: Path):
    out = tmp_path / "s_a.parquet"
    row = {"date": "2026-12-17", "symbol": "BANKNIFTY", "entry_label": "09:45",
           "exit_ts": "2026-12-17T14:00:00", "net_pnl": 1234.0}
    assert append_rows(out, [row]) == 1
    assert append_rows(out, [row]) == 0
    row2 = {**row, "date": "2026-12-18", "net_pnl": 900.0}
    assert append_rows(out, [row2]) == 1
    import pandas as pd
    df = pd.read_parquet(out)
    assert len(df) == 2 and set(df["date"]) == {"2026-12-17", "2026-12-18"}
