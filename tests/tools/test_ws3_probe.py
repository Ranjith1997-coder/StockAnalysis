"""WS3 connection probe: accepts on_connect, reports refusals, closes the socket."""
from __future__ import annotations

from scripts.ws3_probe import probe


class _FakeTicker:
    def __init__(self, api_key, username, enctoken, root=None):
        self.closed = False

    def connect(self, threaded=True):
        # fire on_connect asynchronously like the real ticker
        import threading
        threading.Timer(0.01, lambda: self.on_connect(self, {"ok": True})).start()

    def close(self):
        self.closed = True


class _RefusingTicker(_FakeTicker):
    def connect(self, threaded=True):
        import threading
        threading.Timer(0.01, lambda: self.on_error(self, 0, "forbidden")).start()


def test_probe_detects_accepted_third_socket():
    ok, events = probe("user", "tok", timeout=2.0, ticker_factory=_FakeTicker)
    assert ok is True and "connect" in events


def test_probe_reports_refusal_and_closes():
    ok, events = probe("user", "tok", timeout=0.2, ticker_factory=_RefusingTicker)
    assert ok is False and events.get("error") == (0, "forbidden")
