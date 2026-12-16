"""Single-operator authentication for the UI.

- password: scrypt hash stored in ``UI_PASSWORD_HASH`` (stdlib, no native deps)
- session: HMAC-signed cookie carrying subject, expiry and CSRF token
- login throttling: in-memory per-IP failure window

CLI:
    python -m services.ui.auth hash-password   # prints UI_PASSWORD_HASH=...
    python -m services.ui.auth gen-secret      # prints UI_SESSION_SECRET=...
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import secrets
import threading
import time
from collections import deque
from dataclasses import dataclass

from lib.logging_util import get_logger

logger = get_logger("ui-auth")

SCRYPT_N = 1 << 14
SCRYPT_R = 8
SCRYPT_P = 1
SCRYPT_DKLEN = 32

MAX_LOGIN_FAILURES = 5
LOGIN_WINDOW_S = 300.0


class AuthUnavailable(RuntimeError):
    """UI auth is not configured (missing password hash or session secret)."""


def _b64e(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _b64d(value: str) -> bytes:
    return base64.urlsafe_b64decode(value + "=" * (-len(value) % 4))


def hash_password(password: str) -> str:
    if not password:
        raise ValueError("password must not be empty")
    salt = secrets.token_bytes(16)
    digest = hashlib.scrypt(
        password.encode("utf-8"), salt=salt, n=SCRYPT_N, r=SCRYPT_R, p=SCRYPT_P,
        dklen=SCRYPT_DKLEN,
    )
    return "$".join(["scrypt", str(SCRYPT_N), str(SCRYPT_R), str(SCRYPT_P),
                     _b64e(salt), _b64e(digest)])


def verify_password(password: str, stored: str) -> bool:
    if not password or not stored:
        return False
    try:
        scheme, n, r, p, salt_b64, hash_b64 = stored.split("$")
        if scheme != "scrypt":
            return False
        expected = _b64d(hash_b64)
        actual = hashlib.scrypt(
            password.encode("utf-8"), salt=_b64d(salt_b64),
            n=int(n), r=int(r), p=int(p), dklen=len(expected),
        )
    except (ValueError, TypeError) as exc:
        logger.debug("[ui-auth] malformed password hash: %s", exc)
        return False
    return hmac.compare_digest(actual, expected)


@dataclass(frozen=True)
class Session:
    subject: str
    csrf: str
    exp: int


def create_session_token(secret: str, subject: str = "operator",
                         ttl_s: int = 12 * 3600, now: float | None = None) -> tuple[str, Session]:
    if not secret:
        raise AuthUnavailable("UI_SESSION_SECRET is not configured")
    exp = int(now if now is not None else time.time()) + int(ttl_s)
    session = Session(subject=subject, csrf=secrets.token_urlsafe(24), exp=exp)
    payload = {"sub": subject, "exp": exp, "csrf": session.csrf,
               "jti": secrets.token_urlsafe(8)}
    body = _b64e(json.dumps(payload, separators=(",", ":")).encode("utf-8"))
    sig = _b64e(hmac.new(secret.encode("utf-8"), body.encode("ascii"), hashlib.sha256).digest())
    return f"{body}.{sig}", session


def verify_session_token(secret: str, token: str,
                         now: float | None = None) -> Session | None:
    if not secret or not token or "." not in token:
        return None
    body, sig = token.rsplit(".", 1)
    expected = _b64e(hmac.new(secret.encode("utf-8"), body.encode("ascii"), hashlib.sha256).digest())
    if not hmac.compare_digest(sig, expected):
        return None
    try:
        payload = json.loads(_b64d(body))
    except (ValueError, TypeError) as exc:
        logger.debug("[ui-auth] bad session payload: %s", exc)
        return None
    exp = payload.get("exp")
    if not isinstance(exp, int) or exp <= int(now if now is not None else time.time()):
        return None
    return Session(subject=str(payload.get("sub", "operator")),
                   csrf=str(payload.get("csrf", "")), exp=exp)


class LoginThrottle:
    """Allow at most MAX_LOGIN_FAILURES failures per IP inside LOGIN_WINDOW_S."""

    def __init__(self, max_failures: int = MAX_LOGIN_FAILURES,
                 window_s: float = LOGIN_WINDOW_S):
        self._max = max_failures
        self._window = window_s
        self._fails: dict[str, deque[float]] = {}
        self._lock = threading.Lock()

    def _trim(self, ip: str, now: float) -> deque[float]:
        q = self._fails.setdefault(ip, deque())
        while q and now - q[0] > self._window:
            q.popleft()
        return q

    def retry_after(self, ip: str, now: float | None = None) -> float | None:
        now = now if now is not None else time.monotonic()
        with self._lock:
            q = self._trim(ip, now)
            if len(q) < self._max:
                return None
            return max(0.0, self._window - (now - q[0]))

    def record_failure(self, ip: str, now: float | None = None) -> None:
        now = now if now is not None else time.monotonic()
        with self._lock:
            self._trim(ip, now).append(now)

    def reset(self, ip: str) -> None:
        with self._lock:
            self._fails.pop(ip, None)


def _cli() -> int:
    import argparse
    import getpass

    parser = argparse.ArgumentParser(description="UI auth helpers")
    parser.add_argument("command", choices=["hash-password", "gen-secret"])
    args = parser.parse_args()
    if args.command == "hash-password":
        pw = getpass.getpass("UI password: ")
        again = getpass.getpass("Repeat: ")
        if pw != again or not pw:
            print("passwords do not match or empty")
            return 1
        print(f"UI_PASSWORD_HASH='{hash_password(pw)}'")
        return 0
    print(f"UI_SESSION_SECRET='{secrets.token_urlsafe(48)}'")
    return 0


if __name__ == "__main__":
    raise SystemExit(_cli())
