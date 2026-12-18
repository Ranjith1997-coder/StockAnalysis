"""WS3 feasibility probe: can this enctoken hold a THIRD concurrent KiteTicker?

The design (docs/ws-capacity-design.md §5) gates a third options websocket on
proving the web login allows three simultaneous connections. This probe opens
one bare ticker (no token subscriptions), waits for on_connect, then closes.
Run it AFTER market hours or from a non-critical host; it does not disturb the
two production sockets.

    python -m scripts.ws3_probe
    python -m scripts.ws3_probe --redis-url redis://localhost:6379 --timeout 12
"""
from __future__ import annotations

import argparse
import os
import threading
import time

from lib.logging_util import get_logger

logger = get_logger("ws3_probe")

AUTH_HASH = "auth:zerodha"
ROOT = "wss://ws.zerodha.com"
API_KEY = "kitefront"


def probe(username: str, enctoken: str, timeout: float = 12.0,
          ticker_factory=None) -> tuple[bool, dict]:
    """Open a third ticker with no subscriptions; return (connected, events)."""
    if ticker_factory is None:
        from lib.zerodha.zerodha_ticker import KiteTicker
        ticker_factory = KiteTicker
    events: dict = {}
    connected = threading.Event()
    kt = ticker_factory(API_KEY, username, enctoken, root=ROOT)

    def on_connect(ws, response):
        events.setdefault("connect", str(response)[:200])
        connected.set()

    def on_error(ws, code, reason):
        events.setdefault("error", (code, str(reason)))

    def on_close(ws, code, reason):
        events.setdefault("close", (code, str(reason)))

    kt.on_connect = on_connect
    kt.on_error = on_error
    kt.on_close = on_close
    try:
        kt.connect(threaded=True)
        ok = connected.wait(timeout)
    finally:
        try:
            kt.close()
        except Exception as exc:
            logger.debug("[ws3-probe] close failed: %s", exc)
    return ok, events


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--redis-url", default=os.environ.get("REDIS_URL", "redis://localhost:6379"))
    parser.add_argument(
        "--username",
        default=os.environ.get("ZERODHA_USER") or os.environ.get("ZERODHA_USERNAME", ""),
    )
    parser.add_argument("--timeout", type=float, default=12.0)
    args = parser.parse_args(argv)

    import redis

    client = redis.from_url(args.redis_url, decode_responses=True)
    enctoken = client.hget(AUTH_HASH, "enctoken")
    username = args.username or client.hget(AUTH_HASH, "username") or ""
    if not enctoken or not username:
        print(f"[ws3-probe] missing credentials (enctoken={'yes' if enctoken else 'no'}, "
              f"username={'yes' if username else 'no'})")
        return 2
    started = time.time()
    ok, events = probe(username, enctoken, timeout=args.timeout)
    print(f"[ws3-probe] connected={ok} in {time.time() - started:.1f}s events={events}")
    print("[ws3-probe] result: " + ("3rd socket ACCEPTED — WS3 is buildable (flag-gated)"
                                    if ok else "3rd socket REFUSED — wait for D8 (official API)"))
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
