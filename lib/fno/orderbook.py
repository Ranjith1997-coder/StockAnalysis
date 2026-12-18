"""O1: order-book imbalance, microprice and sustained pressure detection."""
from __future__ import annotations



def _qty(levels: list, n: int) -> float:
    total = 0.0
    for lvl in (levels or [])[:n]:
        try:
            q = float(lvl.get("quantity", lvl.get("qty", 0)) or 0)
        except (AttributeError, TypeError, ValueError):
            q = 0.0
        if q > 0:
            total += q
    return total


def order_book_imbalance(depth: dict | None) -> tuple[float | None, float | None]:
    if not isinstance(depth, dict):
        return None, None
    buy = depth.get("buy") or []
    sell = depth.get("sell") or []
    b1, s1 = _qty(buy, 1), _qty(sell, 1)
    b5, s5 = _qty(buy, 5), _qty(sell, 5)
    obi_l1 = (b1 - s1) / (b1 + s1) if (b1 + s1) > 0 else None
    obi_l5 = (b5 - s5) / (b5 + s5) if (b5 + s5) > 0 else None
    return obi_l1, obi_l5


def microprice(
    bid: float,
    ask: float,
    bid_qty: float,
    ask_qty: float,
    tick_size: float = 0.05,
) -> dict:
    try:
        b, a = float(bid), float(ask)
        bq, aq = float(bid_qty), float(ask_qty)
        ts = float(tick_size)
    except (TypeError, ValueError):
        return {"microprice": None, "mid": None, "edge_ticks": None, "side": None}
    if b <= 0 or a <= 0 or a < b or bq < 0 or aq < 0 or (bq + aq) <= 0 or ts <= 0:
        return {"microprice": None, "mid": None, "edge_ticks": None, "side": None}
    mp = (a * bq + b * aq) / (bq + aq)
    mid = (a + b) / 2.0
    edge = (mp - mid) / ts
    side = "BUY" if edge > 0 else ("SELL" if edge < 0 else "NEUTRAL")
    return {"microprice": mp, "mid": mid, "edge_ticks": edge, "side": side}


def sustained_ob_pressure(
    prev_state: dict | None,
    obi_l5: float | None,
    now_ts: float,
    *,
    threshold: float = 0.3,
    sustain_s: float = 30.0,
) -> tuple[dict | None, dict]:
    if obi_l5 is None or abs(obi_l5) <= threshold:
        return None, {}
    side = "BUY" if obi_l5 > 0 else "SELL"
    state = dict(prev_state or {})
    if state.get("side") != side:
        state = {"side": side, "since": now_ts}
    since = float(state.get("since", now_ts))
    state["since"] = since
    if now_ts - since >= sustain_s:
        return {"side": side, "since": since}, state
    return None, state
