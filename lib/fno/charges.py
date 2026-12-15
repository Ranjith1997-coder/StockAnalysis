"""Statutory charges, loaded from ``configs/charges.yaml``.

One loader for paper trading, the backtester and any future live adapter, so a
rate change is a one-line config edit with an effective date, not a search for
duplicated constants. Falls back to the current defaults (with a warning) if the
file is missing or malformed, so research tools never fail on a config typo.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path
from typing import Mapping

import yaml

from lib.logging_util import get_logger

logger = get_logger("fno.charges")

_REPO_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_CHARGES_PATH = _REPO_ROOT / "configs" / "charges.yaml"

BSE_SYMBOLS = frozenset({"SENSEX", "BANKEX"})


@dataclass(frozen=True)
class Charges:
    effective_from: str
    brokerage_per_order: float
    stt_sell_pct: float
    stt_exercise_pct: float
    exchange_charges_pct: Mapping[str, float] = field(default_factory=dict)
    stamp_duty_buy_pct: float = 0.00003
    sebi_fee_per_crore: float = 10.0
    gst_pct: float = 0.18

    def exchange_pct(self, symbol: str, exchange: str | None = None) -> float:
        if exchange is None:
            exchange = "BSE" if symbol in BSE_SYMBOLS else "NSE"
        return float(self.exchange_charges_pct.get(exchange, 0.0))


DEFAULT_CHARGES = Charges(
    effective_from="2024-10-01",
    brokerage_per_order=20.0,
    stt_sell_pct=0.001,
    stt_exercise_pct=0.00125,
    exchange_charges_pct={"NSE": 0.0003503, "BSE": 0.000325},
    stamp_duty_buy_pct=0.00003,
    sebi_fee_per_crore=10.0,
    gst_pct=0.18,
)


@lru_cache(maxsize=4)
def load_charges(path: str | None = None) -> Charges:
    """Load charges from YAML; safe fallback to :data:`DEFAULT_CHARGES`."""
    target = Path(path) if path else DEFAULT_CHARGES_PATH
    try:
        raw = yaml.safe_load(target.read_text(encoding="utf-8")) or {}
        required = (
            "brokerage_per_order",
            "stt_sell_pct",
            "stt_exercise_pct",
            "exchange_charges_pct",
            "stamp_duty_buy_pct",
            "sebi_fee_per_crore",
            "gst_pct",
        )
        missing = [key for key in required if key not in raw]
        if missing:
            raise ValueError(f"missing keys: {missing}")
        return Charges(
            effective_from=str(raw.get("effective_from", "")),
            brokerage_per_order=float(raw["brokerage_per_order"]),
            stt_sell_pct=float(raw["stt_sell_pct"]),
            stt_exercise_pct=float(raw["stt_exercise_pct"]),
            exchange_charges_pct={
                str(k).upper(): float(v)
                for k, v in dict(raw["exchange_charges_pct"]).items()
            },
            stamp_duty_buy_pct=float(raw["stamp_duty_buy_pct"]),
            sebi_fee_per_crore=float(raw["sebi_fee_per_crore"]),
            gst_pct=float(raw["gst_pct"]),
        )
    except Exception as exc:
        logger.warning("[charges] using defaults (%s): %s", target, exc)
        return DEFAULT_CHARGES
