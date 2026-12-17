"""UI API: auth flow, CSRF, paper config write + audit, read endpoints."""
from __future__ import annotations

import re
from pathlib import Path

from fastapi.testclient import TestClient

from services.ui.auth import hash_password
from services.ui.main import create_app
from services.ui.settings import Settings
from tests.services.ui_fakes import FakeRedis

PASSWORD = "test-password"


def _make(tmp_path: Path, redis: FakeRedis | None = None):
    settings = Settings(
        data_dir=tmp_path / "data",
        static_dir=tmp_path / "static",
        password_hash=hash_password(PASSWORD),
        session_secret="unit-test-session-secret-0123456789abcdef",
        cookie_secure=False,
        sse_interval_s=0.5,
    )
    redis = redis or FakeRedis()
    app = create_app(settings=settings, redis=redis)
    return TestClient(app), redis, settings


def _login(client: TestClient) -> dict:
    resp = client.post("/api/v1/auth/login", json={"password": PASSWORD})
    assert resp.status_code == 200, resp.text
    return resp.json()


def test_healthz_public_and_api_requires_auth(tmp_path):
    client, _, _ = _make(tmp_path)
    health = client.get("/healthz").json()
    assert health["status"] == "ok"
    assert health["commit"] and "version" in health
    assert client.get("/api/v1/overview").status_code == 401
    assert client.get("/api/v1/stream").status_code == 401


def test_login_failures_then_success_and_session(tmp_path):
    client, _, _ = _make(tmp_path)
    assert client.post("/api/v1/auth/login", json={"password": "nope"}).status_code == 401
    body = _login(client)
    assert body["ok"] is True and body["csrf"]
    sess = client.get("/api/v1/auth/session")
    assert sess.status_code == 200 and sess.json()["csrf"] == body["csrf"]
    assert client.get("/api/v1/overview").status_code == 200


def test_login_throttled_after_failures(tmp_path):
    client, _, _ = _make(tmp_path)
    for _ in range(5):
        assert client.post("/api/v1/auth/login", json={"password": "bad"}).status_code == 401
    blocked = client.post("/api/v1/auth/login", json={"password": PASSWORD})
    assert blocked.status_code == 429
    assert "Retry-After" in blocked.headers


def test_auth_unconfigured_fails_closed(tmp_path):
    settings = Settings(data_dir=tmp_path / "data", static_dir=tmp_path / "static",
                        password_hash="", session_secret="")
    client = TestClient(create_app(settings=settings, redis=FakeRedis()))
    assert client.post("/api/v1/auth/login", json={"password": "x"}).status_code == 503
    assert client.get("/api/v1/overview").status_code == 503


def test_put_paper_config_requires_csrf_and_audits(tmp_path):
    client, redis, settings = _make(tmp_path)
    body = _login(client)
    payload = {"key": "max_positions", "value": "8", "reason": "tighter risk"}

    no_csrf = client.put("/api/v1/config/paper", json=payload)
    assert no_csrf.status_code == 403

    ok = client.put("/api/v1/config/paper", json=payload,
                    headers={"X-CSRF-Token": body["csrf"]})
    assert ok.status_code == 200, ok.text
    assert ok.json()["value"] == 8
    assert redis.hget("paper:config", "max_positions") == "8"
    assert any(stream == "paper:commands" and fields.get("command") == "config_set"
               and fields.get("key") == "max_positions"
               for stream, fields in redis.streams)
    audit_file = settings.data_dir / "config_audit.jsonl"
    assert audit_file.exists()
    assert "max_positions" in audit_file.read_text()

    audit = client.get("/api/v1/audit")
    assert audit.status_code == 200 and audit.json()["items"][0]["action"] == "config_set"


def test_put_paper_config_validation(tmp_path):
    client, _, _ = _make(tmp_path)
    csrf = _login(client)["csrf"]
    headers = {"X-CSRF-Token": csrf}

    unknown = client.put("/api/v1/config/paper", headers=headers,
                         json={"key": "unknown_key", "value": "1", "reason": "x"})
    assert unknown.status_code == 422
    out_of_range = client.put("/api/v1/config/paper", headers=headers,
                              json={"key": "max_positions", "value": "99", "reason": "x"})
    assert out_of_range.status_code == 422
    no_reason = client.put("/api/v1/config/paper", headers=headers,
                           json={"key": "max_positions", "value": "5", "reason": "  "})
    assert no_reason.status_code == 422


def test_config_state_lists_schema_and_flags(tmp_path):
    client, redis, _ = _make(tmp_path)
    redis.hset("paper:config", mapping={"max_positions": "6", "risk_scale": "1.5"})
    _login(client)
    data = client.get("/api/v1/config/paper").json()
    assert data["values"] == {"max_positions": 6, "risk_scale": 1.5}
    assert data["schema"]["max_positions"] == {"type": "int", "min": 1, "max": 20}
    flag_keys = {f["key"] for f in data["flags"]}
    assert {"mark_policy", "pinn_mode", "settlement_mode"} <= flag_keys
    assert all(f["read_only"] for f in data["flags"])


def test_security_headers_and_logs_rejection(tmp_path):
    client, _, _ = _make(tmp_path)
    _login(client)
    resp = client.get("/api/v1/overview")
    assert resp.headers["x-frame-options"] == "DENY"
    assert "default-src 'self'" in resp.headers["content-security-policy"]
    assert client.get("/api/v1/logs/ssh.service").status_code == 404


def test_positions_trades_decisions_endpoints(tmp_path):
    client, _, _ = _make(tmp_path)
    _login(client)
    assert client.get("/api/v1/positions").json()["count"] == 0
    assert client.get("/api/v1/positions/nope").status_code == 404
    assert client.get("/api/v1/trades").json()["missing"] is True
    decisions = client.get("/api/v1/decisions?date=2026-12-16").json()
    assert decisions["missing"] is True
    assert client.get("/api/v1/decisions?date=not-a-date").status_code == 422
    assert client.get("/api/v1/rejections?date=2026-12-16").json()["total"] == 0
    ops = client.get("/api/v1/ops/state")
    assert ops.status_code == 200 and "capture" in ops.json()


def test_static_bundle_is_served(tmp_path):
    static_dir = Path(__file__).resolve().parents[2] / "services" / "ui" / "static"
    settings = Settings(
        data_dir=tmp_path / "data", static_dir=static_dir,
        password_hash=hash_password(PASSWORD),
        session_secret="unit-test-session-secret-0123456789abcdef",
        cookie_secure=False,
    )
    client = TestClient(create_app(settings=settings, redis=FakeRedis()))
    index = client.get("/")
    assert index.status_code == 200 and 'id="root"' in index.text
    match = re.search(r'src="(/assets/[^"]+\.js)"', index.text)
    assert match is not None
    assert client.get(match.group(1)).status_code == 200


def test_decision_detail_endpoint(tmp_path):
    import json
    import pandas as pd
    client, _, settings = _make(tmp_path)
    folder = settings.data_dir / "paper_decisions" / "2026-12-16"
    folder.mkdir(parents=True)
    detail = {"trace_version": 1, "decision_id": "d1", "outcome": "entry",
              "summary": "Entered IRON_CONDOR", "stages": []}
    pd.DataFrame([{"ts": "2026-12-16T10:00:00", "symbol": "NIFTY",
                   "strategy": "IRON_CONDOR", "action": "entry", "reason": "",
                   "decision_id": "d1", "detail_json": json.dumps(detail)}]).to_parquet(
        folder / "decisions.parquet", index=False)
    _login(client)
    resp = client.get("/api/v1/decisions/2026-12-16/d1")
    assert resp.status_code == 200
    assert resp.json()["detail"]["summary"] == "Entered IRON_CONDOR"
    assert client.get("/api/v1/decisions/2026-12-16/missing").status_code == 404
    assert client.get("/api/v1/decisions/bad-date/d1").status_code == 422
