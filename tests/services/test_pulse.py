"""Market pulse: SQLite store, Redis latest/publish, overview meta and API."""
from __future__ import annotations


from fastapi.testclient import TestClient

from lib.pulse import day_snapshots, get_snapshot, latest_meta, latest_snapshot, save_snapshot
from services.ui.auth import hash_password
from services.ui.main import create_app
from services.ui.settings import Settings
from tests.services.ui_fakes import FakeRedis


def _doc(ts, cycle, nifty=25660.2, chg=1.4, gainer="XYZ"):
    return {"ts": ts, "date": ts[:10], "cycle": cycle,
            "indices": [{"symbol": "NIFTY", "ltp": nifty, "chg_pct": 0.2, "expiry": "2026-12-22",
                         "dte": 5, "dq": "OK"}],
            "gainers": [{"symbol": gainer, "ltp": 412.5, "chg_pct": chg}],
            "losers": [{"symbol": "ABC", "ltp": 118.0, "chg_pct": -2.05}],
            "breadth": {"advances": 10, "declines": 5, "unchanged": 1},
            "commodities": [{"symbol": "USDINR", "price": 83.1, "chg_pct": 0.08}],
            "global": {"USA": [{"symbol": "SPX", "price": 6000.0, "chg_pct": 0.4}],
                       "Europe": [], "Asia": []},
            "paper": {"positions": 1, "unrealized": -10.0, "realized": 0.0, "margin_used": 50000.0}}


def test_pulse_store_and_redis(tmp_path):
    redis = FakeRedis()
    first = save_snapshot(_doc("2026-12-17T09:20:00+05:30", 1), redis=redis, data_dir=tmp_path)
    second = save_snapshot(_doc("2026-12-17T09:25:00+05:30", 2, nifty=25700.0, chg=2.2, gainer="NEW"),
                           redis=redis, data_dir=tmp_path)
    assert first["id"] == 1 and second["id"] == 2
    latest = latest_snapshot(tmp_path)
    assert latest["id"] == 2 and latest["indices"][0]["ltp"] == 25700.0
    assert latest_meta(tmp_path) == {"latest_id": 2, "ts": "2026-12-17T09:25:00+05:30",
                                     "date": "2026-12-17", "cycle": 2}
    day = day_snapshots(tmp_path, "2026-12-17")
    assert [s["id"] for s in day] == [1, 2]
    assert get_snapshot(tmp_path, 1)["gainers"][0]["symbol"] == "XYZ"
    assert get_snapshot(tmp_path, 99) is None
    assert day_snapshots(tmp_path, "2026-12-16") == []
    assert "data:pulse:latest" in redis.kv
    assert any(s == "pubsub:pulse:new" for s, _ in redis.streams)


def test_pulse_api_and_overview_meta(tmp_path):
    settings = Settings(data_dir=tmp_path / "data", static_dir=tmp_path / "static",
                        password_hash=hash_password("pw"),
                        session_secret="unit-test-session-secret-0123456789abcdef",
                        cookie_secure=False)
    client = TestClient(create_app(settings=settings, redis=FakeRedis()))
    assert client.post("/api/v1/auth/login", json={"password": "pw"}).status_code == 200
    assert client.get("/api/v1/pulse/latest").json()["present"] is False
    save_snapshot(_doc("2026-12-17T09:20:00+05:30", 1), data_dir=settings.data_dir)
    save_snapshot(_doc("2026-12-17T09:25:00+05:30", 2), data_dir=settings.data_dir)
    latest = client.get("/api/v1/pulse/latest").json()
    assert latest["present"] is True and latest["snapshot"]["id"] == 2
    day = client.get("/api/v1/pulse/day?date=2026-12-17").json()
    assert day["count"] == 2 and day["snapshots"][0]["cycle"] == 1
    assert client.get("/api/v1/pulse/snapshots/1").json()["cycle"] == 1
    assert client.get("/api/v1/pulse/snapshots/99").status_code == 404
    overview = client.get("/api/v1/overview").json()
    assert overview["pulse_meta"]["latest_id"] == 2
    assert overview["pulse_meta"]["cycle"] == 2
