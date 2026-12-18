"""Quote quality policies (INT-4): age, spread and size gates."""

from __future__ import annotations

from datetime import datetime

from lib.fno.quotes import (
    ENTRY_QUOTE_MAX_AGE_S,
    MARK_QUOTE_MAX_AGE_S,
    LegQuote,
    max_spread_ticks,
    socket_feed_healthy,
)

NOW = 1_000_000.0


def _tick(**overrides):
    tick = {
        "ltp": 100.0,
        "bid": 99.5,
        "ask": 100.5,
        "bid_qty1": 150,
        "ask_qty1": 200,
        "last_trade_time": NOW - 5,
        "recv_ts": NOW - 2,
    }
    tick.update(overrides)
    return tick


def test_from_tick_reads_prices_sizes_and_times():
    q = LegQuote.from_tick(_tick())
    assert q.two_sided is True
    assert q.mid == 100.0
    assert q.spread_ticks == 20.0
    assert q.age_s(NOW) == 2.0
    assert q.last_trade_ts == NOW - 5
    assert q.bid_qty == 150 and q.ask_qty == 200


def test_depth_level0_used_when_explicit_sizes_absent():
    q = LegQuote.from_tick(
        {
            "ltp": 100.0,
            "bid": 99.5,
            "ask": 100.5,
            "recv_ts": NOW,
            "depth": {
                "buy": [{"price": 99.5, "quantity": 75}],
                "sell": [{"price": 100.5, "quantity": 80}],
            },
        }
    )
    assert q.bid_qty == 75 and q.ask_qty == 80


def test_timestamp_and_datetime_fallbacks():
    q = LegQuote.from_tick(
        {
            "ltp": 100.0,
            "bid": 99.5,
            "ask": 100.5,
            "timestamp": "2026-12-16 12:00:00",
            "last_trade_time": datetime(2026, 12, 16, 12, 0, 0),
        }
    )
    assert q.recv_ts is not None
    assert q.last_trade_ts is not None


def test_crossed_or_one_sided_quote_is_not_two_sided():
    assert LegQuote.from_tick(_tick(bid=101.0, ask=100.0)).two_sided is False
    assert LegQuote.from_tick(_tick(bid=0.0, ask=100.0)).two_sided is False
    q = LegQuote.from_tick(_tick(bid=101.0, ask=100.0))
    assert q.mid is None and q.touch("SELL") is None


def test_entry_requires_fresh_quote_and_size():
    q = LegQuote.from_tick(_tick())
    assert q.entry_ok(NOW, min_qty=150) is True
    assert q.entry_ok(NOW, min_qty=151) is False
    stale = LegQuote.from_tick(_tick(recv_ts=NOW - ENTRY_QUOTE_MAX_AGE_S - 1))
    assert stale.entry_ok(NOW) is False
    assert stale.mark_ok(NOW) is False


def test_unchanged_resting_quote_passes_entry_sanity_but_not_mark():
    # 90 s since the last tick on this leg: a resting wing book is still
    # acceptable for entry (liveness is socket-level) but not for a mid mark.
    resting = LegQuote.from_tick(_tick(recv_ts=NOW - 90))
    assert resting.entry_ok(NOW) is True
    assert resting.mark_ok(NOW) is False


def test_socket_feed_healthy_requires_normal_state_and_fresh_tick():
    ok, detail = socket_feed_healthy("normal", NOW - 1.5, NOW)
    assert ok is True and "age 1.5" in detail
    for state in ("suspect", "degraded", "closed", "", None):
        ok, detail = socket_feed_healthy(state, NOW - 1.5, NOW)
        assert ok is False, state
    ok, _ = socket_feed_healthy("normal", NOW - 30.0, NOW)
    assert ok is False                      # socket silence > 10 s
    ok, _ = socket_feed_healthy("normal", None, NOW)
    assert ok is False                      # telemetry missing
    ok, _ = socket_feed_healthy("normal", NOW + 60, NOW)
    assert ok is False                      # impossible future tick


def test_mark_ages_out_and_wide_spreads_fail():
    q = LegQuote.from_tick(_tick())
    assert q.mark(NOW) == 100.0
    old = LegQuote.from_tick(_tick(recv_ts=NOW - MARK_QUOTE_MAX_AGE_S - 1))
    assert old.mark_ok(NOW) is False and old.mark(NOW) is None
    wide = LegQuote.from_tick(_tick(bid=90.0, ask=110.0))
    assert wide.entry_ok(NOW) is False
    assert wide.mark_ok(NOW) is False


def test_missing_receive_time_is_unknown_age_and_fails_closed():
    q = LegQuote.from_tick({"ltp": 100.0, "bid": 99.5, "ask": 100.5})
    assert q.age_s(NOW) is None
    assert q.entry_ok(NOW) is False
    assert q.mark_ok(NOW) is False


def test_touch_and_liquidation_prices():
    q = LegQuote.from_tick(_tick())
    assert q.touch("SELL") == 99.5
    assert q.touch("BUY") == 100.5
    assert q.liquidation_price("SELL") == 100.5  # buy back a short at ask
    assert q.liquidation_price("BUY") == 99.5  # sell a long at bid


def test_spread_budget_has_a_tick_floor():
    assert (
        max_spread_ticks(mid=10.0, tick_size=0.05, frac=0.025, floor_ticks=2.0) == 5.0
    )
    assert (
        max_spread_ticks(mid=100.0, tick_size=0.05, frac=0.025, floor_ticks=2.0) == 50.0
    )
    assert max_spread_ticks(mid=0.0, tick_size=0.05, frac=0.025, floor_ticks=2.0) == 2.0
