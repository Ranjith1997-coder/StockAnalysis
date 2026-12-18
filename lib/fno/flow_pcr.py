"""I7: intraday volume / turnover PCR within a spot band."""
from __future__ import annotations

from typing import Mapping
from lib.logging_util import get_logger

logger = get_logger("fno.flow_pcr")


def _num(value, key="volume") -> float:
    if isinstance(value, Mapping):
        v = value.get(key)
    else:
        v = value
    try:
        f = float(v)
    except (TypeError, ValueError) as exc:
        logger.debug("[flow_pcr] non-numeric value skipped: %s", exc)
        return 0.0
    return f if f > 0 else 0.0


def flow_pcr(
    options_live: Mapping[float, Mapping[str, Mapping]],
    spot: float,
    band_pct: float = 0.05,
    divergence_threshold: float = 0.25,
) -> dict:
    if spot <= 0:
        return {"oi_pcr": None, "vol_pcr": None, "turnover_pcr": None,
                "divergence": None}
    lo, hi = spot * (1.0 - band_pct), spot * (1.0 + band_pct)
    ce_oi = pe_oi = ce_vol = pe_vol = ce_to = pe_to = 0.0
    for strike, sides in options_live.items():
        try:
            k = float(strike)
        except (TypeError, ValueError) as exc:
            logger.debug("[flow_pcr] invalid strike %r skipped: %s", strike, exc)
            continue
        if k < lo or k > hi:
            continue
        for opt, prefix in (("CE", "ce"), ("PE", "pe")):
            tick = sides.get(opt) or {}
            oi = _num(tick, "oi")
            vol = _num(tick, "volume")
            ltp = _num(tick, "ltp") or _num(tick, "last_price")
            if prefix == "ce":
                ce_oi += oi
                ce_vol += vol
                ce_to += vol * ltp
            else:
                pe_oi += oi
                pe_vol += vol
                pe_to += vol * ltp
    def ratio(num, den):
        return round(num / den, 4) if den > 0 else None
    oi_pcr = ratio(pe_oi, ce_oi)
    vol_pcr = ratio(pe_vol, ce_vol)
    turnover_pcr = ratio(pe_to, ce_to)
    divergence = None
    if oi_pcr is not None and vol_pcr is not None:
        gap = vol_pcr - oi_pcr
        if gap >= divergence_threshold:
            divergence = "BULLISH"
        elif gap <= -divergence_threshold:
            divergence = "BEARISH"
    return {"oi_pcr": oi_pcr, "vol_pcr": vol_pcr,
            "turnover_pcr": turnover_pcr, "divergence": divergence}
