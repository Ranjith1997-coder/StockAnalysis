"""StockAnalysis operator UI — FastAPI backend (UI-0).

Serves the prebuilt static bundle and a read-mostly JSON API over Redis,
parquet files, the SQLite ledger and whitelisted journald units. The only
writes in UI-0 are validated paper-config updates (``paper:commands``) and the
audit trail. Bind to localhost; expose with ``tailscale serve``.
"""
from __future__ import annotations

import asyncio
import hmac
import json
import os
from datetime import datetime

from lib import config_store
from zoneinfo import ZoneInfo
import sys
import threading
import time
from pathlib import Path

from fastapi import Depends, FastAPI, HTTPException, Query, Request, Response
from fastapi.responses import FileResponse, HTMLResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel
from starlette.concurrency import run_in_threadpool
from starlette.middleware.gzip import GZipMiddleware

from lib.logging_util import get_logger
from services.common.redis_proxy import RedisProxy
from services.common.version import BUILD_LABEL, GIT_COMMIT, GIT_DIRTY
from services.ui.audit import AuditLog
from services.ui.auth import (
    AuthUnavailable,
    LoginThrottle,
    Session,
    create_session_token,
    verify_password,
    verify_session_token,
)
from services.ui.weights_preview import preview_draft
from services.ui.config_service import (
    ActionValidationError,
    ConfigValidationError,
    paper_config_state,
    request_close,
    request_flatten,
    set_entry_gate,
    update_paper_config,
)
from lib.alerts import (
    ack_alerts,
    default_db_path as alerts_db_path,
    mark_all_read,
    mark_read,
    set_preferences as set_alert_preferences,
)
from services.ui.read_models import (
    build_snapshot,
    get_alert_stock,
    get_cockpit,
    get_alerts_activity,
    get_alerts_grouped,
    get_alerts_session,
    get_daily,
    get_daily_dates,
    get_sector_rotation_rrg,
    get_latest_signals,
    get_alerts,
    get_alerts_preferences,
    get_alerts_summary,
    get_decision_detail,
    get_decisions,
    get_lab_runs,
    get_logs,
    get_market_snapshot,
    get_live_global,
    get_market_intraday,
    get_ops_health,
    get_ops_state,
    get_overview,
    get_research_governance,
    get_upcoming_events_payload,
    get_pulse_day,
    get_pulse_latest,
    get_pulse_snapshot,
    get_positions,
    get_rejections,
    get_shadow_state,
    get_trades,
)
from services.ui.settings import Settings

logger = get_logger("ui")

CSP = (
    "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; "
    "connect-src 'self'; img-src 'self' data:; frame-ancestors 'none'; base-uri 'none'"
)


class LoginBody(BaseModel):
    password: str


class ConfigUpdateBody(BaseModel):
    key: str
    value: str | int | float
    reason: str = ""


class EntryGateBody(BaseModel):
    mode: str
    confirm: str
    reason: str = ""


class CloseBody(BaseModel):
    position_id: str
    confirm: str


class FlattenBody(BaseModel):
    confirm: str


class ReadAllBody(BaseModel):
    kind: str | None = None


class AckBody(BaseModel):
    ids: list[int] = []


class AlertPreferencesBody(BaseModel):
    updates: dict[str, str | int]


class DraftCreateBody(BaseModel):
    reason: str = ""


class DraftUpdateBody(BaseModel):
    doc: dict
    reason: str | None = None


class PreviewBody(BaseModel):
    sessions: int = 3
    max_samples: int = 2000


class ActivateBody(BaseModel):
    reason: str = ""
    confirm: str = ""


class RollbackBody(BaseModel):
    version: int
    reason: str = ""
    confirm: str = ""


class ShadowBody(BaseModel):
    draft_id: str


def _redis(request: Request):
    return request.app.state.redis


def _settings(request: Request) -> Settings:
    return request.app.state.settings


def _client_ip(request: Request) -> str:
    return request.client.host if request.client else "unknown"


def current_session(request: Request) -> Session:
    settings = _settings(request)
    if not settings.password_hash or not settings.session_secret:
        raise HTTPException(503, "UI auth is not configured "
                                 "(set UI_PASSWORD_HASH and UI_SESSION_SECRET)")
    token = request.cookies.get(settings.cookie_name) or ""
    session = verify_session_token(settings.session_secret, token)
    if session is None:
        raise HTTPException(401, "authentication required")
    return session


def require_write(request: Request, session: Session = Depends(current_session)) -> Session:
    token = request.headers.get("X-CSRF-Token") or ""
    if not token or not hmac.compare_digest(token, session.csrf):
        raise HTTPException(403, "CSRF token missing or invalid")
    return session


async def _read(fn, *args, **kwargs):
    try:
        return await run_in_threadpool(fn, *args, **kwargs)
    except HTTPException:
        raise
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    except RuntimeError as exc:
        logger.warning("[ui] read failed: %s", exc)
        raise HTTPException(503, str(exc)) from exc
    except Exception as exc:
        logger.warning("[ui] read failed: %s", exc)
        raise HTTPException(503, "backend data unavailable") from exc


def create_app(settings: Settings | None = None, redis=None) -> FastAPI:
    settings = settings or Settings.from_env()
    app = FastAPI(title="StockAnalysis Operator UI", docs_url=None,
                  redoc_url=None, openapi_url="/api/v1/openapi.json")
    app.state.settings = settings
    app.state.redis = redis if redis is not None else RedisProxy(settings.redis_url)
    app.state.throttle = LoginThrottle()
    app.state.audit = AuditLog(settings.data_dir, app.state.redis)
    app.add_middleware(GZipMiddleware, minimum_size=1024)

    @app.middleware("http")
    async def security_headers(request: Request, call_next):
        response = await call_next(request)
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("X-Frame-Options", "DENY")
        response.headers.setdefault("Referrer-Policy", "no-referrer")
        response.headers.setdefault("Content-Security-Policy", CSP)
        if request.url.path.startswith("/api/"):
            response.headers.setdefault("Cache-Control", "no-store")
        return response

    @app.get("/healthz")
    def healthz():
        return {"status": "ok", "service": "ui", "schema_version": 1,
                "version": BUILD_LABEL, "commit": GIT_COMMIT, "dirty": GIT_DIRTY}

    # ── auth ────────────────────────────────────────────────────────────

    @app.post("/api/v1/auth/login")
    def login(body: LoginBody, request: Request, response: Response):
        ip = _client_ip(request)
        throttle: LoginThrottle = request.app.state.throttle
        wait = throttle.retry_after(ip)
        if wait is not None:
            raise HTTPException(429, "too many failed attempts",
                                headers={"Retry-After": str(int(wait) + 1)})
        if not settings.password_hash or not settings.session_secret:
            raise HTTPException(503, "UI auth is not configured")
        if not verify_password(body.password, settings.password_hash):
            throttle.record_failure(ip)
            logger.warning("[ui] failed login from %s", ip)
            raise HTTPException(401, "invalid credentials")
        throttle.reset(ip)
        try:
            token, session = create_session_token(
                settings.session_secret, ttl_s=settings.session_ttl_s)
        except AuthUnavailable as exc:
            raise HTTPException(503, str(exc)) from exc
        response.set_cookie(
            key=settings.cookie_name, value=token, max_age=settings.session_ttl_s,
            httponly=True, secure=settings.cookie_secure, samesite="strict", path="/",
        )
        logger.info("[ui] login ok from %s", ip)
        return {"ok": True, "subject": session.subject, "csrf": session.csrf,
                "expires_at": session.exp}

    @app.post("/api/v1/auth/logout")
    def logout(request: Request, response: Response,
               session: Session = Depends(require_write)):
        response.delete_cookie(settings.cookie_name, path="/")
        return {"ok": True, "subject": session.subject}

    @app.get("/api/v1/auth/session")
    def auth_session(session: Session = Depends(current_session)):
        return {"subject": session.subject, "csrf": session.csrf,
                "expires_at": session.exp}

    # ── read endpoints ──────────────────────────────────────────────────

    @app.get("/api/v1/overview")
    async def overview(request: Request, session: Session = Depends(current_session)):
        return await _read(get_overview, _redis(request), _settings(request))

    @app.get("/api/v1/positions")
    async def positions(request: Request, session: Session = Depends(current_session)):
        return await _read(get_positions, _redis(request), _settings(request))

    @app.get("/api/v1/positions/{position_id}")
    async def position_detail(position_id: str, request: Request,
                              session: Session = Depends(current_session)):
        data = await _read(get_positions, _redis(request), _settings(request))
        for pos in data["positions"]:
            if pos.get("position_id") == position_id:
                return pos
        raise HTTPException(404, "position not found")

    @app.get("/api/v1/trades")
    async def trades(request: Request, limit: int = Query(100, ge=1, le=1000),
                     symbol: str | None = None, strategy: str | None = None,
                     from_ts: float | None = None, to_ts: float | None = None,
                     session: Session = Depends(current_session)):
        return await _read(get_trades, _settings(request), limit=limit,
                           symbol=symbol, strategy=strategy,
                           from_ts=from_ts, to_ts=to_ts)

    @app.get("/api/v1/decisions")
    async def decisions(request: Request, date: str | None = None,
                        limit: int = Query(100, ge=1, le=1000),
                        action: str | None = None, reason: str | None = None,
                        symbol: str | None = None, strategy: str | None = None,
                        session: Session = Depends(current_session)):
        return await _read(get_decisions, _settings(request), date_str=date,
                           limit=limit, action=action, reason=reason,
                           symbol=symbol, strategy=strategy)

    @app.get("/api/v1/decisions/{date}/{decision_id}")
    async def decision_detail(date: str, decision_id: str, request: Request,
                              session: Session = Depends(current_session)):
        data = await _read(get_decision_detail, _settings(request), date, decision_id)
        if data is None:
            raise HTTPException(404, "decision not found")
        return data

    @app.get("/api/v1/rejections")
    async def rejections(request: Request, date: str | None = None,
                         session: Session = Depends(current_session)):
        return await _read(get_rejections, _redis(request), date_str=date)

    # ── weights config store (UI-2) ─────────────────────────────────────

    def _weights_confirm_required() -> str:
        try:
            from services.ui.read_models import session_state
            phase = session_state().get("phase", "")
        except Exception as exc:
            logger.debug("[ui] weights phase check failed: %s", exc)
            phase = ""
        return "ACTIVATE NOW" if phase == "open" else "ACTIVATE"

    @app.get("/api/v1/config/weights")
    async def weights_state(request: Request, session: Session = Depends(current_session)):
        redis = _redis(request)

        def _build():
            active = config_store._direct_record(redis, "weights")
            shadow = None
            raw_shadow = redis.get("config:weights:shadow")
            if isinstance(raw_shadow, str) and raw_shadow:
                try:
                    rec = json.loads(raw_shadow)
                    shadow = {"source_version": rec.get("source_version"),
                              "created_at": rec.get("created_at"),
                              "created_by": rec.get("created_by"),
                              "source_draft": rec.get("source_draft"),
                              "doc": rec.get("doc")}
                except ValueError as exc:
                    logger.debug("[ui] bad shadow doc: %s", exc)
            return {
                "schema_version": 1, "domain": "weights",
                "active": active, "defaults": config_store.default_weights_doc(),
                "drafts": config_store.list_drafts(redis),
                "shadow": shadow,
                "versions": config_store.list_versions(redis),
                "acks": config_store.get_acks(redis),
                "schema": {"reserved_zero": list(config_store.RESERVED_ZERO_WEIGHTS),
                           "groups": config_store.weights_groups(),
                           "threshold_keys": list(config_store.THRESHOLD_KEYS)},
            }

        try:
            return await run_in_threadpool(_build)
        except Exception as exc:
            logger.warning("[ui] weights state failed: %s", exc)
            raise HTTPException(503, "config store unavailable") from exc

    @app.post("/api/v1/config/weights/drafts")
    async def weights_create_draft(body: DraftCreateBody, request: Request,
                                   session: Session = Depends(require_write)):
        try:
            draft = await run_in_threadpool(config_store.create_draft, _redis(request),
                                            user=session.subject, reason=body.reason)
        except Exception as exc:
            logger.warning("[ui] draft create failed: %s", exc)
            raise HTTPException(503, "config store unavailable") from exc
        request.app.state.audit.record({
            "user": session.subject, "ip": _client_ip(request),
            "action": "weights_draft_create", "entity": f"weights.draft.{draft['draft_id']}",
            "before": None, "after": f"base v{draft['base_version']}",
            "reason": body.reason or "", "result": "ok",
        })
        return draft

    @app.get("/api/v1/config/weights/drafts/{draft_id}")
    async def weights_get_draft(draft_id: str, request: Request,
                                session: Session = Depends(current_session)):
        try:
            return await run_in_threadpool(config_store.get_draft, _redis(request), draft_id)
        except config_store.ConfigError as exc:
            raise HTTPException(404, str(exc)) from exc

    @app.put("/api/v1/config/weights/drafts/{draft_id}")
    async def weights_update_draft(draft_id: str, body: DraftUpdateBody, request: Request,
                                   session: Session = Depends(require_write)):
        try:
            draft = await run_in_threadpool(config_store.update_draft, _redis(request),
                                            draft_id, body.doc, reason=body.reason)
        except config_store.ConfigError as exc:
            raise HTTPException(422, str(exc)) from exc
        except Exception as exc:
            logger.warning("[ui] draft update failed: %s", exc)
            raise HTTPException(503, "config store unavailable") from exc
        request.app.state.audit.record({
            "user": session.subject, "ip": _client_ip(request),
            "action": "weights_draft_update", "entity": f"weights.draft.{draft_id}",
            "before": None, "after": "updated", "reason": body.reason or "", "result": "ok",
        })
        return draft

    @app.delete("/api/v1/config/weights/drafts/{draft_id}")
    async def weights_delete_draft(draft_id: str, request: Request,
                                   session: Session = Depends(require_write)):
        try:
            await run_in_threadpool(config_store.discard_draft, _redis(request), draft_id)
        except config_store.ConfigError as exc:
            raise HTTPException(404, str(exc)) from exc
        request.app.state.audit.record({
            "user": session.subject, "ip": _client_ip(request),
            "action": "weights_draft_discard", "entity": f"weights.draft.{draft_id}",
            "before": "draft", "after": "discarded", "reason": "ui", "result": "ok",
        })
        return {"ok": True, "draft_id": draft_id}

    @app.post("/api/v1/config/weights/drafts/{draft_id}/preview")
    async def weights_preview(draft_id: str, body: PreviewBody, request: Request,
                              session: Session = Depends(require_write)):
        redis = _redis(request)
        settings = _settings(request)
        try:
            draft = await run_in_threadpool(config_store.get_draft, redis, draft_id)
            active = await run_in_threadpool(config_store._direct_record, redis, "weights")
            report = await run_in_threadpool(
                preview_draft, settings, draft["doc"], sessions=body.sessions,
                max_samples=body.max_samples,
                active_doc=(active or {}).get("doc"),
                active_version=int((active or {}).get("version") or 0),
            )
        except config_store.ConfigError as exc:
            raise HTTPException(404, str(exc)) from exc
        except Exception as exc:
            logger.warning("[ui] weights preview failed: %s", exc)
            raise HTTPException(503, "weights preview unavailable") from exc
        return report

    @app.post("/api/v1/config/weights/drafts/{draft_id}/activate")
    async def weights_activate(draft_id: str, body: ActivateBody, request: Request,
                               session: Session = Depends(require_write)):
        required = _weights_confirm_required()
        if str(body.confirm or "").strip().upper() != required:
            raise HTTPException(422, f"type '{required}' to confirm activation")
        reason = str(body.reason or "").strip()
        if not reason:
            raise HTTPException(422, "a reason is required to activate a configuration")
        redis = _redis(request)
        settings = _settings(request)
        try:
            before = await run_in_threadpool(config_store._direct_record, redis, "weights")
            record = await run_in_threadpool(config_store.activate_draft, redis, draft_id,
                                             user=session.subject, reason=reason,
                                             app_dir=settings.app_dir)
        except config_store.ConfigError as exc:
            raise HTTPException(422, str(exc)) from exc
        except Exception as exc:
            logger.warning("[ui] weights activate failed: %s", exc)
            raise HTTPException(503, "config store unavailable") from exc
        diff = config_store.diff_docs((before or {}).get("doc") or config_store.default_weights_doc(),
                                      record["doc"])
        request.app.state.audit.record({
            "user": session.subject, "ip": _client_ip(request),
            "action": "weights_activate", "entity": "weights",
            "before": f"v{(before or {}).get('version', 0)}", "after": f"v{record['version']}",
            "reason": reason, "result": "ok",
        })
        return {"active": record, "changed": diff}

    @app.post("/api/v1/config/weights/rollback")
    async def weights_rollback(body: RollbackBody, request: Request,
                               session: Session = Depends(require_write)):
        required = _weights_confirm_required()
        if str(body.confirm or "").strip().upper() != required:
            raise HTTPException(422, f"type '{required}' to confirm rollback")
        reason = str(body.reason or "").strip()
        if not reason:
            raise HTTPException(422, "a reason is required to roll back")
        redis = _redis(request)
        settings = _settings(request)
        try:
            before = await run_in_threadpool(config_store._direct_record, redis, "weights")
            record = await run_in_threadpool(config_store.rollback, redis, body.version,
                                             user=session.subject, reason=reason,
                                             app_dir=settings.app_dir)
        except config_store.ConfigError as exc:
            raise HTTPException(422, str(exc)) from exc
        except Exception as exc:
            logger.warning("[ui] weights rollback failed: %s", exc)
            raise HTTPException(503, "config store unavailable") from exc
        request.app.state.audit.record({
            "user": session.subject, "ip": _client_ip(request),
            "action": "weights_rollback", "entity": "weights",
            "before": f"v{(before or {}).get('version', 0)}",
            "after": f"v{record['version']} (from v{body.version})",
            "reason": reason, "result": "ok",
        })
        return {"active": record}

    @app.post("/api/v1/config/weights/shadow")
    async def weights_set_shadow(body: ShadowBody, request: Request,
                                 session: Session = Depends(require_write)):
        try:
            record = await run_in_threadpool(config_store.set_shadow, _redis(request),
                                             draft_id=body.draft_id, user=session.subject)
        except config_store.ConfigError as exc:
            raise HTTPException(422, str(exc)) from exc
        except Exception as exc:
            logger.warning("[ui] shadow set failed: %s", exc)
            raise HTTPException(503, "config store unavailable") from exc
        request.app.state.audit.record({
            "user": session.subject, "ip": _client_ip(request),
            "action": "weights_shadow", "entity": "weights.shadow",
            "before": None, "after": f"draft {body.draft_id}",
            "reason": "shadow evaluation", "result": "ok",
        })
        return {"shadow": {"source_version": record.get("source_version"),
                           "created_at": record.get("created_at"),
                           "created_by": record.get("created_by"),
                           "source_draft": record.get("source_draft")}}

    @app.delete("/api/v1/config/weights/shadow")
    async def weights_clear_shadow(request: Request, session: Session = Depends(require_write)):
        await run_in_threadpool(config_store.clear_shadow, _redis(request))
        request.app.state.audit.record({
            "user": session.subject, "ip": _client_ip(request),
            "action": "weights_shadow_clear", "entity": "weights.shadow",
            "before": "active", "after": "cleared", "reason": "ui", "result": "ok",
        })
        return {"ok": True}

    @app.get("/api/v1/config/weights/versions/{version}")
    async def weights_get_version(version: int, request: Request,
                                  session: Session = Depends(current_session)):
        record = await run_in_threadpool(config_store.get_version, _redis(request), version)
        if record is None:
            raise HTTPException(404, "version not found")
        return record

    @app.get("/api/v1/market/{symbol}/snapshot")
    async def market_snapshot(symbol: str, request: Request,
                              session: Session = Depends(current_session)):
        return await _read(get_market_snapshot, _redis(request), _settings(request), symbol)

    @app.get("/api/v1/market/live-global")
    async def market_live_global(request: Request, session: Session = Depends(current_session)):
        return await _read(get_live_global, _redis(request), _settings(request))

    @app.get("/api/v1/market/{symbol}/intraday")
    async def market_intraday(symbol: str, request: Request, date: str | None = None,
                              session: Session = Depends(current_session)):
        return await _read(get_market_intraday, _settings(request), symbol, date)

    @app.get("/api/v1/signals/latest")
    async def signals_latest(request: Request, session: Session = Depends(current_session)):
        return await _read(get_latest_signals, _redis(request), _settings(request))

    @app.get("/api/v1/research/shadow")
    async def research_shadow(request: Request, session: Session = Depends(current_session)):
        return await _read(get_shadow_state, _settings(request))

    @app.get("/api/v1/research/governance")
    async def research_governance(request: Request, session: Session = Depends(current_session)):
        return await _read(get_research_governance, _settings(request))

    @app.get("/api/v1/events/upcoming")
    async def events_upcoming(request: Request, days: int = Query(14, ge=1, le=60),
                              session: Session = Depends(current_session)):
        return await _read(get_upcoming_events_payload, _settings(request), days)

    @app.get("/api/v1/cockpit")
    async def cockpit(request: Request, session: Session = Depends(current_session)):
        return await _read(get_cockpit, _redis(request), _settings(request))

    @app.get("/api/v1/research/lab")
    async def research_lab(request: Request, session: Session = Depends(current_session)):
        return await _read(get_lab_runs, _settings(request))

    @app.get("/api/v1/alerts")
    async def alerts_list(request: Request, kind: str | None = None,
                          priority: str | None = None, unread: bool = False,
                          escalated: bool = False, symbol: str | None = None,
                          q: str | None = None, before_id: int | None = None,
                          limit: int = Query(50, ge=1, le=200),
                          session: Session = Depends(current_session)):
        try:
            return await run_in_threadpool(
                get_alerts, _settings(request), kind=kind, priority=priority,
                unread=unread, escalated=escalated, symbol=symbol, q=q,
                before_id=before_id, limit=limit,
            )
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
        except RuntimeError as exc:
            raise HTTPException(503, str(exc)) from exc

    @app.get("/api/v1/alerts/summary")
    async def alerts_summary_route(request: Request,
                                   session: Session = Depends(current_session)):
        return await _read(get_alerts_summary, _settings(request))

    @app.get("/api/v1/alerts/grouped")
    async def alerts_grouped_route(request: Request, date: str | None = None,
                                   kind: str | None = None, unread: bool = False,
                                   session: Session = Depends(current_session)):
        try:
            return await run_in_threadpool(get_alerts_grouped, _settings(request),
                                           date_str=date, kind=kind, unread=unread)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc

    @app.get("/api/v1/alerts/stock/{symbol}")
    async def alerts_stock_route(symbol: str, request: Request,
                                 date: str | None = None, kind: str | None = None,
                                 session: Session = Depends(current_session)):
        try:
            return await run_in_threadpool(get_alert_stock, _settings(request), symbol,
                                           date_str=date, kind=kind)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc

    @app.get("/api/v1/alerts/activity")
    async def alerts_activity_route(request: Request, date: str | None = None,
                                    kind: str | None = None,
                                    bucket_minutes: int = Query(15, ge=5, le=60),
                                    session: Session = Depends(current_session)):
        try:
            return await run_in_threadpool(get_alerts_activity, _settings(request),
                                           date_str=date, kind=kind,
                                           bucket_minutes=bucket_minutes)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc

    @app.get("/api/v1/alerts/session")
    async def alerts_session_route(request: Request, date: str | None = None,
                                   session: Session = Depends(current_session)):
        try:
            return await run_in_threadpool(get_alerts_session, _settings(request),
                                           date_str=date)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc

    @app.get("/api/v1/pulse/latest")
    async def pulse_latest(request: Request, session: Session = Depends(current_session)):
        return await _read(get_pulse_latest, _settings(request))

    @app.get("/api/v1/pulse/day")
    async def pulse_day(request: Request, date: str | None = None,
                        session: Session = Depends(current_session)):
        try:
            return await run_in_threadpool(get_pulse_day, _settings(request), date)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc

    @app.get("/api/v1/pulse/snapshots/{snap_id}")
    async def pulse_snapshot(snap_id: int, request: Request,
                             session: Session = Depends(current_session)):
        snap = await run_in_threadpool(get_pulse_snapshot, _settings(request), snap_id)
        if snap is None:
            raise HTTPException(404, "pulse snapshot not found")
        return snap

    @app.get("/api/v1/sector-rotation/rrg")
    async def sector_rotation_rrg_route(request: Request, date: str | None = None,
                                        from_date: str | None = Query(None, alias="from"),
                                        benchmark: str = "NIFTY", timeframe: str = "daily",
                                        tail: int = Query(6, ge=1, le=12),
                                        lookback: int = Query(20, ge=5, le=120),
                                        momentum_window: int = Query(5, ge=2, le=30),
                                        session: Session = Depends(current_session)):
        try:
            return await run_in_threadpool(
                get_sector_rotation_rrg, _settings(request), date_str=date,
                from_date=from_date, benchmark=benchmark, timeframe=timeframe, tail=tail,
                lookback=lookback, momentum_window=momentum_window,
            )
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc

    @app.get("/api/v1/daily")
    async def daily_dates(request: Request, session: Session = Depends(current_session)):
        return await _read(get_daily_dates, _settings(request))

    @app.get("/api/v1/daily/{date}")
    async def daily_doc(date: str, request: Request,
                        session: Session = Depends(current_session)):
        doc = await _read(get_daily, _settings(request), date)
        if doc is None:
            raise HTTPException(404, "no daily info for this date")
        return doc

    @app.get("/api/v1/alerts/preferences")
    async def alerts_preferences_get(request: Request,
                                     session: Session = Depends(current_session)):
        return await _read(get_alerts_preferences, _settings(request))

    @app.put("/api/v1/alerts/preferences")
    async def alerts_preferences_put(body: AlertPreferencesBody, request: Request,
                                     session: Session = Depends(require_write)):
        db = alerts_db_path(_settings(request).data_dir)
        try:
            prefs = await run_in_threadpool(set_alert_preferences, db, body.updates)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
        request.app.state.audit.record({
            "user": session.subject, "ip": _client_ip(request),
            "action": "alert_preferences", "entity": "alerts.preferences",
            "before": None, "after": json.dumps(body.updates),
            "reason": "ui", "result": "ok",
        })
        return {"preferences": prefs}

    @app.post("/api/v1/alerts/{alert_id}/read")
    async def alert_mark_read(alert_id: int, request: Request,
                              session: Session = Depends(require_write)):
        db = alerts_db_path(_settings(request).data_dir)
        try:
            ok = await run_in_threadpool(mark_read, db, alert_id)
        except Exception as exc:
            logger.warning("[ui] mark read failed: %s", exc)
            raise HTTPException(503, "alerts database unavailable") from exc
        if not ok:
            raise HTTPException(404, "alert not found")
        return {"ok": True, "id": alert_id}

    @app.post("/api/v1/alerts/read-all")
    async def alerts_mark_all_read(body: ReadAllBody, request: Request,
                                   session: Session = Depends(require_write)):
        db = alerts_db_path(_settings(request).data_dir)
        try:
            changed = await run_in_threadpool(mark_all_read, db, body.kind)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
        except Exception as exc:
            logger.warning("[ui] read-all failed: %s", exc)
            raise HTTPException(503, "alerts database unavailable") from exc
        return {"ok": True, "updated": changed}

    @app.post("/api/v1/alerts/ack")
    async def alerts_ack(body: AckBody, request: Request,
                         session: Session = Depends(require_write)):
        db = alerts_db_path(_settings(request).data_dir)
        try:
            changed = await run_in_threadpool(ack_alerts, db, body.ids)
        except Exception as exc:
            logger.warning("[ui] ack failed: %s", exc)
            raise HTTPException(503, "alerts database unavailable") from exc
        return {"ok": True, "updated": changed}

    @app.post("/api/v1/alerts/test-escalation")
    async def alerts_test_escalation(request: Request,
                                     session: Session = Depends(require_write)):
        redis = _redis(request)
        now = datetime.now(ZoneInfo("Asia/Kolkata"))
        fields = {
            "chat_type": "intraday",
            "message": ("<b>Test escalation</b>\n\nSynthetic system/CRITICAL alert "
                        "from the dashboard to verify the Telegram escalation path."),
            "parse_mode": "HTML",
            "message_type": "crash",
            "symbol": "",
            "alert_kind": "system",
            "priority": "CRITICAL",
            "action_required": "1",
            "alert_title": "Test escalation",
            "timestamp": now.isoformat(timespec="seconds"),
        }
        try:
            await run_in_threadpool(redis.xadd, "notification:jobs", fields, 1000)
        except Exception as exc:
            logger.warning("[ui] test escalation enqueue failed: %s", exc)
            raise HTTPException(503, "notification stream unavailable") from exc
        request.app.state.audit.record({
            "user": session.subject, "ip": _client_ip(request),
            "action": "test_escalation", "entity": "alerts.telegram",
            "before": None, "after": "synthetic CRITICAL alert queued",
            "reason": "ui test", "result": "queued",
        })
        return {"ok": True, "queued": True}

    async def _action(fn, *args, **kwargs):
        try:
            return await run_in_threadpool(fn, *args, **kwargs)
        except ActionValidationError as exc:
            raise HTTPException(422, str(exc)) from exc
        except HTTPException:
            raise
        except Exception as exc:
            logger.warning("[ui] action failed: %s", exc)
            raise HTTPException(503, "action backend unavailable") from exc

    @app.post("/api/v1/actions/entry-gate")
    async def action_entry_gate(body: EntryGateBody, request: Request,
                                session: Session = Depends(require_write)):
        result = await _action(
            set_entry_gate, _redis(request), request.app.state.audit,
            mode=body.mode, confirm=body.confirm, reason=body.reason,
            user=session.subject, ip=_client_ip(request),
        )
        logger.info("[ui] entry gate -> %s by %s", result.get("entry_gate"), session.subject)
        return result

    @app.post("/api/v1/actions/close")
    async def action_close(body: CloseBody, request: Request,
                           session: Session = Depends(require_write)):
        result = await _action(
            request_close, _redis(request), request.app.state.audit,
            position_id=body.position_id, confirm=body.confirm,
            user=session.subject, ip=_client_ip(request),
        )
        logger.info("[ui] close requested for %s by %s", body.position_id, session.subject)
        return result

    @app.post("/api/v1/actions/flatten")
    async def action_flatten(body: FlattenBody, request: Request,
                             session: Session = Depends(require_write)):
        result = await _action(
            request_flatten, _redis(request), request.app.state.audit,
            confirm=body.confirm, user=session.subject, ip=_client_ip(request),
        )
        logger.warning("[ui] FLATTEN ALL requested by %s", session.subject)
        return result

    @app.get("/api/v1/config/paper")
    async def config_paper(request: Request, session: Session = Depends(current_session)):
        return await _read(paper_config_state, _redis(request))

    @app.put("/api/v1/config/paper")
    async def config_paper_update(body: ConfigUpdateBody, request: Request,
                                  session: Session = Depends(require_write)):
        try:
            result = await run_in_threadpool(
                update_paper_config, _redis(request), request.app.state.audit,
                key=body.key, value=body.value, user=session.subject,
                ip=_client_ip(request), reason=body.reason,
            )
        except ConfigValidationError as exc:
            raise HTTPException(422, str(exc)) from exc
        except Exception as exc:
            logger.warning("[ui] config update failed: %s", exc)
            raise HTTPException(503, "config store unavailable") from exc
        logger.info("[ui] paper config %s -> %s by %s", body.key, result["value"], session.subject)
        return result

    @app.get("/api/v1/audit")
    async def audit_log(request: Request, limit: int = Query(100, ge=1, le=1000),
                        action: str | None = None, entity: str | None = None,
                        session: Session = Depends(current_session)):
        return {"items": request.app.state.audit.recent(limit, action=action, entity=entity)}

    @app.get("/api/v1/ops/state")
    async def ops_state(request: Request, session: Session = Depends(current_session)):
        return await _read(get_ops_state, _settings(request))

    @app.get("/api/v1/ops/health")
    async def ops_health(request: Request, session: Session = Depends(current_session)):
        return await _read(get_ops_health, _redis(request), _settings(request))

    @app.get("/api/v1/logs/{unit}")
    async def logs(unit: str, request: Request, lines: int = Query(200, ge=10, le=500),
                   session: Session = Depends(current_session)):
        try:
            return await _read(get_logs, unit, lines)
        except HTTPException as exc:
            if exc.status_code == 422:
                raise HTTPException(404, str(exc.detail)) from exc
            raise

    # ── live stream ─────────────────────────────────────────────────────

    @app.get("/api/v1/stream")
    async def stream(request: Request, session: Session = Depends(current_session)):
        redis = _redis(request)
        interval = max(0.5, settings.sse_interval_s)

        async def event_generator():
            while True:
                if await request.is_disconnected():
                    break
                try:
                    snapshot = await run_in_threadpool(build_snapshot, redis, settings)
                    payload = json.dumps(snapshot, default=str)
                    yield f"event: snapshot\ndata: {payload}\n\n"
                except Exception as exc:
                    logger.warning("[ui] stream snapshot failed: %s", exc)
                    yield 'event: error\ndata: {"error": "snapshot failed"}\n\n'
                await asyncio.sleep(interval)

        return StreamingResponse(
            event_generator(), media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "Connection": "keep-alive",
                     "X-Accel-Buffering": "no"},
        )

    # ── static frontend ─────────────────────────────────────────────────

    static_dir = Path(settings.static_dir)
    assets_dir = static_dir / "assets"
    if assets_dir.is_dir():
        app.mount("/assets", StaticFiles(directory=str(assets_dir)), name="assets")

    @app.get("/favicon.ico")
    def favicon():
        return Response(status_code=204)

    @app.get("/")
    def index():
        index_file = static_dir / "index.html"
        if index_file.is_file():
            return FileResponse(index_file)
        return HTMLResponse(
            "<h1>StockAnalysis UI</h1><p>Frontend bundle not built. "
            "Run <code>cd web &amp;&amp; npm install &amp;&amp; npm run build</code>.</p>",
            status_code=200,
        )

    return app


REGISTRY_KEY = "service:registry:ui"


def update_heartbeat(redis) -> None:
    redis.hset(REGISTRY_KEY, mapping={
        "name": "ui",
        "pid": str(os.getpid()),
        "status": "healthy",
        "last_heartbeat": str(time.time()),
        "version": BUILD_LABEL,
        "commit": GIT_COMMIT,
        "dirty": str(GIT_DIRTY),
    })
    redis.expire(REGISTRY_KEY, 120)


def _heartbeat_loop(redis, stop_event: threading.Event, interval: float = 30.0) -> None:
    while not stop_event.wait(interval):
        try:
            update_heartbeat(redis)
        except Exception as exc:
            logger.warning("[ui] heartbeat failed: %s", exc)


def main() -> None:
    import uvicorn

    settings = Settings.from_env()
    application = create_app(settings=settings)
    redis = application.state.redis
    try:
        redis._client.ping()
    except Exception as exc:
        print(f"Cannot connect to Redis at {settings.redis_url}: {exc}", file=sys.stderr)
        logger.error("[ui] Cannot connect to Redis at %s: %s", settings.redis_url, exc)
        sys.exit(1)
    try:
        update_heartbeat(redis)
    except Exception as exc:
        logger.warning("[ui] initial heartbeat failed: %s", exc)
    stop_event = threading.Event()
    threading.Thread(target=_heartbeat_loop, args=(redis, stop_event),
                     name="ui-heartbeat", daemon=True).start()
    logger.info("[ui] starting on %s:%s (commit=%s)", settings.host, settings.port,
                settings.commit or "unknown")
    try:
        uvicorn.run(application, host=settings.host, port=settings.port, log_level="info")
    finally:
        stop_event.set()


if __name__ == "__main__":
    main()
