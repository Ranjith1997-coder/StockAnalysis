"""Shared notification text helpers + orchestrator alert meta."""
from __future__ import annotations

from types import SimpleNamespace

from lib.notification.Notification import _html_to_discord, _sanitize_html
from services.orchestrator.main import _alert_meta


def test_sanitize_html_keeps_safe_tags_and_drops_unknown():
    assert _sanitize_html("<b>hi</b><code>x</code>") == "<b>hi</b><code>x</code>"
    assert _sanitize_html("<div>keep</div>") == "keep"
    assert _sanitize_html("<b></b>") == ""
    assert "&amp;" in _sanitize_html("a & b")


def test_html_to_discord_markdown():
    out = _html_to_discord("<b>bold</b> <i>it</i> <code>c</code>")
    assert "**bold**" in out and "*it*" in out and "`c`" in out


def test_alert_meta_from_score_and_setup():
    score = SimpleNamespace(total_score=118.5, priority=SimpleNamespace(name="HIGH"),
                            dominant_sentiment="BULLISH")
    stock = SimpleNamespace(stock_symbol="NIFTY", analysis={
        "ScoreResult": score, "NEUTRAL": {"RANGE_BOUND_SETUP": {}},
        "BULLISH": {"RSI": {}}, "BEARISH": {},
    })
    meta = _alert_meta(stock)
    assert meta["score"] == 118.5 and meta["level"] == "HIGH"
    assert meta["setup"] == "RANGE_BOUND_SETUP" and meta["direction"] == "BULLISH"


def test_alert_meta_fallback_without_score():
    stock = SimpleNamespace(stock_symbol="X", analysis={"NEUTRAL": {}, "BEARISH": {"MACD": {}}, "BULLISH": {}})
    meta = _alert_meta(stock)
    assert meta["direction"] == "BEARISH" and meta["level"] == "MEDIUM"
    assert "score" not in meta
