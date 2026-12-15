from __future__ import annotations

from unittest.mock import patch

from lib.zerodha.zerodha_analysis import ZerodhaTickerManager

_SHARED = "lib.zerodha.zerodha_analysis.shared"


class FakeTicker:
    def __init__(self, manager, connected_attr, on_connect=None):
        self.manager = manager
        self.connected_attr = connected_attr
        self.on_connect = on_connect
        self.subscribed_tokens = set()
        self.closed = False
        self.fail = False

    def connect(self, threaded=True):
        if self.fail:
            raise RuntimeError("connect failed")
        setattr(self.manager, self.connected_attr, True)

    def close(self):
        self.closed = True

    def stop_retry(self):
        pass


def manager():
    with patch("lib.zerodha.zerodha_analysis.KiteTicker"):
        return ZerodhaTickerManager("user", "pass", "enctoken")


def test_ws2_reconnect_leaves_processor_and_queue_alone():
    mgr = manager()
    old = FakeTicker(mgr, "_options_connected")
    mgr._kt_options = old
    new = FakeTicker(mgr, "_options_connected")

    with (
        patch.object(
            mgr,
            "_init_kite_ticker_options",
            side_effect=lambda: setattr(mgr, "_kt_options", new),
        ),
        patch.object(mgr, "stop_tick_processor") as stop,
    ):
        assert mgr.force_reconnect_ws2("test") is True

    stop.assert_not_called()
    assert old.closed is True
    assert mgr._kt_options is new
    assert mgr.options_connected is True
    assert mgr._ws_reconnect_counts["ws2"] == 1


def test_ws1_reconnect_stops_processor_and_replaces_base():
    mgr = manager()
    old = FakeTicker(mgr, "_base_connected")
    mgr._kt_base = old
    new = FakeTicker(mgr, "_base_connected")

    with (
        patch.object(
            mgr,
            "_init_kite_ticker_base",
            side_effect=lambda: setattr(mgr, "_kt_base", new),
        ),
        patch.object(mgr, "stop_tick_processor") as stop,
    ):
        assert mgr.force_reconnect_ws1("test") is True

    stop.assert_called_once()
    assert old.closed is True
    assert mgr.connected is True
    assert mgr._ws_reconnect_counts["ws1"] == 1


def test_update_enctoken_sets_flag_only_after_connect():
    mgr = manager()
    base = FakeTicker(mgr, "_base_connected")
    options = FakeTicker(mgr, "_options_connected")
    mgr.live_options_engine = object()

    with (
        patch.object(
            mgr,
            "_init_kite_ticker_base",
            side_effect=lambda: setattr(mgr, "_kt_base", base),
        ),
        patch.object(
            mgr,
            "_init_kite_ticker_options",
            side_effect=lambda: setattr(mgr, "_kt_options", options),
        ),
        patch.object(mgr, "stop_tick_processor"),
        patch.object(mgr, "_needs_options_ws", return_value=True),
        patch(_SHARED),
    ):
        assert mgr.update_enctoken("new-token") is True

    assert mgr.encToken == "new-token"
    assert mgr.is_enctoken_updated is True
    assert mgr._refresh_in_progress is False


def test_update_enctoken_failure_does_not_claim_success():
    mgr = manager()
    base = FakeTicker(mgr, "_base_connected")
    base.fail = True

    with (
        patch.object(
            mgr,
            "_init_kite_ticker_base",
            side_effect=lambda: setattr(mgr, "_kt_base", base),
        ),
        patch.object(mgr, "_init_kite_ticker_options"),
        patch.object(mgr, "stop_tick_processor"),
        patch.object(mgr, "_needs_options_ws", return_value=False),
        patch(_SHARED),
    ):
        assert mgr.update_enctoken("new-token") is False

    assert mgr.is_enctoken_updated is False


def test_reconnect_is_skipped_while_refresh_runs():
    mgr = manager()
    mgr._refresh_in_progress = True
    with patch.object(mgr, "_init_kite_ticker_base") as init:
        assert mgr.force_reconnect_ws1("test") is False
    init.assert_not_called()


def test_socket_timestamps_are_per_socket(patched_app_ctx):
    mgr = manager()
    with patch(_SHARED) as mock_shared:
        mock_shared.app_ctx = patched_app_ctx
        mgr._ingest_ticks("ws1", [{"instrument_token": 1}])
        mgr._ingest_ticks("ws2", [{"instrument_token": 2}, {"instrument_token": 3}])

    assert patched_app_ctx.last_equity_tick_time > 0
    assert (
        patched_app_ctx.last_options_tick_time >= patched_app_ctx.last_equity_tick_time
    )
    health = mgr.socket_health()
    assert health["ws1"]["ticks"] == 1
    assert health["ws2"]["ticks"] == 2
    assert health["ws1"]["last_tick"] > 0
    assert health["ws2"]["last_tick"] > 0


def test_socket_health_reports_options_expected_and_subs(patched_app_ctx):
    mgr = manager()
    mgr.live_options_engine = object()
    patched_app_ctx.options_source = "zerodha"
    ticker = FakeTicker(mgr, "_options_connected")
    ticker.subscribed_tokens = {1, 2, 3}
    mgr._kt_options = ticker
    with patch(_SHARED) as mock_shared:
        mock_shared.app_ctx = patched_app_ctx
        health = mgr.socket_health()
    assert health["ws2"]["expected"] is True
    assert health["ws2"]["subs"] == 3
    assert health["ws1"]["expected"] is True
