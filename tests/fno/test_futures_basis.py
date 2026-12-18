from lib.fno.futures_basis import basis_pct, in_rollover_window, rollover_pct


def test_i11_basis_pct_and_rollover():
    assert basis_pct(101.0, 100.0) == 1.0
    assert basis_pct(99.0, 100.0) == -1.0
    assert basis_pct(100.0, 0.0) is None
    assert rollover_pct(300.0, 100.0) == 25.0
    assert rollover_pct(0.0, 0.0) is None
    assert in_rollover_window(4) is True
    assert in_rollover_window(5) is True
    assert in_rollover_window(6) is False
    assert in_rollover_window(None) is False
