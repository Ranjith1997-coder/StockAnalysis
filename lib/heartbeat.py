"""External dead-man heartbeat (OPS-3).

Services ping an external monitor (healthchecks.io or compatible) from their
own loop. If the process or host dies, pings stop and the monitor alerts; an
in-process check cannot detect that.
"""
from __future__ import annotations

import os
import urllib.request

from lib.logging_util import get_logger

logger = get_logger("heartbeat")


def ping(url: str | None = None, timeout: float = 2.0) -> bool:
    """GET the ping URL; never raises (a heartbeat must not break the caller)."""
    target = url or os.environ.get("HEALTHCHECK_PING_URL", "")
    if not target:
        return False
    try:
        with urllib.request.urlopen(target, timeout=timeout) as resp:
            return 200 <= getattr(resp, "status", 200) < 300
    except Exception as exc:
        logger.debug("[heartbeat] ping failed: %s", exc)
        return False
