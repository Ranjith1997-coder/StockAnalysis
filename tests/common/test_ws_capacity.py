"""WS subscription cap guard: never send Kite more than its per-connection cap."""
from __future__ import annotations

from common.token_registry import WS_MAX_OPTION_SUBSCRIPTIONS, cap_subscription


def test_under_budget_keeps_everything():
    kept, dropped = cap_subscription([1, 2, 3], limit=10, label="test")
    assert kept == [1, 2, 3] and dropped == []


def test_over_budget_trims_the_tail_and_dedupes():
    tokens = list(range(1, 601))
    kept, dropped = cap_subscription(tokens, limit=WS_MAX_OPTION_SUBSCRIPTIONS, label="test")
    assert len(kept) == WS_MAX_OPTION_SUBSCRIPTIONS
    assert kept == list(range(1, WS_MAX_OPTION_SUBSCRIPTIONS + 1))
    assert dropped == list(range(WS_MAX_OPTION_SUBSCRIPTIONS + 1, 601))
    kept2, _ = cap_subscription([5, 5, 6, 5, 7], limit=2, label="test")
    assert kept2 == [5, 6]


def test_priority_order_is_preserved():
    # indices first, then equities, then futures
    tokens = [100, 101] + [200, 201] + list(range(300, 310))
    kept, dropped = cap_subscription(tokens, limit=4, label="test")
    assert kept == [100, 101, 200, 201]
    assert dropped == list(range(300, 310))
