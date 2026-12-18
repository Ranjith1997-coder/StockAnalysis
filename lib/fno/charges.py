"""Statutory charges, loaded from the effective-dated ``configs/charges.yaml``."""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date as _date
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
    effective_from="2024-10-01", brokerage_per_order=20.0, stt_sell_pct=0.001,
    stt_exercise_pct=0.00125, exchange_charges_pct={"NSE": 0.0003553, "BSE": 0.000325},
    stamp_duty_buy_pct=0.00003, sebi_fee_per_crore=10.0, gst_pct=0.18,
)


@dataclass(frozen=True)
class ChargesSchedule:
    schedules: tuple[Charges, ...]

    def for_date(self, day=None) -> Charges:
        day_str = (day.isoformat() if hasattr(day, "isoformat") else str(day or _date.today()))[:10]
        chosen = self.schedules[0]
        for ch in self.schedules:
            if ch.effective_from <= day_str:
                chosen = ch
            else:
                break
        return chosen

    def latest(self) -> Charges:
        return self.schedules[-1]


def _parse_charges(raw: dict, common: dict) -> Charges:
    merged = {**common, **raw}
    return Charges(
        effective_from=str(merged.get("effective_from", "")),
        brokerage_per_order=float(merged["brokerage_per_order"]),
        stt_sell_pct=float(merged["stt_sell_pct"]),
        stt_exercise_pct=float(merged["stt_exercise_pct"]),
        exchange_charges_pct={str(k).upper(): float(v) for k, v in dict(merged["exchange_charges_pct"]).items()},
        stamp_duty_buy_pct=float(merged["stamp_duty_buy_pct"]),
        sebi_fee_per_crore=float(merged["sebi_fee_per_crore"]),
        gst_pct=float(merged["gst_pct"]),
    )


@lru_cache(maxsize=4)
def load_charge_schedule(path: str | None = None) -> ChargesSchedule:
    target = Path(path) if path else DEFAULT_CHARGES_PATH
    try:
        raw = yaml.safe_load(target.read_text(encoding="utf-8")) or {}
        if "schedules" in raw:
            common = {k: raw[k] for k in ("brokerage_per_order", "stamp_duty_buy_pct", "gst_pct") if k in raw}
            sched = sorted((_parse_charges(dict(item), common) for item in raw["schedules"]),
                           key=lambda c: c.effective_from)
            if not sched:
                raise ValueError("empty schedules")
            return ChargesSchedule(tuple(sched))
        required = ("brokerage_per_order", "stt_sell_pct", "stt_exercise_pct",
                    "exchange_charges_pct", "stamp_duty_buy_pct", "sebi_fee_per_crore", "gst_pct")
        if any(k not in raw for k in required):
            raise ValueError("missing keys")
        return ChargesSchedule((_parse_charges(raw, {}),))
    except Exception as exc:
        logger.warning("[charges] using defaults (%s): %s", target, exc)
        return ChargesSchedule((DEFAULT_CHARGES,))


def load_charges(path: str | None = None, on_date=None) -> Charges:
    """Charges effective on a date (default: latest schedule for today)."""
    return load_charge_schedule(path).for_date(on_date)
