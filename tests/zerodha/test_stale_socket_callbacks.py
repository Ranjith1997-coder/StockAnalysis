"""Replaced sockets must not touch the new socket's state (reconnect race)."""
from __future__ import annotations

from unittest.mock import MagicMock, patch

from lib.zerodha.zerodha_analysis import ZerodhaTickerManager


def _mgr():
    with patch("lib.zerodha.zerodha_analysis.KiteTicker"):
        return ZerodhaTickerManager("user", "pass", "enctoken")


def test_retire_socket_detaches_all_handlers():
    mgr = _mgr()
    old = MagicMock()
    mgr._retire_socket(old)
    assert mgr._is_retired_socket(old)
    for attr in ("on_connect", "on_close", "on_error", "on_ticks",
                 "on_reconnect", "on_noreconnect"):
        getattr(old, attr)("x")   # must not raise / do anything


def test_retired_ws2_callbacks_are_ignored():
    mgr = _mgr()
    old = MagicMock()
    mgr._kt_options = old
    mgr._options_connected = True
    mgr._retire_socket(old)
    mgr.on_close_options(old, 1006, "closed")
    assert mgr._options_connected is True
    mgr.on_error_options(old, 1006, "error")
    mgr._options_connected = False
    mgr.on_connect_options(old, {})
    assert mgr._options_connected is False


def test_retired_ws1_callbacks_and_ticks_are_ignored():
    mgr = _mgr()
    old = MagicMock()
    mgr._kt_base = old
    mgr._base_connected = True
    mgr._retire_socket(old)
    with patch.object(mgr, "_ingest_ticks") as ingest, \
            patch.object(mgr, "signal_tick_processor_stop") as stop:
        mgr.on_ticks_ws1(old, [{"instrument_token": 1}])
        mgr.on_close_base(old, 1006, "closed")
        mgr.on_error_base(old, 1006, "error")
    ingest.assert_not_called()
    stop.assert_not_called()
    assert mgr._base_connected is True


def test_force_reconnect_ws2_retires_the_old_socket():
    mgr = _mgr()
    old = MagicMock()
    mgr._kt_options = old
    new = MagicMock()

    def fake_init():
        mgr._kt_options = new

    def fake_connect(threaded=True):
        mgr._options_connected = True

    new.connect.side_effect = fake_connect
    with patch.object(mgr, "_init_kite_ticker_options", side_effect=fake_init):
        assert mgr.force_reconnect_ws2("test") is True
    assert mgr._is_retired_socket(old)
    old.close.assert_called_once()
