"""Charges load from the versioned config and match the paper cost model."""

from __future__ import annotations

from pathlib import Path

import pytest

from lib.fno.charges import DEFAULT_CHARGES, load_charges


def test_loads_repo_config():
    charges = load_charges()
    assert charges.effective_from
    assert charges.stt_exercise_pct == pytest.approx(0.0015)
    assert charges.exchange_pct("NIFTY") == pytest.approx(0.0003553)
    assert charges.exchange_pct("SENSEX") == pytest.approx(0.000325)
    assert charges.brokerage_per_order == pytest.approx(20.0)


def test_missing_file_falls_back_to_defaults(tmp_path: Path):
    charges = load_charges(str(tmp_path / "absent.yaml"))
    assert charges == DEFAULT_CHARGES


def test_malformed_file_falls_back_to_defaults(tmp_path: Path):
    path = tmp_path / "bad.yaml"
    path.write_text("brokerage_per_order: 20\n", encoding="utf-8")
    assert load_charges(str(path)) == DEFAULT_CHARGES


def test_paper_models_use_config_values():
    from services.paper_trading import models

    charges = load_charges()
    assert models.DEFAULT_STT_PCT == charges.stt_sell_pct
    assert models.STT_EXERCISE_PCT == charges.stt_exercise_pct
    assert models.DEFAULT_BROKERAGE_PER_ORDER == charges.brokerage_per_order
    assert models.GST_PCT == charges.gst_pct


def test_exercise_stt_is_charged_on_intrinsic_only():
    from services.paper_trading.models import compute_exercise_stt

    assert compute_exercise_stt(100.0, 75) == pytest.approx(100.0 * 75 * 0.0015)
    assert compute_exercise_stt(0.0, 75) == 0.0
    assert compute_exercise_stt(-10.0, 75) == 0.0


def test_effective_dated_stt_schedule():
    from lib.fno.charges import load_charges
    assert load_charges(on_date="2020-01-02").stt_sell_pct == pytest.approx(0.0005)
    assert load_charges(on_date="2023-05-02").stt_sell_pct == pytest.approx(0.000625)
    assert load_charges(on_date="2025-01-02").stt_sell_pct == pytest.approx(0.001)
    assert load_charges(on_date="2026-04-02").stt_sell_pct == pytest.approx(0.0015)
    assert load_charges(on_date="2026-04-02").stt_exercise_pct == pytest.approx(0.0015)
    assert load_charges(on_date="2027-01-02").exchange_pct("SENSEX") == pytest.approx(0.000355)
