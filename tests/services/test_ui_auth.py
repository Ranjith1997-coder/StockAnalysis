"""UI auth: scrypt passwords, signed sessions, login throttle."""
from __future__ import annotations

from services.ui.auth import (
    LoginThrottle,
    create_session_token,
    hash_password,
    verify_password,
    verify_session_token,
)


def test_scrypt_password_round_trip():
    stored = hash_password("correct horse")
    assert stored.startswith("scrypt$")
    assert verify_password("correct horse", stored) is True
    assert verify_password("wrong", stored) is False
    assert verify_password("", stored) is False


def test_malformed_hash_is_rejected():
    assert verify_password("x", "not-a-hash") is False
    assert verify_password("x", "scrypt$1$2$3$bad$bad") is False


def test_session_token_round_trip_and_tamper():
    token, session = create_session_token("secret-key", ttl_s=3600, now=1000.0)
    parsed = verify_session_token("secret-key", token, now=1100.0)
    assert parsed is not None
    assert parsed.subject == "operator"
    assert parsed.csrf == session.csrf
    assert verify_session_token("other-key", token, now=1100.0) is None
    assert verify_session_token("secret-key", token + "x", now=1100.0) is None
    assert verify_session_token("secret-key", token, now=5000.0) is None
    assert verify_session_token("secret-key", "", now=1100.0) is None


def test_login_throttle_blocks_after_failures_then_resets():
    throttle = LoginThrottle(max_failures=3, window_s=60.0)
    assert throttle.retry_after("1.2.3.4", now=100.0) is None
    for i in range(3):
        throttle.record_failure("1.2.3.4", now=100.0 + i)
    wait = throttle.retry_after("1.2.3.4", now=105.0)
    assert wait is not None and wait > 0
    assert throttle.retry_after("9.9.9.9", now=105.0) is None
    throttle.reset("1.2.3.4")
    assert throttle.retry_after("1.2.3.4", now=105.0) is None
    # window expiry clears old failures
    throttle.record_failure("5.5.5.5", now=100.0)
    assert throttle.retry_after("5.5.5.5", now=200.0) is None
