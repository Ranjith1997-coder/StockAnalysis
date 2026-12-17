"""
Paper Trading — Signal Router

Two independent signal sources feed a shared entry/exit pipeline:
  1. Composite setups (RANGE_BOUND_SETUP, SKEW_FADE_SETUP, GAMMA_TRAP) parsed
     directly from analysis:results.
  2. Cross-layer confluence, already detected upstream by the standalone
     signal-intelligence service — this module does NOT run its own
     SignalCorrelator, it just deserializes intelligence:confluence messages.

See docs/PAPER_TRADING_DESIGN.md sections 2 and 6 for the full spec.
"""
from __future__ import annotations

import json
import time
from dataclasses import dataclass, field
from typing import Optional

from common.constants import LIVE_OPTIONS_INDICES
from lib.logging_util import get_logger
logger = get_logger("paper-trading")
from lib.intelligence.correlator import Confluence
from lib.intelligence.signal import Direction
from services.paper_trading.models import POSITIONS_OPEN_KEY, PaperAccount, PaperPosition, cooldown_key

# Local copy of the pinn:zscore cache TTL — importing
# services.volatility_engine.signal_emitter here would pull torch into the
# paper-trading process (excluded from requirements.txt, and the systemd
# unit's MemoryMax=200M cannot fit a torch import).  Keep the value in sync
# with ZSCORE_CACHE_TTL_SECONDS in signal_emitter.py (design doc 8.7).
PINN_ZSCORE_CACHE_TTL_SECONDS = 30

MAX_POSITIONS = 8
MAX_PORTFOLIO_MARGIN_PCT = 0.40
DAILY_LOSS_LIMIT_PCT = -0.03
MAX_CORRELATED_NAKED = 2
NAKED_STRATEGIES = {"STRANGLE", "NAKED_CE", "NAKED_PE"}


@dataclass
class EntrySignal:
    strategy: str            # "IRON_CONDOR" | "STRANGLE" | "CREDIT_SPREAD" | "NAKED_CE" | "NAKED_PE"
    symbol: str
    direction: str = "NEUTRAL"
    # RANGE_BOUND_SETUP fields
    put_wall_strike: Optional[float] = None
    call_wall_strike: Optional[float] = None
    iv_percentile: Optional[float] = None
    # SKEW_FADE_SETUP fields
    sr_level: Optional[float] = None
    # CONFLUENCE fields
    score: Optional[float] = None
    level: Optional[str] = None      # "HIGH" | "MODERATE"
    # PINN signals carry the expiry they were evaluated on
    expiry: Optional[str] = None
    # Common
    signal_source: str = ""
    signal_context: dict = field(default_factory=dict)
    mode: str = "intraday"    # "intraday" | "positional" -- which analysis cycle produced this


@dataclass
class ExitSignal:
    symbol: str
    reason: str                       # "GAMMA_TRAP" | "MANUAL"
    position_id: Optional[str] = None  # None = all positions on symbol
    direction: Optional[str] = None    # GAMMA_TRAP move direction ("BULLISH"/"BEARISH"), if known


# ── Source 1: composite setups from analysis:results ───────────────────────

def parse_analysis_result(fields: dict) -> tuple[list[EntrySignal], list[ExitSignal]]:
    """Parse one analysis:results stream message into entry/exit signals.

    Fast path: skip JSON parsing entirely if this cycle has neither a trend
    nor a composite-setup override -- composite setups always set
    PRIORITY_OVERRIDE (a top-level key) even though their own weight is 0.
    """
    entries: list[EntrySignal] = []
    exits: list[ExitSignal] = []

    # Paper trades indices only. Stocks produce ~16k results/day; without this
    # every one became a stale_options_agg rejection (2026-12-03).
    symbol = fields.get("symbol", "")
    if symbol not in LIVE_OPTIONS_INDICES:
        return entries, exits

    trend_found = fields.get("trend_found", "false").lower() == "true"
    if not trend_found and not fields.get("PRIORITY_OVERRIDE"):
        return entries, exits

    try:
        analysis_json = json.loads(fields.get("analysis_json", "{}"))
    except (json.JSONDecodeError, TypeError):
        logger.warning("[signal_router] Malformed analysis_json for %s", fields.get("symbol"))
        return entries, exits

    # worker.py now echoes the job's mode back onto every analysis:results
    # message (services/analysis_engine/worker.py:_result_dict) -- this is
    # the only reliable way to know whether a composite setup came from an
    # intraday cycle (09:15-15:30) or the 8pm positional run, since both
    # dispatch through the same analysis-engine and stream.
    mode = fields.get("mode", "intraday")
    neutral = analysis_json.get("NEUTRAL", {})

    if "GAMMA_TRAP" in neutral or neutral.get("GAMMA_TRAP_ACTIVE"):
        trap = neutral.get("GAMMA_TRAP")
        if isinstance(trap, list):
            trap = trap[-1] if trap else None
        direction = trap.get("direction") if isinstance(trap, dict) else None
        if direction not in ("BULLISH", "BEARISH"):
            direction = None
        exits.append(ExitSignal(symbol=symbol, reason="GAMMA_TRAP", direction=direction))

    if "RANGE_BOUND_SETUP" in neutral:
        setup = neutral["RANGE_BOUND_SETUP"]
        # set_analysis() wraps duplicate entries into a list on consecutive
        # cycles.  Take the most recent (last) entry — it has the freshest
        # wall strikes and IV percentile.
        if isinstance(setup, list):
            setup = setup[-1]
        put_wall = setup.get("put_wall_strike") if isinstance(setup, dict) else None
        call_wall = setup.get("call_wall_strike") if isinstance(setup, dict) else None
        if put_wall is None or call_wall is None:
            # e.g. STRANGLE emitted with one wall missing -- float(None) used to raise here
            logger.debug(f"[RANGE_BOUND_SETUP] {symbol} | SOURCE put_wall={put_wall} "
                         f"call_wall={call_wall} — wall missing, skipping entry")
        else:
            try:
                entries.append(EntrySignal(
                    strategy=setup["setup_type"],   # "IRON_CONDOR" | "STRANGLE"
                    symbol=symbol,
                    put_wall_strike=float(put_wall),
                    call_wall_strike=float(call_wall),
                    iv_percentile=float(setup.get("iv_percentile", 0) or 0),
                    signal_source="RANGE_BOUND_SETUP",
                    mode=mode,
                    signal_context={"criteria": {
                        "conditions_met": setup.get("conditions_met"),
                        "conditions_total": 6,
                        "conditions_detail": setup.get("conditions_detail", []),
                        "triggers": setup.get("triggers", {}),
                        "setup_type": setup.get("setup_type"),
                        "iv_percentile": setup.get("iv_percentile"),
                    }},
                ))
            except (KeyError, TypeError, ValueError) as e:
                logger.warning("[signal_router] Malformed RANGE_BOUND_SETUP for %s: %s", symbol, e)

    if "SKEW_FADE_SETUP" in neutral:
        setup = neutral["SKEW_FADE_SETUP"]
        if isinstance(setup, list):
            setup = setup[-1]
        try:
            entries.append(EntrySignal(
                strategy="CREDIT_SPREAD",
                symbol=symbol,
                direction=setup["fade_direction"],
                sr_level=float(setup["sr_level"]),
                signal_source="SKEW_FADE_SETUP",
                mode=mode,
                signal_context={"criteria": {
                    "fade_direction": setup.get("fade_direction"),
                    "sr_level": setup.get("sr_level"),
                    "conditions_detail": setup.get("conditions_detail", []),
                    "triggers": setup.get("triggers", {}),
                }},
            ))
        except (KeyError, TypeError, ValueError) as e:
            logger.warning(f"[signal_router] Malformed SKEW_FADE_SETUP for {symbol}: {e}")

    return entries, exits


# ── Source 2: already-detected confluence from intelligence:confluence ─────

def parse_confluence_message(fields: dict,
                              indices: tuple[str, ...] = tuple(LIVE_OPTIONS_INDICES)) -> Optional[EntrySignal]:
    """Deserialize an intelligence:confluence message into an EntrySignal.

    No local SignalCorrelator here -- confluence detection already happened
    in the standalone signal-intelligence service; this just reuses the
    shared wire-format helper to reconstruct the Confluence object.
    """
    confluence = Confluence.from_stream_fields(fields)
    if confluence.symbol not in indices:
        return None
    if confluence.has_contradiction:
        logger.debug(f"[CONFLUENCE] {confluence.symbol} | SOURCE has_contradiction=True — skipping")
        return None
    if confluence.direction not in (Direction.BULLISH, Direction.BEARISH):
        logger.debug(f"[CONFLUENCE] {confluence.symbol} | SOURCE direction={confluence.direction.name} "
                     f"— not directional, skipping")
        return None

    # Always defined risk: MODERATE -> near-ATM spread, HIGH -> further-OTM
    # spread with a wider wing (strategy_builder.select_strikes).  No naked shorts.
    return EntrySignal(
        strategy="CREDIT_SPREAD",
        symbol=confluence.symbol,
        direction=confluence.direction.name,
        score=confluence.score,
        level=confluence.level,
        signal_source="CONFLUENCE",
    )


# ── Source 3: PINN mispricing signals from pinn:signals ─────────────────────

def parse_pinn_signal(fields: dict) -> Optional[EntrySignal]:
    """Parse a pinn:signals stream message (services/volatility_engine/
    signal_emitter.py's emit_signal()) into an EntrySignal.

    Unlike parse_analysis_result(), no strategy/signal_source inference is
    needed here -- the emitter already sets `strategy` ("CREDIT_SPREAD" for
    SKEW_FADE_SETUP, "IRON_CONDOR" for RANGE_BOUND_SETUP, per
    services/volatility_engine/comparator.py) and `signal_source`
    ("PINN_MISPRICING") correctly on the wire; this just trusts them rather
    than re-deriving from signal_type, so there's one source of truth for
    that mapping instead of two.

    PINN signals are always intraday -- the inference service
    (services/volatility_engine/main.py) only runs its comparison loop
    during market hours.
    """
    signal_type = fields.get("signal_type", "")
    symbol = fields.get("symbol", "")
    if not symbol or symbol not in LIVE_OPTIONS_INDICES:
        return None

    strategy = fields.get("strategy", "")
    direction = fields.get("direction", "NEUTRAL")
    expiry = fields.get("expiry") or None

    try:
        score = float(fields.get("z_score", 0) or 0)

        if signal_type == "SKEW_FADE_SETUP":
            sr_level = fields.get("sr_level")
            if sr_level is None:
                return None
            return EntrySignal(
                strategy=strategy,
                symbol=symbol,
                direction=direction,
                sr_level=float(sr_level),
                signal_source="PINN_MISPRICING",
                score=score,
                mode="intraday",
                expiry=expiry,
                signal_context={
                    "fair_iv": float(fields.get("fair_iv", 0) or 0),
                    "live_iv": float(fields.get("live_iv", 0) or 0),
                    "overpriced_type": fields.get("overpriced_type", ""),
                },
            )

        if signal_type == "RANGE_BOUND_SETUP":
            put_wall = fields.get("put_wall_strike")
            call_wall = fields.get("call_wall_strike")
            if put_wall is None or call_wall is None:
                return None
            return EntrySignal(
                strategy=strategy,
                symbol=symbol,
                direction=direction,
                put_wall_strike=float(put_wall),
                call_wall_strike=float(call_wall),
                signal_source="PINN_MISPRICING",
                score=score,
                mode="intraday",
                expiry=expiry,
                signal_context={
                    "fair_iv_ce": float(fields.get("fair_iv_ce", 0) or 0),
                    "fair_iv_pe": float(fields.get("fair_iv_pe", 0) or 0),
                },
            )
    except (TypeError, ValueError) as e:
        logger.warning("[signal_router] Malformed pinn signal for %s: %s", symbol, e)
        return None

    return None


# ── PINN confirmation (design doc section 9.3) ──────────────────────────────

def get_pinn_confirmation(redis, signal: EntrySignal) -> Optional[float]:
    """Read pinn:zscore:{symbol} (written by
    services/volatility_engine/signal_emitter.write_fair_iv_to_redis) and
    return the PINN-side z-score for this signal's specific strike(s).

    Returns None -- fail open, i.e. don't block the trade -- if PINN isn't
    running, has no cached data for this symbol, or the cache is stale.
    Absence of PINN confirmation is not itself a rejection reason; it only
    matters when a z-score IS available (see _handle_entry_signal()).

    Key format must match write_fair_iv_to_redis's `f"{strike}_{option_type}"`
    exactly -- relies on both sides formatting the same strike value (a
    round number for NIFTY/BANKNIFTY, e.g. 24000.0) identically via Python's
    default float-to-str conversion.
    """
    raw = redis.hgetall(f"pinn:zscore:{signal.symbol}")
    if not raw:
        return None

    try:
        last_updated = float(raw.get("last_updated", 0))
    except (TypeError, ValueError):
        return None
    if time.time() - last_updated > PINN_ZSCORE_CACHE_TTL_SECONDS:
        return None

    if signal.strategy == "CREDIT_SPREAD" and signal.sr_level is not None:
        # SKEW_FADE-style: check the z-score on the side being sold --
        # BULLISH fades by selling puts (PE), BEARISH by selling calls (CE).
        option_type = "PE" if signal.direction == "BULLISH" else "CE"
        z = raw.get(f"zscore_{signal.sr_level}_{option_type}")
        if z is None:
            return None
        try:
            return float(z)
        except (TypeError, ValueError):
            return None

    if signal.strategy in ("IRON_CONDOR", "STRANGLE"):
        # RANGE_BOUND-style: both wings are being sold -- confirmation cares
        # about whichever traded short strike PINN thinks is MOST overpriced
        # (max z).  If neither short strike is cached, fall back to the max
        # over the whole chain.  Non-positive z (everything underpriced or
        # fair) is returned as-is so the caller suppresses the trade.
        def _z(key):
            try:
                return float(raw[key]) if key in raw else None
            except (TypeError, ValueError):
                return None

        traded = []
        if signal.put_wall_strike is not None:
            traded.append(_z(f"zscore_{signal.put_wall_strike}_PE"))
        if signal.call_wall_strike is not None:
            traded.append(_z(f"zscore_{signal.call_wall_strike}_CE"))
        z_scores = [z for z in traded if z is not None]
        if not z_scores:
            z_scores = [z for z in (_z(k) for k in raw if k.startswith("zscore_")) if z is not None]
        return max(z_scores) if z_scores else None

    return None


# ── Entry filters (docs/PAPER_TRADING_DESIGN.md section 6.2) ───────────────
# Account/position-level filters only. Strike-availability and greeks checks
# happen later in strategy_builder, once strikes are actually selected.

def has_cooldown_lock(redis, symbol: str, strategy: str) -> bool:
    return redis.get(cooldown_key(symbol, strategy)) is not None


def has_duplicate_position(open_positions: list[PaperPosition], symbol: str, strategy: str) -> bool:
    return any(p.symbol == symbol and p.strategy == strategy for p in open_positions)


def portfolio_margin_exceeded(account: PaperAccount, max_pct: float = MAX_PORTFOLIO_MARGIN_PCT,
                               new_margin: float = 0.0) -> bool:
    """Pre-check (new_margin=0): cap already reached.  Post-build check:
    existing margin + the new position's margin must fit under the cap."""
    cap = max_pct * account.capital
    if new_margin > 0:
        return account.margin_used + new_margin > cap
    return account.margin_used >= cap


def daily_loss_limit_hit(account: PaperAccount, limit_pct: float = DAILY_LOSS_LIMIT_PCT) -> bool:
    return account.daily_realized_pnl <= limit_pct * account.capital


def correlated_naked_cap_hit(open_positions: list[PaperPosition], direction: str,
                              max_count: int = MAX_CORRELATED_NAKED) -> bool:
    naked_same_direction = [
        p for p in open_positions
        if p.strategy in NAKED_STRATEGIES and p.direction == direction
    ]
    return len(naked_same_direction) >= max_count


def check_entry_filters(signal: EntrySignal, redis, account: PaperAccount,
                         open_positions: list[PaperPosition],
                         max_positions: int = MAX_POSITIONS,
                         trace=None) -> tuple[bool, str]:
    """Run all entry filters in order. Returns (passed, reason_if_rejected)."""
    open_count = redis.hlen(POSITIONS_OPEN_KEY)
    if has_cooldown_lock(redis, signal.symbol, signal.strategy):
        if trace is not None:
            trace.fail("filters", "cooldown", "cooldown_active",
                       label="Cooldown", observed="active", threshold="none",
                       summary=f"Cooldown active for {signal.symbol} {signal.strategy}")
        return False, "cooldown_active"
    if trace is not None:
        trace.check("filters", "cooldown", "pass", label="Cooldown", observed="none")

    if open_count >= max_positions:
        if trace is not None:
            trace.fail("filters", "max_positions", "max_positions_reached",
                       label="Max positions", observed=open_count, threshold=max_positions,
                       summary=f"Open positions {open_count} at max {max_positions}")
        return False, "max_positions_reached"
    if trace is not None:
        trace.check("filters", "max_positions", "pass", label="Max positions",
                    observed=open_count, threshold=max_positions)

    if has_duplicate_position(open_positions, signal.symbol, signal.strategy):
        dup = next((p.position_id for p in open_positions
                    if p.symbol == signal.symbol and p.strategy == signal.strategy), "")
        if trace is not None:
            trace.fail("filters", "duplicate", "duplicate_position",
                       label="Duplicate position", observed=dup or "existing",
                       threshold="none",
                       summary=f"Already holding {signal.symbol} {signal.strategy} ({dup})")
        return False, "duplicate_position"
    if trace is not None:
        trace.check("filters", "duplicate", "pass", label="Duplicate position", observed="none")

    if portfolio_margin_exceeded(account):
        cap = MAX_PORTFOLIO_MARGIN_PCT * account.capital
        if trace is not None:
            trace.fail("filters", "margin", "portfolio_margin_exceeded",
                       label="Portfolio margin", observed=round(account.margin_used, 2),
                       threshold=round(cap, 2),
                       summary=f"Margin used ₹{account.margin_used:,.0f} ≥ cap ₹{cap:,.0f}")
        return False, "portfolio_margin_exceeded"
    if trace is not None:
        cap = MAX_PORTFOLIO_MARGIN_PCT * account.capital
        trace.check("filters", "margin", "pass", label="Portfolio margin",
                    observed=round(account.margin_used, 2), threshold=round(cap, 2))

    if daily_loss_limit_hit(account):
        limit = DAILY_LOSS_LIMIT_PCT * account.capital
        if trace is not None:
            trace.fail("filters", "daily_loss", "daily_loss_limit_hit",
                       label="Daily loss", observed=round(account.daily_realized_pnl, 2),
                       threshold=round(limit, 2),
                       summary=f"Day P&L ₹{account.daily_realized_pnl:,.0f} ≤ limit ₹{limit:,.0f}")
        return False, "daily_loss_limit_hit"
    if trace is not None:
        limit = DAILY_LOSS_LIMIT_PCT * account.capital
        trace.check("filters", "daily_loss", "pass", label="Daily loss",
                    observed=round(account.daily_realized_pnl, 2), threshold=round(limit, 2))

    if signal.strategy in NAKED_STRATEGIES and correlated_naked_cap_hit(open_positions, signal.direction):
        if trace is not None:
            trace.fail("filters", "naked_cap", "correlated_naked_cap_hit",
                       label="Correlated naked cap", observed=signal.direction,
                       threshold=MAX_CORRELATED_NAKED,
                       summary=f"Naked shorts in {signal.direction} at cap {MAX_CORRELATED_NAKED}")
        return False, "correlated_naked_cap_hit"
    if trace is not None:
        if signal.strategy in NAKED_STRATEGIES:
            trace.check("filters", "naked_cap", "pass", label="Correlated naked cap",
                        observed=signal.direction, threshold=MAX_CORRELATED_NAKED)
        else:
            trace.skip("filters", "naked_cap", label="Correlated naked cap",
                       note="defined-risk strategy")
    return True, ""
