"""UI-2 weights API: drafts, preview, activate, shadow, rollback, audit."""
from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

from services.ui.auth import hash_password
from services.ui.main import create_app
from services.ui.settings import Settings
from tests.services.ui_fakes import FakeRedis

PASSWORD = "test-password"


def _make(tmp_path: Path):
    settings = Settings(data_dir=tmp_path / "data", static_dir=tmp_path / "static",
                        app_dir=tmp_path,
                        password_hash=hash_password(PASSWORD),
                        session_secret="unit-test-session-secret-0123456789abcdef",
                        cookie_secure=False)
    client = TestClient(create_app(settings=settings, redis=FakeRedis()))
    assert client.post("/api/v1/auth/login", json={"password": PASSWORD}).status_code == 200
    csrf = client.get("/api/v1/auth/session").json()["csrf"]
    return client, csrf, settings


def _required_confirm() -> str:
    from services.ui.read_models import session_state
    return "ACTIVATE NOW" if session_state().get("phase") == "open" else "ACTIVATE"


def test_weights_draft_preview_activate_rollback_flow(tmp_path):
    client, csrf, settings = _make(tmp_path)
    headers = {"X-CSRF-Token": csrf}

    state = client.get("/api/v1/config/weights").json()
    assert state["active"] is None and state["domain"] == "weights"
    assert "RANGE_BOUND_SETUP" in state["schema"]["reserved_zero"]
    assert "RSI" in state["schema"]["groups"].get("technical", []) or \
        any("RSI" in v for v in state["schema"]["groups"].values())
    assert state["defaults"]["weights"]["RSI"] > 0

    assert client.post("/api/v1/config/weights/drafts", json={}).status_code == 403
    created = client.post("/api/v1/config/weights/drafts", headers=headers,
                          json={"reason": "tune"})
    assert created.status_code == 200
    draft = created.json()
    draft_id = draft["draft_id"]
    assert draft["base_version"] == 0

    doc = draft["doc"]
    doc["weights"]["RSI"] = 25
    put = client.put(f"/api/v1/config/weights/drafts/{draft_id}", headers=headers,
                     json={"doc": doc, "reason": "rsi 25"})
    assert put.status_code == 200 and put.json()["doc"]["weights"]["RSI"] == 25
    bad = dict(doc)
    bad["weights"] = {**doc["weights"], "NO_SUCH": 5}
    assert client.put(f"/api/v1/config/weights/drafts/{draft_id}", headers=headers,
                      json={"doc": bad}).status_code == 422

    preview = client.post(f"/api/v1/config/weights/drafts/{draft_id}/preview",
                          headers=headers, json={"sessions": 3})
    assert preview.status_code == 200 and preview.json()["samples"] == 0
    assert preview.json()["deltas"]["weights.RSI"]["to"] == 25

    expected = _required_confirm()
    wrong = "ACTIVATE" if expected != "ACTIVATE" else "ACTIVATE NOW"
    assert client.post(f"/api/v1/config/weights/drafts/{draft_id}/activate", headers=headers,
                       json={"reason": "rsi", "confirm": wrong}).status_code == 422
    activated = client.post(f"/api/v1/config/weights/drafts/{draft_id}/activate",
                            headers=headers, json={"reason": "raise rsi", "confirm": expected})
    assert activated.status_code == 200
    active = activated.json()["active"]
    assert active["version"] == 1 and active["doc"]["weights"]["RSI"] == 25
    assert activated.json()["changed"]["weights.RSI"]["to"] == 25
    assert (tmp_path / "configs" / "runtime" / "weights.yaml").exists()
    assert client.get("/api/v1/config/weights/drafts/missing").status_code == 404

    # shadow from a new draft, then a second version + rollback
    d2 = client.post("/api/v1/config/weights/drafts", headers=headers, json={}).json()
    doc2 = d2["doc"]
    doc2["weights"]["RSI"] = 30
    client.put(f"/api/v1/config/weights/drafts/{d2['draft_id']}", headers=headers,
               json={"doc": doc2})
    shadow = client.post("/api/v1/config/weights/shadow", headers=headers,
                         json={"draft_id": d2["draft_id"]})
    assert shadow.status_code == 200 and shadow.json()["shadow"]["source_draft"] == d2["draft_id"]
    shadow_clear = client.delete("/api/v1/config/weights/shadow", headers=headers)
    assert shadow_clear.status_code == 200 and shadow_clear.json()["ok"] is True

    act2 = client.post(f"/api/v1/config/weights/drafts/{d2['draft_id']}/activate",
                       headers=headers, json={"reason": "rsi 30", "confirm": expected})
    assert act2.status_code == 200 and act2.json()["active"]["version"] == 2
    rolled = client.post("/api/v1/config/weights/rollback", headers=headers,
                         json={"version": 1, "reason": "revert", "confirm": expected})
    assert rolled.status_code == 200
    assert rolled.json()["active"]["version"] == 3
    assert rolled.json()["active"]["doc"]["weights"]["RSI"] == 25

    versions = client.get("/api/v1/config/weights").json()["versions"]
    assert [v["version"] for v in versions] == [3, 2, 1]
    v1 = client.get("/api/v1/config/weights/versions/1")
    assert v1.status_code == 200 and v1.json()["doc"]["weights"]["RSI"] == 25
    assert client.get("/api/v1/config/weights/versions/99").status_code == 404

    audit = client.get("/api/v1/audit?limit=50").json()["items"]
    actions = [a["action"] for a in audit]
    assert "weights_activate" in actions and "weights_rollback" in actions
    assert "weights_shadow" in actions and "weights_shadow_clear" in actions
