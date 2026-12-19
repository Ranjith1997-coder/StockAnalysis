"""Single source of truth for Indian market session phases (CAS-aware).

Working schedule (behind CAS_SESSION_ENABLED, effective 2026-12-07):
  - Continuous equity/index/F&O close: 15:30 IST
  - Cash Closing Auction Session: 15:30-15:40 IST
  - Non-expiring index F&O (options/futures): 15:45 IST
  - Expiring index F&O contracts: 15:30 IST
Legacy/pre-cutover/flag-disabled schedule: everything closes 15:30.

Fail-closed: unparseable dates, malformed override files or ambiguous override
times yield SessionPhase.UNKNOWN with is_trading_day False and no time fields.
"""
from __future__ import annotations

import os
from dataclasses import asdict, dataclass
from datetime import date, datetime, time as dtime
from enum import Enum
from pathlib import Path
from zoneinfo import ZoneInfo

from lib.logging_util import get_logger

logger = get_logger("market.session")
IST = ZoneInfo("Asia/Kolkata")

CAS_EFFECTIVE_DATE = date(2026, 12, 7)
LEGACY_CLOSE = dtime(15, 30)
CAS_REF_START = dtime(15, 30)
CAS_REF_END = dtime(15, 31)
CAS_ENTRY_END = dtime(15, 36)
CAS_DEFAULT_CASH_END = dtime(15, 40)
CAS_DEFAULT_FNO_CLOSE = dtime(15, 45)
CAS_DEFAULT_INDEX_PUBLISH_AFTER = dtime(15, 46)
CAS_EXPIRY_INDEX_PUBLISH_AFTER = dtime(15, 35)
BASE_EXPECTED_SNAPSHOTS_PER_SYMBOL = 748
CAS_EXTENDED_SNAPSHOTS_PER_SYMBOL = 30
DEFAULT_OVERRIDES_PATH = Path(__file__).resolve().parents[2] / "data" / "market" / "session_overrides.yaml"


class SessionPhase(str, Enum):
    PRE_OPEN = "PRE_OPEN"
    OPEN = "OPEN"
    CAS_REFERENCE = "CAS_REFERENCE"
    CAS_ENTRY = "CAS_ENTRY"
    CAS_MATCH = "CAS_MATCH"
    FNO_EXTENDED = "FNO_EXTENDED"
    POST_CLOSE = "POST_CLOSE"
    CLOSED = "CLOSED"
    UNKNOWN = "UNKNOWN"


ACTIVE_PHASES = frozenset({
    SessionPhase.OPEN, SessionPhase.CAS_REFERENCE, SessionPhase.CAS_ENTRY,
    SessionPhase.CAS_MATCH, SessionPhase.FNO_EXTENDED,
})
CAS_WINDOW_PHASES = frozenset({
    SessionPhase.CAS_REFERENCE, SessionPhase.CAS_ENTRY,
    SessionPhase.CAS_MATCH, SessionPhase.FNO_EXTENDED,
})


def is_active_phase(value) -> bool:
    if isinstance(value, SessionPhase):
        return value in ACTIVE_PHASES
    try:
        return SessionPhase(str(value)) in ACTIVE_PHASES
    except ValueError:
        return False


@dataclass(frozen=True)
class SessionSchedule:
    trade_date: str | None
    phase: SessionPhase
    is_trading_day: bool
    is_expiry_day: bool
    regime: str
    cash_cas_end: dtime | None
    fno_close: dtime | None
    contract_close: dtime | None
    index_close_publish_after: dtime | None
    expected_chain_snapshots: int
    source: str

    def as_dict(self) -> dict:
        out = asdict(self)
        out["phase"] = self.phase.value
        for key in ("cash_cas_end", "fno_close", "contract_close", "index_close_publish_after"):
            value = out.get(key)
            out[key] = value.strftime("%H:%M") if isinstance(value, dtime) else value
        return out


def _env_flag(name: str, default: bool, env: dict | None = None) -> bool:
    source = os.environ if env is None else env
    raw = source.get(name)
    if raw is None:
        return default
    return str(raw).strip().lower() in {"1", "true", "yes", "on"}


def cas_session_enabled(env: dict | None = None) -> bool:
    return _env_flag("CAS_SESSION_ENABLED", False, env)


def cas_capture_extended(env: dict | None = None) -> bool:
    return _env_flag("CAS_CAPTURE_EXTENDED", False, env)


def _to_ist(now_ist: datetime) -> datetime | None:
    try:
        if not isinstance(now_ist, datetime):
            return None
        if now_ist.tzinfo is None:
            return now_ist.replace(tzinfo=IST)
        return now_ist.astimezone(IST)
    except (TypeError, ValueError, OverflowError) as exc:
        logger.debug("[session] invalid timestamp %r: %s", now_ist, exc)
        return None


def _parse_time(value) -> dtime | None:
    if isinstance(value, dtime):
        return value
    if value is None:
        return None
    try:
        parts = str(value).strip().split(":")
        if len(parts) not in (2, 3):
            return None
        hh, mm = int(parts[0]), int(parts[1])
        ss = int(parts[2]) if len(parts) == 3 else 0
        return dtime(hh, mm, ss)
    except (TypeError, ValueError):
        return None


def _parse_date(value) -> date | None:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    if value is None:
        return None
    try:
        return date.fromisoformat(str(value).strip()[:10])
    except (TypeError, ValueError):
        return None


def _load_overrides(overrides_path: Path | None) -> tuple[dict, bool]:
    """Return (days_map, ok). Missing file -> ({}, True). Malformed -> ({}, False)."""
    path = Path(overrides_path) if overrides_path is not None else DEFAULT_OVERRIDES_PATH
    if not path.exists():
        return {}, True
    try:
        import yaml
        raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    except Exception as exc:
        logger.warning("[session] override file unreadable %s: %s", path, exc)
        return {}, False
    if raw is None:
        return {}, True
    if not isinstance(raw, dict):
        return {}, False
    days = raw.get("days")
    if days is None:
        return {}, True
    if not isinstance(days, dict):
        return {}, False
    return days, True


def _unknown(trade_date: str | None, source: str) -> SessionSchedule:
    return SessionSchedule(
        trade_date=trade_date, phase=SessionPhase.UNKNOWN,
        is_trading_day=False, is_expiry_day=False, regime="UNKNOWN",
        cash_cas_end=None, fno_close=None, contract_close=None,
        index_close_publish_after=None,
        expected_chain_snapshots=BASE_EXPECTED_SNAPSHOTS_PER_SYMBOL,
        source=source,
    )


def _calendar_trading_day(day: date) -> bool:
    if day.weekday() >= 5:
        return False
    try:
        from common.market_calendar import is_trading_day
        return bool(is_trading_day(day))
    except Exception as exc:
        logger.debug("[session] calendar lookup failed for %s: %s", day, exc)
        return True


def _phase_for(clock: dtime, *, cas: bool, cash_end: dtime, fno_close: dtime) -> SessionPhase:
    if clock < dtime(9, 15):
        return SessionPhase.PRE_OPEN
    if not cas:
        return SessionPhase.OPEN if clock <= fno_close else SessionPhase.POST_CLOSE
    if clock < CAS_REF_START:
        return SessionPhase.OPEN
    if clock < CAS_REF_END:
        return SessionPhase.CAS_REFERENCE
    if clock < CAS_ENTRY_END:
        return SessionPhase.CAS_ENTRY
    if clock < cash_end:
        return SessionPhase.CAS_MATCH
    if clock < fno_close:
        return SessionPhase.FNO_EXTENDED
    return SessionPhase.POST_CLOSE


def get_schedule(
    now_ist: datetime,
    *,
    symbol: str | None = None,
    expiry=None,
    segment: str = "index_opt",
    overrides_path: Path | None = None,
    trading_day: bool | None = None,
    env: dict | None = None,
) -> SessionSchedule:
    local = _to_ist(now_ist)
    if local is None:
        return _unknown(None, "invalid_timestamp")
    day = local.date()
    day_iso = day.isoformat()

    days, ok = _load_overrides(overrides_path)
    if not ok:
        return _unknown(day_iso, "malformed_overrides")
    override = days.get(day_iso)
    if override is not None and not isinstance(override, dict):
        return _unknown(day_iso, "malformed_override_entry")

    exp_date = None
    if expiry is not None:
        exp_date = _parse_date(expiry)
        if exp_date is None:
            return _unknown(day_iso, "invalid_expiry")

    if trading_day is None:
        if override is not None and ("closed" in override or "trading_day" in override):
            if override.get("closed"):
                trading_day = False
            elif "trading_day" in override and isinstance(override.get("trading_day"), bool):
                trading_day = override["trading_day"]
            else:
                return _unknown(day_iso, "malformed_override_entry")
        else:
            trading_day = _calendar_trading_day(day)

    cas_enabled = cas_session_enabled(env)
    capture_ext = cas_capture_extended(env)
    in_cas_regime = bool(cas_enabled and day >= CAS_EFFECTIVE_DATE)

    if override is not None:
        if "regime" in override and override.get("regime") == "PRE_CAS_2026_12_07":
            in_cas_regime = False
        if override.get("cas") is False:
            in_cas_regime = False
        if override.get("cas") is True and day >= CAS_EFFECTIVE_DATE:
            in_cas_regime = True

    if override is not None and override.get("expiry_day") is True and exp_date is None:
        is_expiry = True
    else:
        is_expiry = bool(exp_date is not None and exp_date == day)

    if not trading_day:
        return SessionSchedule(
            trade_date=day_iso, phase=SessionPhase.CLOSED,
            is_trading_day=False, is_expiry_day=is_expiry,
            regime="CAS_2026_12_07" if in_cas_regime else "PRE_CAS_2026_12_07",
            cash_cas_end=None, fno_close=None, contract_close=None,
            index_close_publish_after=None,
            expected_chain_snapshots=BASE_EXPECTED_SNAPSHOTS_PER_SYMBOL,
            source="override_closed" if (override and override.get("closed")) else "calendar",
        )

    source = "override" if override is not None else ("default_cas" if in_cas_regime else "default_legacy")
    if in_cas_regime:
        cash_end = CAS_DEFAULT_CASH_END
        fno_close = CAS_DEFAULT_FNO_CLOSE
        expiry_close = LEGACY_CLOSE
        publish_after = CAS_EXPIRY_INDEX_PUBLISH_AFTER if is_expiry else CAS_DEFAULT_INDEX_PUBLISH_AFTER
    else:
        cash_end = LEGACY_CLOSE
        fno_close = LEGACY_CLOSE
        expiry_close = LEGACY_CLOSE
        publish_after = CAS_EXPIRY_INDEX_PUBLISH_AFTER if is_expiry else LEGACY_CLOSE

    if override is not None:
        for key, attr_default in (
            ("cash_cas_end", cash_end), ("fno_close", fno_close),
            ("expiry_close", expiry_close), ("index_close_publish_after", publish_after),
        ):
            if key in override and override[key] is not None:
                parsed = _parse_time(override[key])
                if parsed is None:
                    return _unknown(day_iso, "malformed_override_time")
                if key == "cash_cas_end":
                    cash_end = parsed
                elif key == "fno_close":
                    fno_close = parsed
                elif key == "expiry_close":
                    expiry_close = parsed
                else:
                    publish_after = parsed
        if "cas" in override:
            cas_override = override.get("cas")
            if not isinstance(cas_override, bool):
                return _unknown(day_iso, "malformed_override_entry")
            in_cas_regime = bool(cas_override and day >= CAS_EFFECTIVE_DATE)
        if "regime" in override and override.get("regime") not in ("PRE_CAS_2026_12_07", "CAS_2026_12_07"):
            return _unknown(day_iso, "malformed_override_entry")

    if in_cas_regime:
        if not (CAS_REF_START < CAS_REF_END < CAS_ENTRY_END <= cash_end <= fno_close):
            return _unknown(day_iso, "ambiguous_override_times")
    elif fno_close <= dtime(0, 0):
        return _unknown(day_iso, "ambiguous_override_times")

    if exp_date is not None and exp_date < day:
        contract_close = fno_close
    elif exp_date is not None and exp_date == day:
        contract_close = expiry_close
    elif exp_date is not None:
        contract_close = fno_close
    else:
        contract_close = expiry_close if is_expiry else fno_close

    phase = _phase_for(local.time(), cas=in_cas_regime, cash_end=cash_end, fno_close=fno_close)
    regime = "CAS_2026_12_07" if in_cas_regime else "PRE_CAS_2026_12_07"
    expected = BASE_EXPECTED_SNAPSHOTS_PER_SYMBOL
    if in_cas_regime and capture_ext and not (exp_date is not None and exp_date == day):
        expected += CAS_EXTENDED_SNAPSHOTS_PER_SYMBOL
    return SessionSchedule(
        trade_date=day_iso, phase=phase, is_trading_day=True,
        is_expiry_day=is_expiry, regime=regime,
        cash_cas_end=cash_end, fno_close=fno_close,
        contract_close=contract_close,
        index_close_publish_after=publish_after,
        expected_chain_snapshots=expected, source=source,
    )


def phase(now_ist: datetime, *, overrides_path: Path | None = None) -> SessionPhase:
    return get_schedule(now_ist, overrides_path=overrides_path).phase
