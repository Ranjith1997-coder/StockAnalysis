"""
Paper Trading — Strategy Builder

Turns an EntrySignal (already past entry_router's account/position-level
filters) into a PaperPosition: expiry selection, strike selection, premium
lookup + slippage, SPAN margin, position sizing, and cost accounting.
See docs/PAPER_TRADING_DESIGN.md section 7 for the full spec.
"""
from __future__ import annotations

import json
import os
import time
import uuid
from dataclasses import dataclass, replace
from datetime import date, datetime, time as dtime
from typing import Optional

from lib.logging_util import get_logger
logger = get_logger("paper-trading")
from services.paper_trading.models import (
    DEFAULT_BROKERAGE_PER_ORDER,
    DEFAULT_EXCHANGE_CHARGES_PCT,
    DEFAULT_STAMP_DUTY_PCT,
    DEFAULT_STT_PCT,
    OptionLeg,
    PaperAccount,
    PaperPosition,
    apply_slippage,
    compute_strike_gap,
    compute_transaction_costs,
    exchange_charges_pct_for,
    select_expiry,
)
from services.paper_trading.signal_router import MAX_PORTFOLIO_MARGIN_PCT, EntrySignal
from services.paper_trading.span_calculator import SpanCalculator, SpanLegRequest

# Risk percentages by strategy — verified against real Zerodha SPAN margin
# (docs/PAPER_TRADING_DESIGN.md section 7.5). Naked/strangle strategies get no
# SPAN spread-margin offset, so they carry ~4-5x the margin of defined-risk
# spreads at the same risk_pct -- these values are the minimum needed for 1
# lot at those verified margin levels, not arbitrary round numbers.
RISK_PCT = {
    "IRON_CONDOR": 0.08,
    "STRANGLE": 0.18,
    "CREDIT_SPREAD": 0.05,
    "NAKED_CE": 0.16,
    "NAKED_PE": 0.16,
}

# HIGH-level CONFLUENCE credit spreads: short leg 2 strikes OTM (3 above this
# score), protective wing HIGH_CONFLUENCE_WING_STRIKES further out.  These
# replaced the old naked 1-strike-from-ATM NAKED_CE/NAKED_PE entries.
HIGH_SCORE_OTM_THRESHOLD = 15
HIGH_CONFLUENCE_WING_STRIKES = 2

# No new entries on the position's own expiry day after this time.
EXPIRY_DAY_ENTRY_CUTOFF = dtime(14, 0)


@dataclass
class PlannedLeg:
    strike: float
    option_type: str    # "CE" | "PE"
    side: str             # "SELL" | "BUY"


@dataclass
class FilledLeg:
    strike: float
    option_type: str
    side: str
    fill_price: float    # post-slippage


def compute_max_loss_per_lot(legs, lot_size: int) -> Optional[float]:
    """Worst-case loss per lot at fill prices; None when a short side is unhedged."""
    credit = sum((leg.fill_price if leg.side == "SELL" else -leg.fill_price) for leg in legs)
    shorts = {leg.option_type: leg.strike for leg in legs if leg.side == "SELL"}
    if not shorts:
        return None
    width = 0.0
    for opt_type, short_k in shorts.items():
        longs = [leg.strike for leg in legs if leg.side == "BUY" and leg.option_type == opt_type]
        if not longs:
            return None
        far = min(longs) if opt_type == "PE" else max(longs)
        side_width = (short_k - far) if opt_type == "PE" else (far - short_k)
        if side_width <= 0:
            return None
        width = max(width, side_width)
    return (width - credit) * lot_size


def compute_lots_by_risk(capital: float, max_loss_per_lot: float,
                         risk_unit_pct: float, over_max: float = 1.25):
    """Size by worst-case loss: lots = floor(R / max loss per lot).

    Returns (lots, risk_unit, flag). A single lot above R is allowed up to
    over_max x R flagged 'over_risk_unit'; beyond that 0 lots / risk_unit_exceeded.
    """
    risk_unit = risk_unit_pct * capital
    if max_loss_per_lot <= 0:
        return 0, risk_unit, "credit_exceeds_width"
    lots = int(risk_unit // max_loss_per_lot)
    if lots == 0:
        if max_loss_per_lot <= over_max * risk_unit:
            return 1, risk_unit, "over_risk_unit"
        return 0, risk_unit, "risk_unit_exceeded"
    return lots, risk_unit, ""


# ── Position sizing (docs/PAPER_TRADING_DESIGN.md section 7.5) ─────────────

def compute_lots(capital: float, margin_per_lot: float, risk_pct: float) -> int:
    if margin_per_lot <= 0:
        return 0
    risk_amount = capital * risk_pct
    return max(int(risk_amount / margin_per_lot), 0)


# ── Strike selection (docs/PAPER_TRADING_DESIGN.md section 7.2) ────────────

def select_strikes(signal: EntrySignal, strike_gap: float,
                    atm_strike: Optional[float] = None) -> list[PlannedLeg]:
    """Select strikes for a signal's strategy. Returns [] if required inputs are missing."""
    strategy = signal.strategy

    if strategy in ("IRON_CONDOR", "STRANGLE"):
        if signal.put_wall_strike is None or signal.call_wall_strike is None:
            return []
        if atm_strike is not None:
            if signal.put_wall_strike >= atm_strike or signal.call_wall_strike <= atm_strike:
                logger.warning(
                    "[strategy_builder] %s rejected: condor walls %s/%s are not "
                    "around ATM %s", signal.symbol, signal.put_wall_strike,
                    signal.call_wall_strike, atm_strike,
                )
                return []
        legs = [
            PlannedLeg(signal.put_wall_strike, "PE", "SELL"),
            PlannedLeg(signal.call_wall_strike, "CE", "SELL"),
        ]
        if strategy == "IRON_CONDOR":
            legs.append(PlannedLeg(signal.put_wall_strike - 2 * strike_gap, "PE", "BUY"))
            legs.append(PlannedLeg(signal.call_wall_strike + 2 * strike_gap, "CE", "BUY"))
        return legs

    if strategy == "CREDIT_SPREAD":
        if signal.sr_level is not None:
            # Selling a put below spot / a call above spot is the whole point of
            # a credit spread. A PINN fair-value strike can be deep ITM, which
            # sold intrinsic for a fraction of what expiry would cost.
            if (atm_strike is not None
                    and signal.direction == "BULLISH" and signal.sr_level >= atm_strike):
                logger.warning(
                    "[strategy_builder] %s rejected: BULLISH credit spread at "
                    "%s is not below ATM %s", signal.symbol, signal.sr_level, atm_strike)
                return []
            if (atm_strike is not None
                    and signal.direction == "BEARISH" and signal.sr_level <= atm_strike):
                logger.warning(
                    "[strategy_builder] %s rejected: BEARISH credit spread at "
                    "%s is not above ATM %s", signal.symbol, signal.sr_level, atm_strike)
                return []
            # Any signal with sr_level set (SKEW_FADE_SETUP or PINN_MISPRICING)
            # uses the specific strike as the short leg.
            if signal.direction == "BULLISH":
                return [
                    PlannedLeg(signal.sr_level, "PE", "SELL"),
                    PlannedLeg(signal.sr_level - 2 * strike_gap, "PE", "BUY"),
                ]
            return [
                PlannedLeg(signal.sr_level, "CE", "SELL"),
                PlannedLeg(signal.sr_level + 2 * strike_gap, "CE", "BUY"),
            ]
        # CONFLUENCE-sourced CREDIT_SPREAD (MODERATE, 2-layer): not explicitly
        # specified in section 7.2 (which only documents SKEW_FADE_SETUP's
        # sr_level for this strategy) -- inferred rule, built the same way as
        # the naked-directional case below but with one protective long leg,
        # since a MODERATE confluence is meant to be defined-risk, not naked.
        # HIGH confluence: further OTM short + wider wing (defined risk).
        if atm_strike is None or signal.direction not in ("BULLISH", "BEARISH"):
            return []
        if signal.level == "HIGH":
            otm = 3 if (signal.score or 0) > HIGH_SCORE_OTM_THRESHOLD else 2
            wing = HIGH_CONFLUENCE_WING_STRIKES
        else:
            otm, wing = 1, 1
        if signal.direction == "BEARISH":
            short_strike = atm_strike + otm * strike_gap
            return [
                PlannedLeg(short_strike, "CE", "SELL"),
                PlannedLeg(short_strike + wing * strike_gap, "CE", "BUY"),
            ]
        short_strike = atm_strike - otm * strike_gap
        return [
            PlannedLeg(short_strike, "PE", "SELL"),
            PlannedLeg(short_strike - wing * strike_gap, "PE", "BUY"),
        ]

    # NAKED_CE / NAKED_PE are no longer opened (unbounded risk 1 strike from
    # ATM); CONFLUENCE now routes to defined-risk CREDIT_SPREAD instead.
    return []


# ── Premium / greeks lookup (docs/PAPER_TRADING_DESIGN.md section 7.4) ─────

def get_ltp(tick: dict) -> Optional[float]:
    ltp = float(tick.get("ltp", 0) or 0)
    return ltp if ltp > 0 else None


def get_fill_price(tick: dict, side: str) -> Optional[float]:
    """Executable price: sell at bid, buy at ask.

    Using last-traded prices for both legs manufactures phantom credits when
    the two legs last traded minutes apart (2026-11-30: a 200-point spread was
    "sold" for 754 because both deep-ITM legs carried stale LTPs).
    """
    key = "bid" if side == "SELL" else "ask"
    try:
        quote = float(tick.get(key, 0) or 0)
    except (TypeError, ValueError):
        quote = 0.0
    if quote > 0:
        return quote
    ltp = get_ltp(tick)
    if ltp is None:
        return None
    return apply_slippage(ltp, side)


def has_valid_greeks(tick: dict) -> bool:
    iv = float(tick.get("iv", 0) or 0)
    return iv > 0


# ── Cost / credit accounting (docs/PAPER_TRADING_DESIGN.md section 5.3) ────

def compute_entry_costs(legs: list[FilledLeg], qty: int,
                         brokerage_per_order: float = DEFAULT_BROKERAGE_PER_ORDER,
                         stt_pct: float = DEFAULT_STT_PCT,
                         exchange_charges_pct: float = DEFAULT_EXCHANGE_CHARGES_PCT,
                         stamp_duty_pct: float = DEFAULT_STAMP_DUTY_PCT) -> float:
    """Entry orders: STT on legs sold, stamp duty on legs bought, plus
    exchange/SEBI/GST on all (models.compute_transaction_costs)."""
    return compute_transaction_costs(
        [(leg.fill_price, leg.side) for leg in legs], qty,
        brokerage_per_order=brokerage_per_order, stt_pct=stt_pct,
        exchange_charges_pct=exchange_charges_pct, stamp_duty_pct=stamp_duty_pct,
    )


def compute_entry_credit(legs: list[FilledLeg], qty: int, entry_costs: float) -> float:
    """Net premium received: (sell fills - buy fills) x qty, minus entry-side costs."""
    gross_per_unit = (
        sum(leg.fill_price for leg in legs if leg.side == "SELL")
        - sum(leg.fill_price for leg in legs if leg.side == "BUY")
    )
    return gross_per_unit * qty - entry_costs


# ── Redis-facing wrappers around the pure helpers in models.py ─────────────

def fetch_expiry(symbol: str, mode: str, redis, today: Optional[date] = None) -> str:
    raw = redis.hget(f"data:sensibull:{symbol}", "current_json")
    if not raw:
        return ""
    try:
        data = json.loads(raw)
        keys = list(data.get("per_expiry_map", {}).keys())
    except (json.JSONDecodeError, TypeError):
        return ""
    return select_expiry(keys, mode, today or date.today())


def resolve_expiry(signal: EntrySignal, mode: str, redis, today: date) -> str:
    """Use the signal's own expiry (PINN signals carry one) when it is a valid
    ISO date not in the past; otherwise select from the sensibull chain."""
    if signal.expiry:
        try:
            if date.fromisoformat(signal.expiry) >= today:
                return signal.expiry
        except ValueError:
            pass
        logger.debug(f"[strategy_builder] {signal.symbol} | SOURCE expiry={signal.expiry} invalid/past — "
                     f"falling back to chain selection")
    return fetch_expiry(signal.symbol, mode, redis, today=today)


def fetch_strike_gap(symbol: str, redis, expiry: str | None = None) -> float:
    from services.common.redis_keys import load_options_live
    raw = load_options_live(redis, symbol, expiry)
    return compute_strike_gap(list(raw.keys()) if raw else [])


def fetch_atm_strike(symbol: str, redis) -> Optional[float]:
    raw = redis.hget(f"data:options_agg:{symbol}", "atm_strike")
    if not raw:
        return None
    try:
        return float(raw)
    except (TypeError, ValueError):
        return None


def fetch_spot(symbol: str, redis) -> Optional[float]:
    """Index spot from the live tick, for decision attribution (not pricing)."""
    raw = redis.hget(f"data:tick:{symbol}", "last_price")
    if not raw:
        return None
    try:
        spot = float(raw)
    except (TypeError, ValueError):
        return None
    return spot if spot > 0 else None


def fetch_tick(symbol: str, strike: float, option_type: str, redis,
               expiry: str | None = None) -> Optional[dict]:
    from services.common.redis_keys import load_options_live
    raw = load_options_live(redis, symbol, expiry).get(
        f"{float(strike)}_{option_type}"
    )
    if not raw:
        return None
    try:
        return json.loads(raw)
    except (json.JSONDecodeError, TypeError):
        return None


# ── Full entry flow (docs/PAPER_TRADING_DESIGN.md section 7.6) ─────────────

def _min_pop_from_env() -> float:
    """PAPER_MIN_POP gate (0 = disabled, the shipped default)."""
    import os
    try:
        return max(0.0, float(os.getenv("PAPER_MIN_POP", "0") or 0))
    except ValueError:
        return 0.0


def entry_feed_health(redis, now_ts: float) -> tuple[bool, str]:
    """Options-feed liveness from market-data's watchdog telemetry.

    Absent telemetry (replay / unit tests without the registry) is treated as
    healthy; present telemetry must say state=normal with a fresh WS2 tick.
    A per-leg tick age cannot tell an unchanged resting book from a dead feed.
    """
    from lib.fno.quotes import socket_feed_healthy

    state = redis.hget("service:registry:market-data", "ws_watchdog_state")
    last_tick = redis.hget("service:registry:market-data", "ws2_last_tick")
    if state is None and last_tick is None:
        return True, "telemetry unavailable"
    return socket_feed_healthy(state, last_tick, now_ts)


def build_position(signal: EntrySignal, redis, span_calculator: SpanCalculator,
                    account: PaperAccount, mode: str = "intraday",
                    risk_scale: float = 1.0, now: Optional[datetime] = None,
                    min_pop: Optional[float] = None,
                    rejection_reason: Optional[list[str]] = None,
                    details: Optional[dict] = None,
                    trace=None) -> Optional[PaperPosition]:
    """Run the full strike-selection -> SPAN -> sizing pipeline for one signal.

    Returns None (with a logged reason) if the signal can't produce a valid,
    fundable position -- this function assumes entry_router's account-level
    filters already passed. ``rejection_reason`` (a one-element list) receives a
    machine-readable code so callers can attribute every blocked signal.
    """
    reject_stage = {
        "no_expiry": "structure", "no_chain_expiry": "structure",
        "no_live_chain_for_expiry": "structure", "expiry_cutoff": "structure",
        "pop_gate_no_dte": "structure", "no_strikes": "structure",
        "no_lot_size": "structure", "span_unavailable": "structure",
        "illiquid_strike": "quotes", "no_quote": "quotes", "stale_quote": "quotes",
        "quote_feed_stale": "quotes", "wide_spread": "quotes",
        "no_price": "quotes", "no_greeks": "quotes",
        "unhedged_structure": "sizing", "credit_exceeds_width": "sizing",
        "risk_unit_exceeded": "sizing", "insufficient_capital": "sizing",
        "insufficient_depth": "sizing",
    }

    def _reject(code: str, **ctx):
        if rejection_reason is not None:
            rejection_reason.append(code)
        if trace is not None:
            stage = reject_stage.get(code, "structure")
            trace.fail(stage, code, code, **ctx)
        return None

    symbol = signal.symbol
    now = now or datetime.now()

    expiry = resolve_expiry(signal, mode, redis, now.date())
    if not expiry:
        logger.warning(f"[strategy_builder] No expiry available for {symbol}")
        return _reject("no_expiry", label="Expiry",
                       summary=f"No expiry resolved for {symbol} ({mode})")

    from services.common.redis_keys import chain_expiry as read_chain_expiry
    live_expiry = read_chain_expiry(redis, symbol)
    if not live_expiry:
        logger.warning(f"[strategy_builder] {symbol}: no expiry on options_agg")
        return _reject("no_chain_expiry", label="Chain expiry",
                       summary=f"Live options_agg has no expiry for {symbol}")
    if live_expiry[:10] != expiry[:10]:
        logger.info(f"[strategy_builder] {symbol} | SOURCE expiry={expiry} but live "
                    f"chain is {live_expiry} — refusing to price from another contract")
        return _reject("no_live_chain_for_expiry", label="Expiry vs live chain",
                       observed={"signal_expiry": expiry, "chain_expiry": live_expiry},
                       summary=f"Signal expiry {expiry} ≠ live chain {live_expiry}")

    if expiry == now.date().isoformat() and now.time() >= EXPIRY_DAY_ENTRY_CUTOFF:
        logger.debug(f"[strategy_builder] {symbol} | SOURCE expiry={expiry} — expiry day after "
                     f"{EXPIRY_DAY_ENTRY_CUTOFF:%H:%M}, no new entries")
        return _reject("expiry_cutoff", label="Expiry-day cutoff",
                       observed=now.strftime("%H:%M"),
                       threshold=EXPIRY_DAY_ENTRY_CUTOFF.strftime("%H:%M"),
                       summary=f"Expiry-day cutoff {EXPIRY_DAY_ENTRY_CUTOFF:%H:%M} passed (now {now:%H:%M})")

    strike_gap = fetch_strike_gap(symbol, redis, expiry)
    atm_strike = fetch_atm_strike(symbol, redis)
    spot_value = fetch_spot(symbol, redis) or atm_strike or 0.0
    if details is not None:
        details["spot"] = spot_value
        details["chain_expiry"] = live_expiry
        details["expiry"] = expiry

    gate_pop = _min_pop_from_env() if min_pop is None else max(0.0, min_pop)
    if trace is not None:
        trace.check("structure", "expiry", "pass", label="Expiry", observed=expiry)
        trace.check("structure", "chain_expiry", "pass", label="Chain expiry", observed=live_expiry)
        if gate_pop <= 0:
            trace.skip("structure", "pop_gate", label="POP gate", note="disabled (min_pop=0)")
        trace.info("structure", "walls", label="OI walls",
                   observed={"put": signal.put_wall_strike, "call": signal.call_wall_strike})
    if (gate_pop > 0 and signal.strategy in ("IRON_CONDOR", "STRANGLE")
            and signal.put_wall_strike is not None
            and signal.call_wall_strike is not None
            and strike_gap and atm_strike):
        from lib.fno.conventions import BUSINESS_YEAR_DAYS, to_decimal
        from lib.fno.option_math import widen_short_strikes
        agg = redis.hgetall(f"data:options_agg:{symbol}")
        try:
            iv = to_decimal(agg.get("atm_iv") or 0)
            dte_business = float(agg.get("dte_business") or 0)
        except (TypeError, ValueError):
            iv, dte_business = 0.0, 0.0
        if iv > 0:
            if dte_business <= 0:
                logger.warning(f"[strategy_builder] {symbol} | POP gate needs dte_business")
                return _reject("pop_gate_no_dte", label="POP gate dte",
                               observed=dte_business, threshold="> 0",
                               summary=f"POP gate needs dte_business (got {dte_business:g})")
            widened_put, widened_call = widen_short_strikes(
                float(signal.put_wall_strike), float(signal.call_wall_strike),
                float(atm_strike), float(strike_gap), iv,
                dte_business / BUSINESS_YEAR_DAYS, gate_pop,
            )
            if (widened_put, widened_call) != (float(signal.put_wall_strike),
                                               float(signal.call_wall_strike)):
                logger.info(
                    "[strategy_builder] %s | POP gate %.0f%%: strikes %s/%s -> %s/%s",
                    symbol, gate_pop * 100, signal.put_wall_strike,
                    signal.call_wall_strike, widened_put, widened_call,
                )
                signal = replace(signal, put_wall_strike=widened_put,
                                 call_wall_strike=widened_call)

    planned_legs = select_strikes(signal, strike_gap, atm_strike)
    if not planned_legs:
        logger.warning(f"[strategy_builder] No strikes selected for {symbol}/{signal.strategy}")
        return _reject("no_strikes", label="Strike selection",
                       observed={"strategy": signal.strategy, "strike_gap": strike_gap,
                                 "atm_strike": atm_strike},
                       summary=f"No strikes selected for {symbol}/{signal.strategy}")

    if trace is not None:
        trace.check("structure", "legs", "info", label="Structure legs",
                    observed=[{"strike": leg.strike, "type": leg.option_type, "side": leg.side}
                              for leg in planned_legs])
        if gate_pop > 0:
            trace.check("structure", "pop_gate", "pass", label="POP gate",
                        observed=f"{gate_pop:.0%}")

    from lib.fno.quotes import ENTRY_QUOTE_MAX_AGE_S, LegQuote

    strict_quotes = os.environ.get("PAPER_ENTRY_QUOTE_GATE", "strict").strip().lower() == "strict"
    try:
        min_entry_oi = max(0.0, float(os.environ.get("QUOTE_ENTRY_MIN_OI", "0") or 0))
    except ValueError:
        min_entry_oi = 0.0
    now_ts = time.time()
    feed_ok, feed_detail = (True, "")
    if strict_quotes:
        feed_ok, feed_detail = entry_feed_health(redis, now_ts)
    filled_legs: list[FilledLeg] = []
    leg_quotes: list[LegQuote] = []
    quotes_ctx: list[dict] = []
    for planned in planned_legs:
        tick = fetch_tick(symbol, planned.strike, planned.option_type, redis, expiry)
        if tick is None:
            logger.info(f"[strategy_builder] Skipping {symbol} {signal.strategy} — illiquid strike "
                        f"{planned.strike}{planned.option_type}")
            return _reject("illiquid_strike", label=f"{planned.strike:g}{planned.option_type}",
                           observed={"strike": planned.strike, "option_type": planned.option_type},
                           summary=f"No tick for {planned.strike:g}{planned.option_type}")
        quote = LegQuote.from_tick(tick)
        if strict_quotes:
            if not feed_ok:
                return _reject("quote_feed_stale", label="Options feed liveness",
                               observed={"detail": feed_detail},
                               threshold={"watchdog_state": "normal", "ws_feed_max_age_s": 10},
                               summary=f"Options feed not healthy: {feed_detail}")
            if not quote.two_sided:
                return _reject("no_quote", label=f"{planned.strike:g}{planned.option_type} ({planned.side})",
                               observed={"bid": quote.bid, "ask": quote.ask},
                               summary=f"{planned.strike:g}{planned.option_type} not two-sided (bid {quote.bid:g}, ask {quote.ask:g})")
            age = quote.age_s(now_ts)
            if age is None or age > ENTRY_QUOTE_MAX_AGE_S:
                return _reject("stale_quote", label=f"{planned.strike:g}{planned.option_type} ({planned.side})",
                               observed={"age_s": round(age, 1) if age is not None else None},
                               threshold={"age_s": ENTRY_QUOTE_MAX_AGE_S},
                               summary=(f"{planned.strike:g}{planned.option_type} quote {age:.1f}s old "
                                        f"(limit {ENTRY_QUOTE_MAX_AGE_S:g}s)"
                                        if age is not None else
                                        f"{planned.strike:g}{planned.option_type} quote age unknown "
                                        f"(missing recv_ts, limit {ENTRY_QUOTE_MAX_AGE_S:g}s)"))
            if not quote.entry_spread_ok:
                from lib.fno.quotes import ENTRY_MAX_SPREAD_FRAC, ENTRY_MIN_SPREAD_TICKS, max_spread_ticks
                limit_ticks = max_spread_ticks(quote.mid or 0.0, quote.tick_size,
                                               ENTRY_MAX_SPREAD_FRAC, ENTRY_MIN_SPREAD_TICKS)
                return _reject("wide_spread", label=f"{planned.strike:g}{planned.option_type} ({planned.side})",
                               observed={"spread_ticks": round(quote.spread_ticks or 0, 1),
                                         "mid": quote.mid},
                               threshold={"spread_ticks": round(limit_ticks, 1)},
                               summary=f"{planned.strike:g}{planned.option_type} spread {quote.spread_ticks or 0:.0f} ticks > allowed {limit_ticks:.0f}")
            from lib.fno.option_math import is_liquid_quote
            oi_val = tick.get("oi", tick.get("open_interest", 0)) or 0
            if not is_liquid_quote(quote.bid, quote.ask, oi_val,
                                   max_spread_pct=0.03, min_oi=min_entry_oi):
                return _reject("illiquid_strike", label=f"{planned.strike:g}{planned.option_type}",
                               observed={"strike": planned.strike, "option_type": planned.option_type,
                                         "oi": oi_val, "bid": quote.bid, "ask": quote.ask},
                               threshold={"min_oi": min_entry_oi, "max_spread_pct": 0.03},
                               summary=f"{planned.strike:g}{planned.option_type} fails I15 liquidity (OI {oi_val}, spread)")
            fill = quote.touch(planned.side)
        else:
            fill = get_fill_price(tick, planned.side)
        if fill is None:
            logger.info(f"[strategy_builder] Skipping {symbol} {signal.strategy} — no price at "
                        f"{planned.strike}{planned.option_type}")
            return _reject("no_price", label=f"{planned.strike:g}{planned.option_type}",
                           observed={"strike": planned.strike, "side": planned.side},
                           summary=f"{planned.strike:g}{planned.option_type} has no executable price")
        if planned.side == "SELL" and not has_valid_greeks(tick):
            logger.info(f"[strategy_builder] Skipping {symbol} {signal.strategy} — no greeks (iv) at "
                        f"{planned.strike}{planned.option_type}")
            return _reject("no_greeks", label=f"{planned.strike:g}{planned.option_type}",
                           observed={"strike": planned.strike, "iv": tick.get("iv")},
                           summary=f"{planned.strike:g}{planned.option_type} missing IV/greeks")
        leg_quotes.append(quote)
        filled_legs.append(FilledLeg(planned.strike, planned.option_type, planned.side, fill))
        if trace is not None:
            q_age = quote.age_s(now_ts)
            obs = {"bid": quote.bid, "ask": quote.ask, "mid": quote.mid,
                   "spread_ticks": round(quote.spread_ticks, 1) if quote.spread_ticks is not None else None,
                   "age_s": round(q_age, 1) if q_age is not None else None,
                   "bid_qty1": quote.bid_qty, "ask_qty1": quote.ask_qty}
            trace.check("quotes", f"{planned.strike:g}_{planned.option_type}", "pass",
                        label=f"{planned.strike:g}{planned.option_type} ({planned.side})",
                        observed=obs,
                        threshold={"age_s": ENTRY_QUOTE_MAX_AGE_S,
                                   "max_spread_frac": 0.025} if strict_quotes else None)
            quotes_ctx.append({**obs, "strike": planned.strike,
                               "option_type": planned.option_type, "side": planned.side,
                               "ltp": tick.get("ltp"), "iv": tick.get("iv"),
                               "delta": tick.get("delta"), "gamma": tick.get("gamma"),
                               "fill": fill})
    if trace is not None:
        trace.context["quotes"] = quotes_ctx

    lot_size = span_calculator.get_lot_size(symbol, expiry)
    if not lot_size:
        logger.warning(f"[strategy_builder] No lot size available for {symbol}/{expiry}")
        return _reject("no_lot_size", label="Lot size",
                       observed={"symbol": symbol, "expiry": expiry},
                       summary=f"Lot size unavailable for {symbol} {expiry}")

    if trace is not None:
        trace.check("structure", "lot_size", "pass", label="Lot size", observed=lot_size)
    scrip = span_calculator.get_scrip(symbol, expiry) or ""

    span_legs = [
        SpanLegRequest(symbol=symbol, expiry=expiry, strike=leg.strike,
                       option_type=leg.option_type, qty=lot_size, trade=leg.side.lower())
        for leg in filled_legs
    ]
    margin_per_lot = span_calculator.calculate_margin(span_legs)
    if details is not None:
        details["margin_per_lot"] = margin_per_lot
    if margin_per_lot is None:
        logger.warning(f"[strategy_builder] SPAN margin unavailable for {symbol}/{signal.strategy} — skipping")
        return _reject("span_unavailable", label="SPAN margin",
                       observed={"symbol": symbol, "expiry": expiry},
                       summary="SPAN margin unavailable")

    risk_mode = os.environ.get("PAPER_RISK_MODE", "r").strip().lower()
    risk_unit = 0.0
    ml_per_lot = 0.0
    risk_flag = ""
    lots_risk = None
    over_max = 1.25
    credit_per_unit = round(sum(
        (leg.fill_price if leg.side == "SELL" else -leg.fill_price) for leg in filled_legs
    ), 4)
    if risk_mode == "margin":
        risk_pct = RISK_PCT.get(signal.strategy, 0.05) * risk_scale
        lots = compute_lots(account.capital, margin_per_lot, risk_pct)
    else:
        ml = compute_max_loss_per_lot(filled_legs, lot_size)
        if ml is None:
            return _reject("unhedged_structure", label="Structure hedge",
                           observed={"legs": len(filled_legs)},
                           summary="Short side without hedge — unbounded risk")
        try:
            risk_unit_pct = float(os.environ.get("PAPER_RISK_UNIT_PCT", "0.01"))
            over_max = float(os.environ.get("PAPER_OVER_RISK_UNIT_MAX", "1.25"))
        except ValueError:
            risk_unit_pct, over_max = 0.01, 1.25
        lots, risk_unit, risk_flag = compute_lots_by_risk(
            account.capital, ml, risk_unit_pct, over_max)
        lots_risk = lots
        if risk_flag == "credit_exceeds_width":
            return _reject("credit_exceeds_width", label="Credit vs width",
                           observed={"credit_per_unit": credit_per_unit},
                           summary=f"Credit {credit_per_unit:g} ≥ structural width — non-executable quotes")
        if lots == 0:
            if details is not None:
                details["max_loss_per_lot"] = ml
                details["risk_unit"] = risk_unit
            return _reject("risk_unit_exceeded", label="Sizing (R)",
                           observed={"max_loss_per_lot": round(ml, 2),
                                     "risk_unit": round(risk_unit, 2)},
                           threshold={"over_max": over_max},
                           summary=f"Max loss/lot ₹{ml:,.0f} > {over_max:g} × R ₹{risk_unit:,.0f} → 0 lots")
        ml_per_lot = ml
    # Never size past the portfolio margin cap (signal_router filter only
    # checks margin already used, not this trade's).
    headroom = MAX_PORTFOLIO_MARGIN_PCT * account.capital - account.margin_used
    lots_margin = max(int(headroom / margin_per_lot), 0)
    lots = min(lots, lots_margin)
    r_multiple = (ml_per_lot * lots / risk_unit) if risk_unit else 0.0
    if details is not None:
        details["lots"] = lots
        details["max_loss_per_lot"] = ml_per_lot
        details["risk_unit"] = risk_unit
        details["r_multiple"] = r_multiple
        details["risk_flag"] = risk_flag
    width_est = round(ml_per_lot / lot_size + credit_per_unit, 2) if ml_per_lot and lot_size else None
    if trace is not None:
        trace.context["sizing"] = {
            "risk_mode": risk_mode, "credit_per_unit": credit_per_unit,
            "width": width_est, "max_loss_per_lot": round(ml_per_lot, 2),
            "risk_unit": round(risk_unit, 2), "lots_risk": lots_risk,
            "lots_margin": lots_margin, "lots": lots,
            "r_multiple": round(r_multiple, 4), "risk_flag": risk_flag or None,
            "margin_per_lot": round(margin_per_lot, 2), "headroom": round(headroom, 2),
        }
    if lots == 0:
        logger.info(f"[strategy_builder] Skipping {symbol} {signal.strategy} — "
                    f"insufficient capital/margin headroom (₹{margin_per_lot:.0f}/lot)")
        return _reject("insufficient_capital", label="Capital / margin headroom",
                       observed={"margin_per_lot": round(margin_per_lot, 2),
                                 "headroom": round(headroom, 2)},
                       summary=f"Margin/lot ₹{margin_per_lot:,.0f} vs headroom ₹{max(headroom, 0):,.0f} → 0 lots")

    qty = lot_size * lots
    depth_capped = False
    if strict_quotes:
        binding = None
        depth_lots = lots
        for q, planned in zip(leg_quotes, planned_legs):
            avail = q.bid_qty if planned.side == "SELL" else q.ask_qty
            avail_lots = int(avail // lot_size) if lot_size else 0
            if avail_lots < depth_lots:
                depth_lots = avail_lots
                binding = (planned, avail)
        if depth_lots < 1:
            planned, avail = binding if binding else (None, 0)
            where = f" at {planned.strike:g}{planned.option_type}" if planned is not None else ""
            return _reject("insufficient_depth", label="Top-of-book depth",
                           observed={"order_qty": qty, "top_size": avail, "lot_size": lot_size},
                           threshold={"min_lots": 1},
                           summary=f"Top size {avail} < 1 lot ({lot_size}){where}")
        if depth_lots < lots:
            lots_capped_from = lots
            lots = depth_lots
            depth_capped = True
            qty = lot_size * lots
            r_multiple = (ml_per_lot * lots / risk_unit) if risk_unit else 0.0
            logger.info(f"[strategy_builder] {symbol} {signal.strategy} depth-capped "
                        f"{lots_capped_from} -> {lots} lot(s) "
                        f"(binding top depth {binding[1] if binding else '?'})")
            if details is not None:
                details["lots"] = lots
                details["r_multiple"] = r_multiple
                details["lots_capped_from"] = lots_capped_from
    if details is not None:
        details["depth_capped"] = depth_capped
    if trace is not None:
        depth_pairs = [(q.bid_qty if p.side == "SELL" else q.ask_qty)
                       for q, p in zip(leg_quotes, planned_legs)]
        min_depth = min(depth_pairs, default=None)
        trace.context.setdefault("sizing", {})
        trace.context["sizing"]["lots"] = lots
        trace.context["sizing"]["r_multiple"] = round(r_multiple, 4)
        trace.context["sizing"]["order_qty"] = qty
        trace.context["sizing"]["min_depth"] = min_depth
        trace.context["sizing"]["depth_capped"] = depth_capped
        trace.check("sizing", "r_math", "pass", label="Sizing (R)",
                    observed={"lots": lots, "r_multiple": round(r_multiple, 3),
                              "risk_flag": risk_flag or None},
                    threshold={"risk_unit": round(risk_unit, 2),
                               "max_loss_per_lot": round(ml_per_lot, 2)},
                    note=(f"lots = floor(R / max_loss_per_lot) = floor({risk_unit:g} / {ml_per_lot:g})"
                          if risk_unit and ml_per_lot else None))
        trace.check("sizing", "depth", "pass", label="Top-of-book depth",
                    observed={"order_qty": qty, "min_top_size": min_depth,
                              "depth_capped": depth_capped},
                    threshold={"min_lots": 1})
    exchange_pct = exchange_charges_pct_for(symbol)
    entry_costs = compute_entry_costs(filled_legs, qty, exchange_charges_pct=exchange_pct)
    entry_credit = compute_entry_credit(filled_legs, qty, entry_costs)

    legs = [
        OptionLeg(strike=leg.strike, option_type=leg.option_type, side=leg.side,
                  lots=lots, entry_premium=leg.fill_price, current_premium=leg.fill_price,
                  entry_timestamp=time.time())
        for leg in filled_legs
    ]

    position = PaperPosition(
        position_id=str(uuid.uuid4()),
        symbol=symbol,
        strategy=signal.strategy,
        mode=mode,
        direction=signal.direction,
        legs=legs,
        expiry=expiry,
        scrip=scrip,
        lot_size=lot_size,
        entry_timestamp=time.time(),
        entry_credit=entry_credit,
        margin_blocked=margin_per_lot * lots,
        signal_source=signal.signal_source,
        signal_score=signal.score,
        signal_context=signal.signal_context,
        exchange_charges_pct=exchange_pct,
        mark_policy=os.environ.get("PAPER_MARK_POLICY", "mid").strip().lower(),
        risk_unit=risk_unit,
        max_loss_per_lot=ml_per_lot,
        r_multiple=r_multiple,
        risk_flag=risk_flag,
        depth_capped=depth_capped,
        entry_spot=float(spot_value or 0.0),
    )

    # Last line of defence: a defined-risk structure can never collect more
    # credit than its maximum payoff. That indicates non-executable quotes
    # (stale legs) or an ITM short, and must not reach the ledger.
    from services.paper_trading import engine
    max_loss = engine.compute_max_loss(position)
    if max_loss is not None and max_loss <= 0:
        logger.warning(
            "[strategy_builder] %s %s rejected: credit ₹%.0f exceeds structural "
            "width (max_loss ₹%.0f) — quotes are not executable",
            symbol, signal.strategy, entry_credit, max_loss,
        )
        return _reject("credit_exceeds_width", label="Credit vs structural width",
                       observed={"entry_credit": round(entry_credit, 2),
                                 "max_loss": round(max_loss, 2)},
                       summary=f"Entry credit ₹{entry_credit:,.0f} exceeds structural width (max loss ₹{max_loss:,.0f})")

    if trace is not None:
        trace.context["execution"] = {
            "fills": [{"strike": leg.strike, "option_type": leg.option_type,
                       "side": leg.side, "fill": leg.fill_price} for leg in filled_legs],
            "entry_credit": round(entry_credit, 2),
            "entry_costs": round(entry_costs, 2),
            "margin_blocked": round(position.margin_blocked, 2),
            "position_id": position.position_id,
        }
        trace.check("execution", "fills", "pass", label="Fills & costs",
                    observed={"entry_credit": round(entry_credit, 2),
                              "entry_costs": round(entry_costs, 2),
                              "margin_blocked": round(position.margin_blocked, 2)})
        trace.check("execution", "credit_vs_width", "pass",
                    label="Credit vs structural width",
                    observed={"max_loss": max_loss})
    return position
