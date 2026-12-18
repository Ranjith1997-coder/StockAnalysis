from lib.fno.orderbook import microprice, order_book_imbalance, sustained_ob_pressure


def test_o1_obi_and_microprice():
    depth = {
        "buy": [{"price": 100.0, "quantity": 300}, {"price": 99.95, "quantity": 100}],
        "sell": [{"price": 100.05, "quantity": 100}, {"price": 100.10, "quantity": 100}],
    }
    obi_l1, obi_l5 = order_book_imbalance(depth)
    assert abs(obi_l1 - 0.5) < 1e-9
    assert abs(obi_l5 - 1/3) < 1e-9
    mp = microprice(100.0, 100.05, 300.0, 100.0, tick_size=0.05)
    assert abs(mp["microprice"] - (100.05 * 300 + 100.0 * 100) / 400) < 1e-9
    assert mp["edge_ticks"] > 0 and mp["side"] == "BUY"
    assert order_book_imbalance(None) == (None, None)


def test_o1_sustained_pressure_30s():
    payload, state = sustained_ob_pressure(None, 0.5, 1000.0)
    assert payload is None and state["side"] == "BUY"
    payload, state = sustained_ob_pressure(state, 0.45, 1020.0)
    assert payload is None
    payload, state = sustained_ob_pressure(state, 0.4, 1030.0)
    assert payload == {"side": "BUY", "since": 1000.0}
    payload, state = sustained_ob_pressure(state, 0.1, 1031.0)
    assert payload is None and state == {}
    payload, state = sustained_ob_pressure(None, -0.4, 2000.0)
    assert payload is None and state["side"] == "SELL"
    payload, _ = sustained_ob_pressure(state, -0.4, 2030.0)
    assert payload["side"] == "SELL"
