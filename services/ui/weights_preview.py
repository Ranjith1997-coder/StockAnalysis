"""Preview a weights draft: re-score stored analysis snapshots without touching live state."""
from __future__ import annotations

import json
from pathlib import Path
from zoneinfo import ZoneInfo

import pandas as pd

import common.constants as constant
from common.scoring import calculate_score
from lib import config_store
from lib.logging_util import get_logger

logger = get_logger("ui-weights-preview")
IST = ZoneInfo("Asia/Kolkata")
_PRIORITY_RANK = {"NONE": 0, "LOW": 1, "MEDIUM": 2, "HIGH": 3, "CRITICAL": 4}
SCHEMA_VERSION = 1


def _would_notify(analysis: dict, score_result, mode: str, thresholds: dict) -> bool:
    if analysis.get("PRIORITY_OVERRIDE") is not None:
        return True
    key = "MIN_NOTIFICATION_SCORE_POSITIONAL" if mode == "positional" else "MIN_NOTIFICATION_SCORE"
    try:
        min_score = float(thresholds.get(key, constant.MIN_NOTIFICATION_SCORE))
    except (TypeError, ValueError):
        min_score = float(constant.MIN_NOTIFICATION_SCORE)
    if score_result.total_score < min_score:
        return False
    if score_result.dominant_sentiment != "NEUTRAL" and score_result.confidence_pct < 65.0:
        return False
    return _PRIORITY_RANK.get(score_result.priority.name, 0) >= _PRIORITY_RANK["MEDIUM"]


def _effective_thresholds(doc: dict) -> dict:
    th = (doc.get("thresholds") or {})
    return {
        "MIN_NOTIFICATION_SCORE": th.get("MIN_NOTIFICATION_SCORE", constant.MIN_NOTIFICATION_SCORE),
        "MIN_NOTIFICATION_SCORE_POSITIONAL": th.get(
            "MIN_NOTIFICATION_SCORE_POSITIONAL", constant.MIN_NOTIFICATION_SCORE_POSITIONAL),
    }


def _load_samples(settings, sessions: int, max_samples: int) -> tuple[list[dict], int]:
    root = Path(settings.data_dir) / "analysis_history"
    files = []
    for symbol in constant.LIVE_OPTIONS_INDICES:
        symdir = root / symbol
        if not symdir.is_dir():
            continue
        days = sorted((d for d in symdir.iterdir() if d.is_dir()),
                      key=lambda p: p.name, reverse=True)[:sessions]
        for day in days:
            files.extend(sorted(day.glob("*.parquet")))
    rows: list[dict] = []
    for file in files:
        try:
            frame = pd.read_parquet(file, columns=["ts", "symbol", "mode", "result", "analysis_json"])
        except Exception:
            try:
                frame = pd.read_parquet(file)
            except Exception as exc2:
                logger.debug("[weights-preview] unreadable %s: %s", file, exc2)
                continue
        if "analysis_json" not in frame.columns:
            continue
        for rec in frame.to_dict("records"):
            if rec.get("result") != "SUCCESS":
                continue
            raw = rec.get("analysis_json")
            if not raw or raw == "{}":
                continue
            try:
                analysis = json.loads(raw)
            except (ValueError, TypeError) as exc:
                logger.debug("[weights-preview] bad analysis_json in %s: %s", file, exc)
                continue
            if not isinstance(analysis, dict):
                continue
            rows.append({"ts": str(rec.get("ts")), "symbol": rec.get("symbol"),
                         "mode": rec.get("mode") or "intraday", "analysis": analysis})
    rows.sort(key=lambda r: r["ts"])
    if len(rows) > max_samples:
        rows = rows[-max_samples:]
    return rows, len(files)


def preview_draft(settings, draft_doc: dict, *, sessions: int = 3,
                  max_samples: int = 2000, active_doc: dict | None = None,
                  active_version: int = 0) -> dict:
    """Re-score the most recent stored analyses with active vs draft weights."""
    cleaned = config_store.validate_weights_doc(draft_doc)
    if active_doc is None:
        record = config_store.get_active_doc("weights")
        active_doc = (record or {}).get("doc") or config_store.default_weights_doc()
        active_version = int((record or {}).get("version") or 0)
    sessions = max(1, min(int(sessions), 10))
    max_samples = max(100, min(int(max_samples), 5000))
    rows, file_count = _load_samples(settings, sessions, max_samples)

    active_th = _effective_thresholds(active_doc)
    draft_th = _effective_thresholds(cleaned)
    active_alerts = draft_alerts = changed_scores = changed_alerts = 0
    active_sum = draft_sum = 0.0
    top: list[dict] = []
    scored = 0
    for row in rows:
        analysis = row["analysis"]
        try:
            a_res = calculate_score(analysis, doc=active_doc, include_shadow=False)
            d_res = calculate_score(analysis, doc=cleaned, include_shadow=False)
        except Exception as exc:
            logger.debug("[weights-preview] scoring failed for %s: %s", row.get("symbol"), exc)
            continue
        scored += 1
        a_alert = _would_notify(analysis, a_res, row["mode"], active_th)
        d_alert = _would_notify(analysis, d_res, row["mode"], draft_th)
        active_alerts += int(a_alert)
        draft_alerts += int(d_alert)
        active_sum += a_res.total_score
        draft_sum += d_res.total_score
        delta = round(d_res.total_score - a_res.total_score, 2)
        if delta != 0:
            changed_scores += 1
        if a_alert != d_alert:
            changed_alerts += 1
        top.append({
            "ts": row["ts"], "symbol": row["symbol"], "mode": row["mode"],
            "active_score": a_res.total_score, "draft_score": d_res.total_score,
            "delta": delta, "active_priority": a_res.priority.name,
            "draft_priority": d_res.priority.name,
            "active_alert": a_alert, "draft_alert": d_alert,
        })
    top.sort(key=lambda item: (abs(item["delta"]), item["active_alert"] != item["draft_alert"]),
             reverse=True)
    return {
        "schema_version": SCHEMA_VERSION,
        "sessions": sessions, "files": file_count, "samples": scored,
        "active_version": int(active_version),
        "active_alerts": active_alerts, "draft_alerts": draft_alerts,
        "changed_alerts": changed_alerts, "changed_scores": changed_scores,
        "active_mean_score": round(active_sum / scored, 2) if scored else 0.0,
        "draft_mean_score": round(draft_sum / scored, 2) if scored else 0.0,
        "deltas": config_store.diff_docs(active_doc, cleaned),
        "top_changes": top[:20],
    }
