"""
Scoring-based notification system for stock analysis.

This module provides a dynamic scoring mechanism to determine notification priority
based on the strength and alignment of various analysis signals.
"""

import common.constants as constants
from lib import config_store
from lib.logging_util import get_logger
logger = get_logger("common")
from enum import Enum
from typing import Dict, Tuple, Optional
from dataclasses import dataclass


class NotificationPriority(Enum):
    """Notification priority levels."""
    NONE = "NONE"
    LOW = "LOW"
    MEDIUM = "MEDIUM"
    HIGH = "HIGH"
    CRITICAL = "CRITICAL"


@dataclass
class ScoreResult:
    """Result of score calculation."""
    total_score: float
    base_score: float
    alignment_bonus: float
    priority: NotificationPriority
    signal_alignment: str
    breakdown: Dict[str, float]
    dominant_sentiment: str
    confidence_pct: float
    weights_version: int = 0
    shadow: Optional[Dict] = None


def get_analysis_weight(analysis_type: str, weights: Optional[Dict] = None) -> int:
    """
    Get the weight for a given analysis type.

    Lookup is case-insensitive: "volume", "VOLUME", and "Volume" all resolve
    to the same entry. Falls back to the DEFAULT weight if not found.
    
    Args:
        analysis_type: The type of analysis (e.g., 'RSI', 'MACD', 'MAX_PAIN')
    
    Returns:
        Weight value for the analysis type
    """
    table = weights if weights is not None else constants.ANALYSIS_WEIGHTS
    if analysis_type in table:
        return table[analysis_type]
    # Case-insensitive match. ANALYSIS_WEIGHTS contains mixed-case keys
    # ("Double_candle_stick_pattern", "52-week-high"), so compare upper-cased
    # forms on both sides instead of upper-casing only the query.
    normalised = analysis_type.upper()
    for key, weight in table.items():
        if key.upper() == normalised:
            return weight
    return table.get("DEFAULT", 10)


def calculate_alignment_bonus(analysis: Dict, bonuses: Optional[Dict] = None) -> Tuple[float, str]:
    """
    Calculate bonus multiplier based on signal alignment.
    
    Args:
        analysis: Stock analysis dictionary containing BULLISH, BEARISH, NEUTRAL
    
    Returns:
        Tuple of (multiplier, alignment_type)
    """
    bullish_count = len(analysis.get("BULLISH", {}))
    bearish_count = len(analysis.get("BEARISH", {}))
    
    table = bonuses if bonuses is not None else constants.SIGNAL_ALIGNMENT_BONUS
    total_directional = bullish_count + bearish_count
    
    if total_directional == 0:
        return 1.0, "NONE"
    
    # Check for all-aligned signals
    if bullish_count > 0 and bearish_count == 0:
        # Check if technical and options signals both present
        has_technical = any(
            key in constants.TECHNICAL_ANALYSES 
            for key in analysis.get("BULLISH", {}).keys()
        )
        has_options = any(
            key in constants.OPTIONS_ANALYSES 
            for key in analysis.get("BULLISH", {}).keys()
        )
        
        if has_technical and has_options:
            return table["CONFIRMATION"], "CONFIRMATION_BULLISH"
        return table["ALL_BULLISH"], "ALL_BULLISH"
    
    elif bearish_count > 0 and bullish_count == 0:
        has_technical = any(
            key in constants.TECHNICAL_ANALYSES 
            for key in analysis.get("BEARISH", {}).keys()
        )
        has_options = any(
            key in constants.OPTIONS_ANALYSES 
            for key in analysis.get("BEARISH", {}).keys()
        )
        
        if has_technical and has_options:
            return table["CONFIRMATION"], "CONFIRMATION_BEARISH"
        return table["ALL_BEARISH"], "ALL_BEARISH"
    
    return table["MIXED"], "MIXED"


def determine_priority(score: float, priority_levels: Optional[Dict] = None) -> NotificationPriority:
    """
    Determine notification priority based on score.
    
    Args:
        score: Total calculated score
    
    Returns:
        NotificationPriority enum value
    """
    levels = priority_levels if priority_levels is not None else constants.NOTIFICATION_PRIORITY
    if score >= levels["CRITICAL"]:
        return NotificationPriority.CRITICAL
    elif score >= levels["HIGH"]:
        return NotificationPriority.HIGH
    elif score >= levels["MEDIUM"]:
        return NotificationPriority.MEDIUM
    elif score >= levels["LOW"]:
        return NotificationPriority.LOW
    return NotificationPriority.NONE


def _effective_doc(doc: Optional[Dict] = None) -> Tuple[Dict, int]:
    """Resolve the active weights document (or defaults) and its version."""
    if doc is not None:
        return doc, 0
    record = config_store.get_active_doc("weights")
    if isinstance(record, dict) and isinstance(record.get("doc"), dict):
        return record["doc"], int(record.get("version") or 0)
    return config_store.default_weights_doc(), 0


def calculate_score(analysis: Dict, *, doc: Optional[Dict] = None,
                    include_shadow: bool = True) -> ScoreResult:
    """
    Calculate the total score for a stock's analysis.

    Uses the active weights/thresholds document from lib.config_store (code
    defaults when absent). Pass ``doc`` to score against an explicit document
    (used by preview/shadow); ``include_shadow`` evaluates the shadow document
    alongside the active one when configured.
    """
    active_doc, weights_version = _effective_doc(doc)
    weights = {**constants.ANALYSIS_WEIGHTS, **(active_doc.get("weights") or {})}
    thresholds = active_doc.get("thresholds") or {}
    priority_levels = {**constants.NOTIFICATION_PRIORITY,
                       **(thresholds.get("NOTIFICATION_PRIORITY") or {})}
    bonuses = {**constants.SIGNAL_ALIGNMENT_BONUS,
               **(thresholds.get("SIGNAL_ALIGNMENT_BONUS") or {})}

    breakdown = {}
    base_score = 0.0
    bullish_score = 0.0
    bearish_score = 0.0
    
    # Calculate scores for BULLISH and BEARISH signals
    for sentiment in ["BULLISH", "BEARISH"]:
        if sentiment not in analysis:
            continue
            
        for analysis_type, data in analysis[sentiment].items():
            weight = get_analysis_weight(analysis_type, weights=weights)
            
            # Handle list of multiple signals of same type
            if isinstance(data, list):
                # Multiple signals of same type - diminishing returns
                count = len(data)
                score = weight * (1 + 0.3 * (count - 1))  # Each additional adds 30%
            else:
                score = weight
            
            breakdown[f"{sentiment}:{analysis_type}"] = score
            base_score += score
            
            if sentiment == "BULLISH":
                bullish_score += score
            elif sentiment == "BEARISH":
                bearish_score += score
    
    # Calculate scores for NEUTRAL signals (excluding uncertain/divergent ones)
    if "NEUTRAL" in analysis:
        for analysis_type, data in analysis["NEUTRAL"].items():
            # Skip signals that indicate uncertainty
            if analysis_type in constants.NEUTRAL_EXCLUDE_FROM_SCORE:
                continue
            
            weight = get_analysis_weight(analysis_type, weights=weights)
            
            if isinstance(data, list):
                count = len(data)
                score = weight * (1 + 0.3 * (count - 1))
            else:
                score = weight
            
            breakdown[f"NEUTRAL:{analysis_type}"] = score
            base_score += score
    
    # Calculate alignment bonus
    alignment_multiplier, alignment_type = calculate_alignment_bonus(analysis, bonuses)
    alignment_bonus = base_score * (alignment_multiplier - 1)
    
    total_score = base_score * alignment_multiplier
    
    # Determine dominant sentiment
    if bullish_score > bearish_score:
        dominant_sentiment = "BULLISH"
        confidence_pct = (bullish_score / (bullish_score + bearish_score) * 100) if (bullish_score + bearish_score) > 0 else 0
    elif bearish_score > bullish_score:
        dominant_sentiment = "BEARISH"
        confidence_pct = (bearish_score / (bullish_score + bearish_score) * 100) if (bullish_score + bearish_score) > 0 else 0
    else:
        dominant_sentiment = "NEUTRAL"
        confidence_pct = 50.0
    
    priority = determine_priority(total_score, priority_levels)
    
    logger.debug("[calculate_score] total=%.2f base=%.2f bonus=%.2f priority=%s sentiment=%s alignment=%s",
                 total_score, base_score, alignment_bonus, priority.value, dominant_sentiment, alignment_type)
    
    shadow_payload = None
    if include_shadow and doc is None:
        shadow_rec = config_store.get_shadow_doc("weights")
        if isinstance(shadow_rec, dict) and isinstance(shadow_rec.get("doc"), dict):
            try:
                s_res = calculate_score(analysis, doc=shadow_rec["doc"], include_shadow=False)
                shadow_payload = {
                    "total_score": s_res.total_score, "base_score": s_res.base_score,
                    "alignment_bonus": s_res.alignment_bonus,
                    "priority": s_res.priority.name,
                    "priority_value": s_res.priority.value,
                    "signal_alignment": s_res.signal_alignment,
                    "dominant_sentiment": s_res.dominant_sentiment,
                    "confidence_pct": s_res.confidence_pct,
                    "source_version": int(shadow_rec.get("source_version") or 0),
                }
            except Exception as exc:
                logger.debug("[calculate_score] shadow evaluation failed: %s", exc)

    return ScoreResult(
        total_score=round(total_score, 2),
        base_score=round(base_score, 2),
        alignment_bonus=round(alignment_bonus, 2),
        priority=priority,
        signal_alignment=alignment_type,
        breakdown=breakdown,
        dominant_sentiment=dominant_sentiment,
        confidence_pct=round(confidence_pct, 1),
        weights_version=weights_version,
        shadow=shadow_payload,
    )


def should_notify(
    analysis: Dict,
    min_priority: NotificationPriority = NotificationPriority.LOW,
    min_score: float | None = None,
) -> Tuple[bool, ScoreResult]:
    """
    Determine if a notification should be sent based on analysis score.

    Args:
        analysis: Stock analysis dictionary
        min_priority: Minimum priority level required to notify
        min_score: Override minimum score threshold (defaults to MIN_NOTIFICATION_SCORE)

    Returns:
        Tuple of (should_notify: bool, score_result: ScoreResult)

    PRIORITY_OVERRIDE:
        OptionSellerCompositeAnalyser writes analysis["PRIORITY_OVERRIDE"] = NotificationPriority.*
        when a composite setup fires (GAMMA_TRAP → CRITICAL, RANGE_BOUND/SKEW_FADE → HIGH).
        When this field is set we bypass the score gate and the alignment gate entirely —
        composite setups emit into NEUTRAL so they would never reach the score threshold
        on their own, but they are high-conviction by construction (3–5 conditions aligned).
        The override forces the priority label on the returned ScoreResult so the Telegram
        formatter shows the correct urgency tier.
    """
    # ── Composite setup fast-path ─────────────────────────────────────────────
    override: NotificationPriority | None = analysis.get("PRIORITY_OVERRIDE")
    if override is not None:
        score_result = calculate_score(analysis)
        # Force the priority field to the override value so the Telegram header
        # and emoji reflect the composite urgency, not the raw numeric score.
        score_result = ScoreResult(
            total_score=score_result.total_score,
            base_score=score_result.base_score,
            alignment_bonus=score_result.alignment_bonus,
            priority=override,
            signal_alignment=score_result.signal_alignment,
            breakdown=score_result.breakdown,
            dominant_sentiment=score_result.dominant_sentiment,
            confidence_pct=score_result.confidence_pct,
        )
        logger.debug(
            f"[should_notify] PRIORITY_OVERRIDE={override.value} — bypassing score gate"
        )
        return True, score_result

    score_result = calculate_score(analysis)

    # Check minimum score threshold (active config overrides the default)
    if min_score is None:
        record = config_store.get_active_doc("weights")
        th = ((record or {}).get("doc") or {}).get("thresholds") or {}
        try:
            threshold = float(th.get("MIN_NOTIFICATION_SCORE", constants.MIN_NOTIFICATION_SCORE))
        except (TypeError, ValueError):
            threshold = float(constants.MIN_NOTIFICATION_SCORE)
    else:
        threshold = min_score
    if score_result.total_score < threshold:
        return False, score_result
    
    # Check alignment gate: dominant trend must have >= 65% confidence
    # This filters coin-flip stocks where signals are nearly split 50/50
    MIN_ALIGNMENT_PCT = 65.0
    if score_result.confidence_pct < MIN_ALIGNMENT_PCT and score_result.dominant_sentiment != "NEUTRAL":
        logger.debug(f"Suppressing alert: alignment {score_result.confidence_pct:.1f}% < {MIN_ALIGNMENT_PCT}% threshold")
        return False, score_result
    
    # Check priority threshold
    priority_order = [
        NotificationPriority.NONE,
        NotificationPriority.LOW,
        NotificationPriority.MEDIUM,
        NotificationPriority.HIGH,
        NotificationPriority.CRITICAL
    ]
    
    if priority_order.index(score_result.priority) >= priority_order.index(min_priority):
        return True, score_result
    
    return False, score_result


def format_score_message(stock_symbol: str, score_result: ScoreResult) -> str:
    """
    Format a score-based notification message.
    
    Args:
        stock_symbol: Symbol of the stock
        score_result: ScoreResult from calculate_score
    
    Returns:
        Formatted message string
    """
    priority_emoji = {
        NotificationPriority.LOW: "📊",
        NotificationPriority.MEDIUM: "📈",
        NotificationPriority.HIGH: "🔥",
        NotificationPriority.CRITICAL: "🚨"
    }
    
    emoji = priority_emoji.get(score_result.priority, "📊")
    
    message_parts = [
        f"{emoji} [{score_result.priority.value}] {stock_symbol}",
        f"Score: {score_result.total_score} (Base: {score_result.base_score}, Bonus: +{score_result.alignment_bonus})",
        f"Sentiment: {score_result.dominant_sentiment} ({score_result.confidence_pct}% confidence)",
        f"Signal Alignment: {score_result.signal_alignment}"
    ]
    
    return "\n".join(message_parts)
