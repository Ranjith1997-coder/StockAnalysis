"""UI-2: versioned weights config store, scoring overrides, shadow, preview."""
from __future__ import annotations

import json
from datetime import datetime
from zoneinfo import ZoneInfo

import pandas as pd
import pytest

import common.constants as constants
from common import scoring
from lib import config_store
from services.ui.settings import Settings
from services.ui.weights_preview import preview_draft
from tests.services.ui_fakes import FakeRedis

IST = ZoneInfo("Asia/Kolkata")
NOW = datetime(2026, 12, 17, 21, 0, tzinfo=IST)


def _doc(**weights):
    doc = config_store.default_weights_doc()
    doc["weights"].update(weights)
    return doc


def test_defaults_validate_and_reserved_zero_enforced():
    cleaned = config_store.validate_weights_doc(config_store.default_weights_doc())
    assert cleaned["weights"]["RSI"] == constants.ANALYSIS_WEIGHTS["RSI"]
    assert cleaned["thresholds"]["MIN_NOTIFICATION_SCORE"] == constants.MIN_NOTIFICATION_SCORE
    with pytest.raises(config_store.ConfigError):
        config_store.validate_weights_doc(_doc(NO_SUCH_KEY=10))
    with pytest.raises(config_store.ConfigError):
        config_store.validate_weights_doc(_doc(RSI=41))
    with pytest.raises(config_store.ConfigError):
        config_store.validate_weights_doc(_doc(RSI=-1))
    with pytest.raises(config_store.ConfigError):
        config_store.validate_weights_doc(_doc(RANGE_BOUND_SETUP=5))
    bad = config_store.default_weights_doc()
    bad["thresholds"]["NOTIFICATION_PRIORITY"] = {"LOW": 50, "MEDIUM": 40, "HIGH": 90, "CRITICAL": 130}
    with pytest.raises(config_store.ConfigError):
        config_store.validate_weights_doc(bad)
    bad2 = config_store.default_weights_doc()
    bad2["thresholds"]["SIGNAL_ALIGNMENT_BONUS"]["ALL_BULLISH"] = 9
    with pytest.raises(config_store.ConfigError):
        config_store.validate_weights_doc(bad2)


def test_drafts_activate_rollback_shadow_and_versions(tmp_path):
    redis = FakeRedis()
    draft = config_store.create_draft(redis, user="op", reason="test")
    assert draft["base_version"] == 0 and draft["draft_id"]
    doc = dict(draft["doc"])
    doc["weights"]["RSI"] = 25
    updated = config_store.update_draft(redis, draft["draft_id"], doc, reason="rsi 25")
    assert updated["doc"]["weights"]["RSI"] == 25
    assert len(config_store.list_drafts(redis)) == 1

    with pytest.raises(config_store.ConfigError):
        config_store.activate_draft(redis, draft["draft_id"], reason="")
    active = config_store.activate_draft(redis, draft["draft_id"], user="op",
                                         reason="tune rsi", app_dir=tmp_path)
    assert active["version"] == 1 and active["doc"]["weights"]["RSI"] == 25
    assert (tmp_path / "configs" / "runtime" / "weights.yaml").exists()
    assert config_store.list_drafts(redis) == []

    # second version and rollback to v1
    d2 = config_store.create_draft(redis, user="op")
    doc2 = dict(d2["doc"])
    doc2["weights"]["RSI"] = 30
    config_store.update_draft(redis, d2["draft_id"], doc2)
    active2 = config_store.activate_draft(redis, d2["draft_id"], user="op", reason="rsi 30")
    assert active2["version"] == 2 and active2["parent_version"] == 1
    rolled = config_store.rollback(redis, 1, user="op", reason="revert", app_dir=tmp_path)
    assert rolled["version"] == 3 and rolled["doc"]["weights"]["RSI"] == 25
    assert rolled["parent_version"] == 1
    versions = config_store.list_versions(redis)
    assert [v["version"] for v in versions] == [3, 2, 1]
    assert config_store.get_version(redis, 1)["doc"]["weights"]["RSI"] == 25
    assert config_store.get_version(redis, 99) is None

    # shadow from draft, acks, discard
    d3 = config_store.create_draft(redis, user="op")
    shadow = config_store.set_shadow(redis, draft_id=d3["draft_id"], user="op")
    assert shadow["source_version"] == 3 and shadow["source_draft"] == d3["draft_id"]
    config_store.ack(redis, "weights", 3, "analysis-engine")
    assert config_store.get_acks(redis)["analysis-engine"] == 3
    config_store.clear_shadow(redis)
    assert redis.get("config:weights:shadow") is None
    assert config_store.discard_draft(redis, d3["draft_id"]) is True
    with pytest.raises(config_store.ConfigError):
        config_store.get_draft(redis, "missing")


def test_diff_docs():
    a = config_store.default_weights_doc()
    b = config_store.default_weights_doc()
    b["weights"]["RSI"] = 20
    b["thresholds"]["MIN_NOTIFICATION_SCORE"] = 120
    diff = config_store.diff_docs(a, b)
    assert diff["weights.RSI"] == {"from": a["weights"]["RSI"], "to": 20}
    assert diff["thresholds.MIN_NOTIFICATION_SCORE"]["to"] == 120
    assert "weights.MACD" not in diff


def _analysis(rsi_count=1):
    return {"BULLISH": {"RSI": {}, "MACD": {}}, "BEARISH": {}, "NEUTRAL": {"OI_WALL": {}}}


def test_scoring_uses_active_weights_thresholds_and_shadow(monkeypatch):
    base = scoring.calculate_score(_analysis(), doc=config_store.default_weights_doc(), include_shadow=False)
    assert base.weights_version == 0 and base.shadow is None
    active_doc = _doc(RSI=30)
    active_doc["thresholds"]["NOTIFICATION_PRIORITY"]["HIGH"] = 80
    monkeypatch.setattr(config_store, "get_active_doc",
                        lambda domain="weights": {"version": 4, "doc": active_doc})
    shadow_doc = _doc(RSI=5)
    monkeypatch.setattr(config_store, "get_shadow_doc",
                        lambda domain="weights": {"doc": shadow_doc, "source_version": 4})
    res = scoring.calculate_score(_analysis())
    assert res.weights_version == 4
    assert res.breakdown["BULLISH:RSI"] == 30
    assert res.shadow is not None
    assert res.shadow["total_score"] < res.total_score
    assert res.shadow["source_version"] == 4

    # should_notify honours MIN_NOTIFICATION_SCORE override
    active_doc["thresholds"]["MIN_NOTIFICATION_SCORE"] = 10
    monkeypatch.setattr(config_store, "get_active_doc",
                        lambda domain="weights": {"version": 4, "doc": active_doc})
    analysis = _analysis()
    ok, _ = scoring.should_notify(analysis, min_priority=scoring.NotificationPriority.LOW)
    assert ok is True


def test_preview_rescores_stored_analyses(tmp_path):
    settings = Settings(data_dir=tmp_path / "data")
    folder = settings.data_dir / "analysis_history" / "BANKNIFTY" / "2026-12-17"
    folder.mkdir(parents=True)
    analysis = {"BULLISH": {"RSI": {}, "MACD": {}}, "BEARISH": {}, "NEUTRAL": {}}
    pd.DataFrame([{
        "ts": "2026-12-17T10:00:00", "symbol": "BANKNIFTY", "mode": "intraday",
        "result": "SUCCESS", "analysis_json": json.dumps(analysis),
        "score_result_json": "{}", "cycle_id": "c1", "job_id": "j1",
    }]).to_parquet(folder / "1000.parquet", index=False)
    active = config_store.default_weights_doc()
    draft = _doc(RSI=40, MACD=40)
    draft["thresholds"]["MIN_NOTIFICATION_SCORE"] = 80
    report = preview_draft(settings, draft, sessions=3, active_doc=active, active_version=0)
    assert report["samples"] == 1 and report["files"] == 1
    assert report["active_alerts"] == 0 and report["draft_alerts"] == 1
    assert report["changed_scores"] == 1 and report["changed_alerts"] == 1
    assert report["draft_mean_score"] > report["active_mean_score"]
    assert "weights.RSI" in report["deltas"]
    assert report["top_changes"][0]["draft_alert"] is True
